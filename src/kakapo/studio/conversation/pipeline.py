"""Compile public operation calls into one local executor job on a disposable timeline."""
from __future__ import annotations

import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, create_model

from kakapo import recipes
from kakapo.ops.bindings import MAX_DUR_S
from kakapo.project.model import MAX_S, ProjectError
from kakapo.project.store import ProjectStore
from kakapo.reviewer import content
from kakapo.studio import backing, sound_request
from kakapo.studio.review_session import Reviewer

from . import agent, memory, mix, model_catalog_ops, model_parameters, review, speech, stems, tasks
from .context import editable
from .planning import Args, Operation, Patch
from .preview import Edit, verify, verify_media
from .quantities import Gain, Pan

LAYERS = {"music/1", "sfx/1"}


@dataclass(frozen=True)
class RecipeRoute:
    """Host-validated references. Neither the model nor worker controls these."""
    inputs: tuple
    stems: tuple[str, ...]
    keep: bool = False
    presets: frozenset[int] = frozenset()


class Mix(Patch):
    gain_db: Gain = Field(default=None, ge=-24, le=24, description="Relative gain in dB. Negative lowers the level, positive raises it.")
    pan: Pan = Field(default=None, ge=-1, le=1, description="Absolute stereo position from -1 left through 0 center to 1 right")


# The trusted recipe's short form labels lack the context of a tool call.
_PARAM_HELP = {
    "text": "Exact words quoted by the user for the new speech clip",
    "words": "Quoted replacement speech. Omit to keep the words and change delivery only.",
    "how": "Performance direction for the new take",
    "lyrics": memory.LYRICS_HELP,
    "lang": "Speech language code. Omit to infer it from the text.",
    "prompt": "Describe the sound itself. Keep timing, pan and lyrics separate.",
    "start_s": "Absolute start on the project timeline in seconds",
    "pitch_mode": "Preserve the original key by default. Match transposes the whole performance once to the reference register. "
                  "Use manual only for a requested pitch shift.",
    "pitch_shift": "Fixed semitones for manual mode only. Positive raises pitch, negative lowers it.",
}


def _fields(recipe):
    # Worker schemas include input/output paths and private speaker references.
    # Only the host recipe's public parameters belong in a model's schema.
    fields = {}
    for param in recipe["params"]:
        kind = param["type"]
        name = param["name"]
        spec = dict(description=_PARAM_HELP.get(name, param["label"]["en"]))
        if kind == "number":
            typ = float
            if name == "dur_s":
                spec.update(gt=0, le=MAX_DUR_S)
                if not param["required"] and "default" in param:
                    spec["description"] += f". Omit to fit a background or use the {param['default']} s recipe default."
            if name == "start_s":
                spec.update(ge=0, le=MAX_S)
            if name == "pitch_shift":
                spec.update(ge=-12, le=12)
        elif kind == "choice":
            typ = Literal[tuple(param["choices"])]
        else:
            typ = str
            spec.update(min_length=1, max_length=2000 if kind == "longtext" else 400)
            if kind == "voice":
                spec.update(description="Attached target_voice label (e.g. ref1) or exact name of an authorized saved voice", max_length=80)
            if kind == "lang":
                spec.update(pattern=recipes.LANG_RE.pattern)
        fields[name] = typ, Field(... if param["required"] else None, **spec)
    if recipe["steps"][0]["op"] in LAYERS:
        fields["model"] = str, Field(default=None, min_length=1, max_length=120,
                                     description="Installed local model name suited to the brief. Omit for automatic choice.")
        fields["placement"] = Literal["background", "cue"], Field(
            default=None, description="Background fits under speech and balances its level. Cue uses independent timing.")
    return create_model(recipe["id"], __base__=Args, **fields)


@lru_cache(maxsize=1)
def _contracts():
    """Trusted Studio templates, independent of the installed providers of each operation."""
    return {it["steps"][0]["op"]: (it, _fields(it)) for it in tasks.templates().values() if len(it["steps"]) == 1}


