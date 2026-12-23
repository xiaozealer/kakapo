"""Render a single bounded book sound, audition in context and commit only an approved draft."""

from __future__ import annotations

import hashlib
import re
import tempfile
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path

import soundfile as sf

from kakapo.action_schema import ToolError
from kakapo.cinematic.dsp import gain
from kakapo.cinematic.render import MAX_DURATION, OP, SYNTH, _put
from kakapo.project import mixdown
from kakapo.project.artifacts import sha256_file
from kakapo.project.model import Clip, ProjectError, Track
from kakapo.project.store import ProjectStore, hidden_last

from . import backing, chapter_strip, sound_request
from .conversation import chapter_auditions, mix, model_parameters, review, tasks
from .conversation.context import link
from .conversation.preview import wav
from .conversation.score_edit import Change, commit, listening_view
from .narration import TakeChanged
from .request_numbers import NUM

# A sound description is a model-written value. Scope, timing and level are typed
# arguments, so a description that carries an address, a duration or a level is refused.
_CHAPTER = re.compile(r"\b(?:chapter|ch\.)\s*#?" + NUM + r"\b(?!\s*(?:%|percent\b))|第\s*" + NUM + r"\s*章")
_LINE = re.compile(r"\b(?:lines?|sentences?)\s*#?" + NUM + r"(?:\s*(?:to|through|[-–—])\s*#?" + NUM + r")?\b(?!\s*(?:%|percent\b))"
                   r"|第\s*" + NUM + r"\s*(?:[句行]?\s*(?:至|到|[-–—])\s*第?" + NUM + r")?\s*[句行]")
_WORDS = "one two three four five six seven eight nine ten".split()
_SECONDS = re.compile(
    r"(?<![\d.])(?:" + NUM + r"|\b(" + "|".join(_WORDS) + r")\b)\s*-?\s*(?:seconds?|secs?|s|秒钟?)(?![a-z])")
_DB = re.compile(NUM + r"\s*(?:db\b|分贝)")


def _name(text, name):
    left = r"(?<![a-z0-9])" if re.match("[a-z0-9]", name) else ""
    right = r"(?![a-z0-9])" if re.search("[a-z0-9]$", name) else ""
    return re.search(left + re.escape(name) + right, text)


@dataclass(frozen=True)
class Layer:
    source: str
    name: str
    seconds: float
    prompt: str = ""
    role: str = "ambience"
    db: float = 0.

    @property
    def render_seconds(self):
        # A bounded, reusable texture is cheap to audition. Never repeat a
        # one-shot event, even for a long scene.
        if self.role == "effects":
            return self.seconds
        return min(self.seconds, sound_request.TEXTURE_SECONDS if self.prompt else MAX_DURATION)

    def revised(self, req, seconds, amount):
        if abs(amount) > 24 or not -60 <= self.db - amount <= 24:
            req.ask("Choose a smaller level change in dB.", "请指定较小的分贝调整量。")
        return replace(self, seconds=seconds, db=self.db - amount)


def _private_text(req, lines, prompt):
    """A model may have seen the chapter. Keep its script out of the audio job: no copied passage.

    Which words describe the sound, a character's name included, is the model's choice.
    """
    def words(text):
        return re.sub(r"[\W_]+", "", text.casefold())

    proposed = words(prompt)
    for line in lines:
        passage = words(line["text"])
        if len(passage) >= 6 and passage in proposed:
            return True
    return False