def catalog(executor, clip, *, direct=False):
    tools = {}
    for op in getattr(executor, "bindings", {}):
        if op not in _contracts() or not executor.candidates(op):
            continue
        item, fields = _contracts()[op]
        if item["needs"] == "clip":
            if not clip or clip.kind not in item["kinds"]:
                continue
        elif direct and (not clip or op not in LAYERS):
            continue
        scope = "Whole selected clip" if item["needs"] == "clip" else "New timeline layer"
        description = f"{scope}. {item['about']['en']}"
        if direct and op in LAYERS:
            description += " Stay inside the selected clip. Omit start_s for the clip start."
        tools[op] = Operation(description, fields, prepare, item["id"] not in stems.ACTIONS,
                              external=not direct or item["needs"] == "clip", model_options=True,
                              label=item["title"]["en"], label_zh=item["title"]["zh"])
    if clip or (not direct and tools):
        purpose = "Adjust gain or pan on the preceding plugin output."
        if clip:
            purpose += " Used alone, targets the selected clip."
        tools["mix"] = Operation(purpose, Mix, prepare, True, coalesce=True, label="Adjust plugin output level and pan",
                                 label_zh="混合插件输出", changes=tuple(Mix.model_fields), requires_previous=clip is None)
    return tools


def _selection(chat):
    """A whole-clip operation acts on the selected clip, which must be editable."""
    cid = chat.ctx.get("clip")
    if not cid:
        raise ProjectError.refused(chat.t("Select a recording first.", "请先选择录音。"))
    if "rangeStart" in chat.ctx:
        raise ProjectError.refused(chat.t("This plan needs one whole clip. Clear the waveform range first.",
                                  "此计划适用于整个片段，请先取消波形选区。"))
    return editable(chat.project, cid).id


def _bind(chat, call, actors, index, *, preset=False, derived=False):
    params = dict(call)
    op = params.pop("op")
    placement = params.pop("placement", None)  # Editor metadata. Never part of a worker request.
    item, _ = _contracts()[op]
    t = chat.t
    if item["needs"] == "clip" and not derived:
        _selection(chat)
    for param in item["params"]:
        key = param["name"]
        if param["type"] != "voice" or not params.get(key):
            continue
        name = params[key]
        pinned = getattr(chat, "attachments", {}).get(name)
        if not pinned:
            matches = [x for x in getattr(chat, "attachments", {}).values()
                       if getattr(x, "selected_source", None) and x.kind == "voice" and x.voice == name]
            if len(matches) == 1:
                pinned = matches[0]
        if getattr(pinned, "selected_source", None):
            actor = speech.SelectedActor(pinned)
            actor.verify(chat.studio, chat.project, t)
            actors[index] = actor
            params[key] = pinned.digest
            continue
        if pinned:
            if pinned.kind != "voice":
                raise ProjectError.refused(t("Select a saved voice from the voice bank.", "请从声音库选择已保存的声音。"))
            name = pinned.voice
        if "/" in name or "\\" in name:
            raise ProjectError.refused(t("Name an authorized saved voice.", "请明确指定获授权的已保存声音。"))
        actor = speech.Actor.lookup(chat.studio, chat.project, name, t)
        if pinned and (actor.bank, actor.ref, actor.digest) != (pinned.bank, pinned.ref_id, pinned.ref_digest):
            raise ProjectError(t("This voice changed. Attach it again.", "声音已更改，请重新添加。"))
        actors[index] = actor
        params[key] = str(actor.path)
    if op == "speak/1":
        params.setdefault("lang", speech.language(params["text"], chat.ctx["lang"]))
    if op == "sfx/1":
        idea = agent.Sound(description=params["prompt"], source="generate",
                           role="ambience" if placement == "background" else "effects")
        # A picker value is a literal key. Translating it would select a different sound.
        if preset and not sound_request.nonverbal(idea.description):
            raise ProjectError.refused(t("Choose a nonverbal sound.", "请选择非语言音效。"))
        suggestion = idea if preset else chat.sound(idea)
        if not isinstance(suggestion, agent.Sound):
            raise ProjectError.refused(t("Use a nonverbal sound description.", "请描述非语言音效。"))
        params["prompt"] = suggestion.description
    if params.get("start_s", 0) + params.get("dur_s", 0) > MAX_S:
        raise ProjectError.refused(t("Choose a shorter placement.", "请选择更短的时间范围。"))
    return params


def _bed(view, cid, given):
    """A background with no typed clock spans the selected clip, or the project when nothing is selected."""
    times = dict(given)
    source = (view.get("clips") or {}).get(cid) if cid else None
    start = (source or {}).get("start_s", 0) or 0
    length = source.get("dur_s") if source else view.get("duration_s")
    if length is not None and length > 0:
        at = times.setdefault("start_s", start)
        remaining = round(start + length - at, 6)
        if remaining > 0:
            times.setdefault("dur_s", remaining)
    return times


def _placements(chat, steps):
    """Resolve missing layer times from typed arguments and the selection. A direct layer stays in its clip."""
    if not any(step["op"] in LAYERS for step in steps):
        return steps, None
    view = chat.studio.workflow.plans.store.view(chat.project)
    window = None
    if chat.ctx.get("direct") or chat.ctx.get("_fixed_selection") == "clip":
        window = tasks.layer_window(chat.ctx, view, chat.t)
    resolved = []
    for step in steps:
        if step["op"] not in LAYERS:
            resolved.append(step)
            continue
        recipe, _ = _contracts()[step["op"]]
        times = {p["name"]: p["default"] for p in recipe["params"] if p["name"] in {"start_s", "dur_s"}}
        if window:
            times["start_s"] = window[0]
            times["dur_s"] = min(times["dur_s"], window[1])
        layer = dict(times, **step)
        layer.setdefault("placement", "cue")
        if layer["placement"] == "background":
            # When a layer has no typed clock, the editor already knows
            # the live duration of the selected take, including its trim.
            given = {key: layer[key] for key in times if key in step}
            layer.update(_bed(view, chat.ctx.get("clip"), given))
        if window:
            tasks.within_clip(window, layer["start_s"], layer["dur_s"], chat.t)
        resolved.append(layer)
    return resolved, window


def _compile(chat, steps, *, providers=None, route=None):
    """Resolve target and references here. Only the selected clip and new takes may be edited."""
    executor = chat.studio.workflow.plans
    project, t = chat.project, chat.t
    plan, adjustments, actors, rows, settings = [], [], {}, [], []
    steps, window = _placements(chat, steps)
    # Key by worker index, since mix adjustments never submit a worker job.
    backgrounds = {}
    source = None
    steps = [dict(step) for step in steps]
    slots = [(step, key) for step in steps for key in ("text", "words", "lyrics") if step.get(key)]
    labels = (step.get(key) for step in steps for key in ("model", "prompt", "voice"))
    if len(slots) == 1 and slots[0][1] == "lyrics":
        sources = [memory.check_lyrics(chat, slots[0][0]["lyrics"], labels=labels)]
    else:
        sources = memory.check_words(chat, [step[key] for step, key in slots], labels=labels,
                                     compose=all(key == "lyrics" for _, key in slots))
    for (step, key), source in zip(slots, sources, strict=True):
        step[key] = source
    executor.refresh()
    ready = executor.ready() if hasattr(executor, "ready") else set()
    for call in steps:
        op = call["op"]
        overrides = model_parameters.options(call)
        if overrides:
            call = {k: v for k, v in call.items() if not k.startswith("setting_")}
        args = {k: v for k, v in call.items() if k != "op"}
        summary = " · ".join([op, *(f"{k}={v}" for k, v in args.items())])
        if op == "mix":
            if not args:
                raise ProjectError.refused(t("Specify a gain change or pan position.", "请指定增益或声像。"))
            if not plan:
                _selection(chat)
            adjustments.append((len(plan) - 1, args))
            rows.append(summary)
            continue
        item, _ = _contracts()[op]
        if call.get("placement") == "background":
            loop_to = None
            if op == "sfx/1" and call["dur_s"] > sound_request.TEXTURE_SECONDS:
                loop_to = call["dur_s"]
                if loop_to > MAX_DUR_S:
                    raise ProjectError.refused(t("Choose a background no longer than a project.", "背景音不能超过项目的最长时长。"))
                call = dict(call, dur_s=sound_request.TEXTURE_SECONDS)
                summary += t(" · loop with crossfades", " · 交叉淡化循环")
            backgrounds[len(plan)] = loop_to
        model = call.get("model")
        if model is not None:
            call = {key: value for key, value in call.items() if key != "model"}
        ref = route.inputs[len(plan)] if route else None
        params = _bind(chat, call, actors, len(plan), preset=route and len(plan) in route.presets,
                       derived=ref is not None)
        if (actor := actors.get(len(plan))) and actor.name not in summary:
            summary += f" · {actor.name}"
        if item["needs"] == "clip":
            source = ref or source or _selection(chat)
        [step], _ = recipes.expand(item, source, params)
        if item["needs"] == "clip":
            source = {"step": len(plan)}
        if ref and "pick" in ref:
            summary += " · " + ref["pick"]
        if op == "separate/1":
            stems.check(project, chat.ctx["clip"], t)
            if route:
                # Mute only at merge time. The ordinary menu's original=mute can
                # move existing clips or mute a shared source track in the scratch job.
                step["args"] = {"stems": list(route.stems)}
                summary += " · " + ", ".join(route.stems)
                if route.keep:
                    summary += t(" · keep original, add muted stems", " · 保留原声，分离音轨静音")
                else:
                    summary += t(" · mute original clip, play stems", " · 原片段静音，播放分离音轨")
        binding = executor.binding(op)
        if not binding:
            raise ProjectError("Operation unavailable.")
        binding.static(step)
        # A plugin recipe can narrow the installed candidates to its owner.
        # Never substitute a different worker when that provider is unavailable.
        owner = (providers or {}).get(op)
        needs = binding.needs(step, project)
        plugin, destination = model_parameters.resolve(
            executor, project, op, needs, t, ready=ready, args=params,
            overrides=overrides, name=model, owner=owner, recipe=route is not None)
        if not plugin:
            candidates = (p for p in executor.candidates(op) if not owner or p.id == owner)
            raise Missing(op, model_catalog_ops.blocked_workers(candidates, ready, t, op=op), destination)
        actor = actors.get(len(plan))
        if actor and (op == "speak/1" or isinstance(actor, speech.SelectedActor)):
            actor.bind(step, plugin, t)
        elif op == "speak/1":
            speech.require_automatic(plugin, t)
        step["plugin"] = plugin.id
        bound = model_parameters.bind(executor, plugin, op, project.id, overrides, t)
        settings.append(bound)
        if bound.overrides:
            step["options"] = bound.overrides
        rows.append(summary + " · " + plugin.name + (" · " + bound.summary() if bound.values else ""))
        plan.append(step)
    if plan:
        executor.check(project.id, plan)
    return plan, adjustments, actors, rows, backgrounds, window, settings