def described(req, lines, seconds):
    """Only a short acoustic description is an input. Scope and timing come from the saved script."""
    prompt = req.sound.strip() if isinstance(req.sound, str) else ""
    plain = prompt.casefold().strip(" ,.。")
    # The shape of the description only: what it describes is the model's choice. Scope and timing come
    # from the typed fields, so they stay out of the renderer's input, and no script passage is copied into it.
    if (not sound_request.nonverbal(prompt) or not plain
            or any(p.search(plain) for p in (_LINE, _CHAPTER, _SECONDS, _DB))
            or _private_text(req, lines, prompt.casefold())):
        req.ask("Describe just the new sound, without dialogue, names, timing or file paths.",
                "请只描述要添加的声音，省略台词、人名、时间和文件路径。")
    role_name = req.layer
    if role_name not in {"ambience", "effects"}:
        req.ask("Choose one sound or ambience layer.", "请选择一种音效或环境声。")
    if role_name == "effects" and seconds > MAX_DURATION:
        req.ask("Specify how many seconds the effect should last, or select a shorter passage.",
                "请指定该音效的持续秒数，或选择更短的片段。", tool_error=ToolError.DURATION)
    return Layer("sound", prompt[:80], seconds, prompt, role_name)


def _scope(t, n, indices, start, layer):
    a, b = indices[0] + 1, indices[-1] + 1
    lines = t(f"line {a}", f"第 {a} 行") if a == b else t(f"lines {a}–{b}", f"第 {a}–{b} 行")
    name = t("crowd chatter", "人群声") if layer.source == "crowd" else layer.name
    return t(f"Chapter {n} · {lines} · starts at {start:.2f} s · {layer.seconds:.2f} s of {name}",
             f"第 {n} 章 · {lines} · 从 {start:.2f} 秒开始 · {name}时长 {layer.seconds:.2f} 秒")


def _state(bound, ch, indices, layer):
    return dict(kind="ambience", source=layer.source, book=bound.bid, chapter=ch.n, origin=bound.req.context.get("chapter"),
                first=indices[0], last=indices[-1], version=bound.version, plan=layer, layer=layer.role,
                db=layer.db, sound=layer.prompt or layer.name, revise_sound=layer.source != "crowd")


def _local(executor, project, step):
    plugin, _, missing = executor.choice(step, project)
    if not plugin or missing or plugin.id not in executor.ready() or not tasks._local(plugin):
        return None
    return plugin.id + "@" + plugin.manifest.version, getattr(plugin.variant, "name", None)


def _generate(bound, ch, work, plan, model, cancel):
    draft, touched, _ = tasks._render(bound.workflow.plans, ch.project, plan, work, cancel, bound.say)
    if len(touched) != 1 or touched[0] in ch.project.clips:
        raise TakeChanged
    clip = draft.clip(touched[0])
    track = draft.track(clip.track)
    if (clip.kind != "effect" or track.kind != "effects" or track.clips != touched
            or any(old.id == track.id for old in ch.project.tracks)):
        raise TakeChanged
    record = work.artifacts.record(clip.take)
    if (record.get("origin") != "made" or record.get("op") != "sfx/1" or record.get("inputs")
            or (record.get("plugin"), record.get("variant")) != model
            or clip.payload.get("prompt") != plan[0]["args"]["prompt"]):
        raise TakeChanged
    return track, clip


def _procedural(work, project, layer, wave):
    """Like a plugin draft, cache one immutable source take, with no timeline changes."""
    args = dict(credit=SYNTH, training_allowed=False, layer=layer.role, cue=layer.source)
    key = _put(work.artifacts, wave, layer.source, args)
    record = work.artifacts.record(key)
    if record.get("origin") != "made" or record.get("op") != OP or record.get("args") != args:
        raise TakeChanged
    track = Track(project.next_track_id(), kind="effects")
    clip = Clip(project.next_clip_id(), track.id, takes=[key])
    track.clips.append(clip.id)
    return track, clip


def _aligned(bound, ch, lay):
    project = chapter_strip.narrate(bound.store, bound.bid, ch.n, ch.lines, lay, bound.engine.pace, persist=False)
    if not project:
        raise TakeChanged
    return project


def _stage(bound, ch, indices, lay, layer, work, track, clip):
    t = bound.say
    tasks._verify_media(work, [clip.take], t)
    info = sf.info(work.recording_path(clip.take))
    if abs(info.frames - layer.render_seconds * info.samplerate) > 1:
        raise TakeChanged
    bound.check()
    before = _aligned(bound, ch, lay)
    start = lay["lines"][indices[0]]["start_s"]
    track.layout = "anchored"
    track.name = t("Ambience", "环境声") if layer.role == "ambience" else t("Sound effects", "音效")
    track.extra["layer"] = layer.role
    clip.name = layer.name
    clip.extra["training_allowed"] = False
    clip.placement = dict(anchor=ch.clips[indices[0]].id, offset_s=0., start_s=start)
    if layer.seconds > layer.render_seconds:
        mix.loop_source(work, clip, layer.seconds)
    after = deepcopy(before)
    after.tracks.append(track)
    hidden_last(after)
    after.clips[clip.id] = clip
    backing.route(after, track)
    if layer.prompt or layer.source == "wind":
        tasks._balance(work, listening_view(after, lay), clip)
    clip.gain_db = max(-60., min(24., clip.gain_db + layer.db))
    return Change(before, after, start, start + layer.seconds, [clip.id])


def _revise(previous, layer):
    change = deepcopy(previous)
    clip = change.after.clip(change.touched[0])
    if layer.seconds < round(previous.end - previous.start, 6):
        clip.trim.update(end_s=layer.seconds, fade_out_s=min(.32, layer.seconds / 8))
        change.end = change.start + layer.seconds
    clip.gain_db = layer.db
    return change


def _layer_audio(bound, clip, label):
    """The standalone line editor can audition the exact stem without a Studio listener."""
    wave, rate = mixdown.read_take(bound.store.recording_path(clip.take), clip.trim)
    content = wav(wave * gain(clip.gain_db), rate)
    key = hashlib.sha256(content).hexdigest()
    cache = bound.root / "studio/cache"
    if cache.resolve() != cache:
        raise TakeChanged
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"ambience_{key}.wav"
    if path.is_symlink() or (path.exists() and sha256_file(path) != key):
        raise TakeChanged
    if not path.exists():
        with tempfile.TemporaryDirectory(dir=cache) as scratch:
            tmp = Path(scratch) / "layer.wav"
            tmp.write_bytes(content)
            tmp.replace(path)
    return dict(label=label, url=bound.url(str(path.relative_to(bound.root))))


def _warnings(t, licence, estimated):
    """Keep usage limits and missing recordings visible alongside a collapsed audition."""
    notices = []
    if licence.get("outputs") == "non-commercial" or licence.get("commercial_use") == "no":
        notices.append(t("This sound is marked for non-commercial use. Check its licence in Models.",
                         "此声音标记为仅限非商用。请在模型页面查看许可条款。"))
    elif licence.get("conditions") or licence.get("outputs") != "unrestricted" or licence.get("commercial_use") != "yes":
        notices.append(t("Check this model’s licence in Models before sharing or commercial use.",
                         "分享或商用前，请在模型页面查看此模型的许可条款。"))
    if estimated:
        notices.append(t("Unrecorded lines outside the selection are silent.", "选区外未录制的台词保留静音。"))
    return " ".join(notices)