class Missing(ValueError):
    pass


def prepare(chat, steps, *, finish=None, final=None, providers=None, route=None):
    t = chat.t
    try:
        plan, changes, actors, rows, backgrounds, window, settings = _compile(chat, steps, providers=providers, route=route)
    except Missing as ex:
        op, details, destination = ex.args
        label = _contracts()[op][0]["title"]
        return dict(action="setup", title=t(label["en"], label["zh"]), details=details, links=[destination],
                    detail=t("No eligible local worker. Check setup, language and project permissions in Models.",
                             "没有可用本机模型。请打开模型面板检查安装、语言和项目权限。"))
    except ValueError as exc:
        if isinstance(exc, ProjectError):
            raise
        raise ProjectError.refused(t("The plan needs different inputs. Check the selected take and operation order.",
                             "此计划需要其他输入，请检查所选录音与操作顺序。")) from None

    if final:
        rows.append(" · ".join([final["op"], *(f"{k}={v}" for k, v in final.items() if k != "op")]))

    def render(cancel):
        for bound in settings:
            bound.check(chat.studio.workflow.plans, t)
        return _draft(chat, plan, changes, actors, steps, cancel, backgrounds, finish, final, window, route)

    return dict(action="plan", title=t("Preview plan", "预览计划"), details=rows, render=render,
                detail=t("Run locally on a private copy. Review before applying.", "在本机副本上运行，试听后再应用。"),
                confirm=t("Render preview", "生成试听"))


def _review(work, executor, draft, cid, ops, t):
    clip = draft.clip(cid)
    profile = "recording"
    if "transcribe/1" in ops and (clip.checks.get("transcript") or {}).get("take") == clip.take:
        profile = "transcription"
    elif clip.kind == "speech":
        profile = "voiceover"
    elif clip.kind in {"music", "effect"}:
        profile = "music" if clip.kind == "music" else "sfx"
    elif "convert_voice/1" in ops:
        profile = "voice_conversion"
    elif "enhance/1" in ops:
        profile = "cleanup"
    goal = {}
    if profile == "voiceover" and clip.payload.get("text"):
        goal["script"] = clip.payload["text"]
    try:
        report = review.inspect(Reviewer(work, executor), draft, cid, profile, goal)
    except (OSError, ProjectError):
        report = None
    return review.report_lines(report, t), review.evidence(report, profile)