def _offer(bound, ch, indices, lay, layer, change, work, model):
    t, store = bound.say, bound.store
    clip = change.after.clip(change.touched[0])
    layer = replace(layer, db=clip.gain_db)
    tasks._verify_media(store, clip.takes, t)
    state = dict(_state(bound, ch, indices, layer), change=change, model=model, key=clip.take)
    scope = _scope(t, ch.n, indices, change.start, layer) + t(" · Layer gain ", " · 音层增益 ") + f"{clip.gain_db:+g} dB"
    warning = _warnings(t, store.artifacts.record(clip.take)["licence"], lay["estimated"])

    def save():
        stages = {ch.n: change}
        version, clocks = commit(bound, stages, bound.version)

        def undo():
            commit(bound, stages, version, restore=clocks)
            return bound.result(t("Previous mix restored", "已恢复原混音"), scope, refresh="book")

        current = replace(change, before=deepcopy(change.after))
        return bound.result(t("Sound layer applied", "已应用音层"), scope, refresh="book", undo=undo, warning=warning,
                            state=dict(state, version=version, change=current, clip=clip.id))

    rows = [model]
    mix_check = None
    source_seconds = work.take_dur(clip.takes[0])
    if source_seconds < layer.seconds - .0001:
        rows.append(t(f"Crossfaded loop from a {source_seconds:g} s source.", f"使用 {source_seconds:g} 秒素材交叉淡化循环。"))
    auditions = None
    standalone = not hasattr(bound.studio, "listen")
    direct_stem = bound.req.context.get("direct") and not layer.prompt
    if standalone or direct_stem:
        audio = []
        if bound.req.kind in {"quieter", "sound-edit"} and (previous := bound.req.prior.get("change")):
            old = previous.after.clip(previous.touched[0])
            audio.append(_layer_audio(bound, old, t("Previous layer", "原音层")))
        audio.append(_layer_audio(bound, clip, t("Layer preview", "预览音层")))
        rows.append(t("Audition the layer alone. Speech stays unchanged.", "单独试听音层。台词保持原样。"))
    else:
        work.save(deepcopy(change.after))
        reports = review.review_draft(work, bound.workflow.plans, change.after, clip.id, "add-effect", t)
        audition = replace(change, before=listening_view(change.before, lay), after=listening_view(change.after, lay))
        at, length, audio = audition.audition(bound, targets=())
        length = min(store.duration_s(audition.after) - at, length)
        rows.append(t(f"Mix audition · {length:.2f} s starting at {at:.2f} s. Narration stays unchanged.",
                      f"混音试听 · 从 {at:.2f} 秒开始，时长 {length:.2f} 秒。保留原旁白。"))
        mix_check = chapter_auditions.check(work, ch.n, audition.after, at, length, t)
        auditions = chapter_auditions.choices(bound, {ch.n: audition}, bound.version, ch.n, at, length)
        rows.append(mix_check["summary"])
        rows.extend(reports)
    bound.check()
    return bound.result(t("Listen before applying", "试听后再应用"), scope, warning=warning, details=rows, audio=audio,
                        confirm=t("Apply to timeline", "应用到时间线"), execute=save, state=state, mix_check=mix_check,
                        auditions=auditions)


def _setup(bound, scope, retry, destination=None, *, planned=(), warning=""):
    t = bound.say
    if destination and destination.get("plugin"):
        detail = t("No matching local model is ready. Review the suggested setup, then retry this request.",
                   "尚无就绪的匹配本机模型。请查看推荐的安装选项，设置完成后重试本次请求。")
    else:
        detail = t("Check local sound effects models in Models. Wind, rain and flowing water also work offline without a model.",
                   "请在模型页面检查本地音效模型。微风、雨声和流水声无需额外模型即可使用。")
    rows = [scope]
    if planned:
        rows.append(t("Proposed timing · No audio generated or saved", "计划时间 · 尚未生成或保存音频"))
        rows.extend(planned)
    return bound.result(t("Sound preview unavailable", "暂时无法预览音效"), detail,
                        details=rows, links=[destination or link(t, "models")], state=retry, warning=warning)


def propose(bound, ch, indices, lay, layer, *, wave=None, previous=None):
    req, t, executor = bound.req, bound.say, bound.workflow.plans
    if previous is not None or wave is not None:
        with tempfile.TemporaryDirectory(prefix="kakapo-sound-") as tmp:
            work = ProjectStore(Path(tmp), bound.store.artifacts)
            if previous is not None:
                change = _revise(previous, layer)
                model = req.prior["model"]
            else:
                track, clip = _procedural(work, ch.project, layer, wave)
                change = _stage(bound, ch, indices, lay, layer, work, track, clip)
                model = t(SYNTH, "Kakapo · 原创本地合成音效")
            return _offer(bound, ch, indices, lay, layer, change, work, model)

    start = lay["lines"][indices[0]]["start_s"]
    scope = _scope(t, ch.n, indices, start, layer)
    # A failed pre-render adjustment must be retried against its original
    # plan, never interpreted as a free-standing instruction on the chapter.
    retry = {}
    if req.kind in {"sound-edit", "crowd-edit"}:
        retry.update(_state(bound, ch, indices, req.prior["plan"]))
    if not getattr(executor, "registry", None) or not hasattr(executor, "choice"):
        return _setup(bound, scope, retry)
    executor.refresh()
    args = dict(prompt=layer.prompt, start_s=start, dur_s=layer.render_seconds)
    step = dict(op="sfx/1", args=args)
    op = step["op"]
    prefs = req.prior.get("sound_settings", {}) if req.kind == "sound-edit" else {}
    overrides = req.sound_options or prefs.get("options", {})
    name = req.sound_model or prefs.get("model")
    worker, destination = model_parameters.resolve(
        executor, ch.project, op, executor.binding(op).needs(step, ch.project), t, ready=executor.ready(),
        args=args, overrides=overrides, name=name)
    if not worker:
        if prefs:
            retry["sound_settings"] = prefs
        return _setup(bound, scope, retry, destination)
    step["plugin"] = worker.id
    plan = [step]
    model = _local(executor, ch.project, step)
    if not model:
        return _setup(bound, scope, retry)
    settings = model_parameters.bind(executor, worker, op, ch.project.id, overrides, t)
    name = worker.name
    if settings.overrides:
        step["options"] = settings.overrides
    executor.check(ch.project.id, plan)

    def cancelled():
        return bound.result(t("Preview cancelled", "已取消预览"), t("Nothing changed.", "没有改动。"),
                            state=retry)

    def render(cancel):
        if cancel.is_set():
            return cancelled()
        bound.check()
        executor.refresh()
        settings.check(executor, t)
        if _local(executor, ch.project, plan[0]) != model:
            return _setup(bound, scope, retry)
        try:
            with tempfile.TemporaryDirectory(prefix="kakapo-sound-") as tmp:
                work = ProjectStore(Path(tmp), executor.artifacts)
                track, clip = _generate(bound, ch, work, plan, model, cancel)
                change = _stage(bound, ch, indices, lay, layer, work, track, clip)
                if cancel.is_set():
                    return cancelled()
                offered = _offer(bound, ch, indices, lay, layer, change, work, name)
                return cancelled() if cancel.is_set() else offered
        except tasks.StepFailure:
            raise
        except ProjectError:
            bound.check()
            if cancel.is_set():
                return cancelled()
            return bound.result(t("Preview failed", "预览失败"),
                                t("Nothing changed. Check the local sound effects model or try a shorter passage.",
                                  "没有改动。请检查本地音效模型，或选择更短的片段再试。"),
                                links=[link(t, "models")], state=retry)

    rows = [name, layer.prompt, t("Listen before applying. Narration stays unchanged.", "试听后再决定是否应用。保留原旁白。")]
    if settings.values:
        rows.append(settings.summary())
    if layer.render_seconds < layer.seconds:
        rows.append(t(f"Loop the {layer.render_seconds:g} s sound with crossfades.", f"交叉淡化循环 {layer.render_seconds:g} 秒的声音。"))
    if layer.db:
        rows.append(t("Level adjustment", "音量调整") + f" · {layer.db:+g} dB")
    return bound.result(t("Preview a separate sound layer", "预览独立的音层"), scope,
                        details=rows, confirm=t("Render preview", "生成预览"),
                        render=lambda cancel: bound.guard(lambda: render(cancel))(),
                        state=dict(_state(bound, ch, indices, layer),
                                   sound_settings=dict(model=worker.id, options=settings.overrides)))