def _draft(chat, plan, changes, actors, steps, cancel, backgrounds, finish, final, window, route):
    studio, original, t = chat.studio, chat.project, chat.t
    executor = studio.workflow.plans
    store = executor.store
    edit = Edit(studio, original, t)
    selected = chat.ctx.get("clip")

    def check():
        if cancel.is_set():
            raise ProjectError(t("Preview cancelled.", "试听已取消。"))
        verify(store, original)
        for actor in actors.values():
            actor.verify(studio, original, t)

    check()
    with tempfile.TemporaryDirectory(prefix="kakapo-plan-") as scratch:
        work = ProjectStore(Path(scratch), executor.artifacts)
        results = []
        if plan:
            draft, touched, media = tasks._render(executor, original, plan, work, cancel, t, results=results)
            edit.after = draft
        else:
            draft, touched, media = edit.after, [], set()
        check()
        def guard(preview):
            save = preview["execute"]

            def apply():
                with store.lock:
                    check()
                    verify_media(store, media, t)
                    return save()

            return dict(preview, execute=apply)

        if plan and plan[0]["op"] == "separate/1":
            if route:
                return guard(stems.offer_layers(edit, work, results, route, selected, t, cancel))
            return guard(stems.offer(edit, work, executor, touched, "remove-music", selected, t, cancel))
        for i, actor in actors.items():
            if plan[i]["op"] == "speak/1":
                actor.annotate(draft.clip(results[i][0]), t)
        if len(plan) > 1 and all(s["op"] == "speak/1" for s in plan) and not any("start_s" in s for s in steps):
            tasks._batch_positions(work, draft, touched)
        for i, loop_to in backgrounds.items():
            layer = draft.clip(results[i][0])
            if layer.id in original.clips:
                raise ProjectError("The background requires a separate layer.")
            if loop_to:
                mix.loop_source(work, layer, loop_to)
                layer.extra["training_allowed"] = False
                media.add(layer.take)
            if plan[i]["op"] == "sfx/1":
                draft.track(layer.track).extra["layer"] = "ambience"
            tasks._balance(work, draft, layer)
        for i, adjustment in changes:
            cid = selected if i == -1 else results[i][0]
            clip = editable(draft, cid)
            if "gain_db" in adjustment:
                clip.gain_db += adjustment["gain_db"]
            if "pan" in adjustment:
                clip.pan = adjustment["pan"]
            if cid not in touched:
                touched.append(cid)
        modifies_source = any(isinstance(step.get("clip"), str) for step in plan) or any(i == -1 for i, _ in changes)
        allowed = {selected} if modifies_source else set()
        if (any(original.clip(k) != draft.clip(k) for k in original.clips if k not in allowed)
                or any(track != draft.track(track.id) for track in original.tracks)
                or set(draft.clips) - set(original.clips) - set(touched)):
            raise ProjectError.refused(t("An unrelated clip would change.", "此操作会改动其他片段。"))
        backing.route_generated(original, draft, plan)
        work.save(draft)
        if window:
            tasks.check_layers(work, original, draft, touched, window, t)
        times = work.times(draft)
        at = max(0., min(times[c][0] for c in touched) - 1)
        length = min(35., max(sum(times[c]) for c in touched) - at + 1)
        ops = [step["op"] for step in plan]
        rows, evidence = [], []
        if modifies_source and selected in touched:
            rows.append(t("Entire clip", "整个片段") + " · " + (original.clip(selected).name or selected))
        for cid in touched:
            check()
            clip = draft.clip(cid)
            media.add(clip.take)
            lines, report = _review(work, executor, draft, cid, ops, t)
            evidence.append(report)
            rows.extend([f"{clip.name or cid} · {times[cid][0]:.2f} s · {times[cid][1]:.2f} s", *lines])
            if report["workflow"] == "transcription":
                segments = clip.checks["transcript"].get("segments") or []
                visible, invalid = content.visible_segments(segments, float(clip.trim.get("start_s") or 0.),
                                                            times[cid][1], work.take_dur(clip.take))
                if invalid or not any(r["text"] for r in visible):
                    raise ProjectError.refused(t("No complete transcript within this clip.", "此片段内没有完整的转写。"))
                rows.extend(row["text"][:180] for row in visible[:10])
        if finish:
            check()
            notes, reports = finish(chat, work, draft, touched, final, cancel)
            rows.extend(notes)
            evidence.extend(reports)
        check()
        if not (backgrounds or changes or window or finish):
            take = tasks.full_take(edit, plan, touched, "plan", rows)
            if take:
                return dict(guard(take), evidence=evidence)
        if len(touched) == 1 and 0 in backgrounds:
            card = tasks._listen(edit, touched[0], True, t, rows, intent="plan", guard=guard)
        else:
            balance = review.dialogue_margin(work, draft, at, length, t)
            card = guard(edit.offer("plan", t("Review the draft", "审听草稿"),
                                    t("Only the previewed changes will be applied.", "仅应用已预览的改动。"),
                                    audio=edit.compare(at, length), details=[*rows, balance["summary"]], target=touched[-1]))
            card["mix_check"] = balance
        return dict(card, evidence=evidence)
