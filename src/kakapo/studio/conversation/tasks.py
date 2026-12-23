"""Recipe planning and audition on the real, shared executor. Only an exact approved draft goes live."""
from __future__ import annotations

import json
import tempfile
from contextlib import ExitStack
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from kakapo import activity, budgets, recipes
from kakapo.project.model import MAX_S, ProjectError
from kakapo.project.store import ProjectStore
from kakapo.reviewer import content
from kakapo.runtime.plans import references
from kakapo.studio import backing, recipe_steps, sound_request

from . import balance, mix, model_catalog_ops, review, shared_dub, shared_translate, speech, stems, transcripts
from .context import editable, link
from .planning import StepFailure
from .preview import Edit, verify
from .preview import verify_media as _verify_media
from .review import review_draft
from .turns import report_progress


def _schedule(proposals):
    """Recipes number intermediate results from zero. Rebase references when joining multiple recipes."""
    plan = []
    for item in proposals:
        offset = len(plan)
        for step, info in zip(deepcopy(item["plan"]), item["preview"], strict=True):
            for ref in references(step):
                ref["step"] += offset
            step["plugin"] = info["model"]["id"]
            plan.append(step)
    return plan


def _details(proposals, lang, *, batch=False):
    rows = []
    for proposal in proposals:
        for step, info in zip(proposal["plan"], proposal["preview"], strict=True):
            what = info["what"][lang]
            if not batch and "start_s" in step["args"]:
                what = f"{step['args']['start_s']:g} s · {what}"
            for key in ("text", "words", "how"):
                if isinstance(step["args"].get(key), str) and step["args"][key]:
                    what += " · " + step["args"][key]
            if info.get("model"):
                what += " · " + info["model"]["name"]
            rows.append(what)
            if info.get("missing"):
                rows.append(info["missing"][lang])
    return rows






def _local(plugin):
    return not plugin.remote and getattr(getattr(plugin, "variant", None), "network", None) != "run"


def _check_translation(work, draft, step, status, t):
    # Translate.apply builds clips from returned IDs. It cannot retain failure
    # flags, and a repeated ID can silently overwrite a complete translation.
    try:
        [key] = status["artifacts"]
        data = json.loads(work.recording_path(key).read_text(encoding="utf8"))
        segments = data["segments"]
        clips = [draft.clip(cid) for cid in status["clips"]]
        actual = {r["id"]: r["text"].strip() for r in segments}
        expected = {c.payload["source"]["segment"]: c.payload["text"] for c in clips}
        if (transcripts.incomplete(data) or not actual or len(actual) != len(segments) or actual != expected
                or any(c.payload.get("lang") != step["args"]["to"] for c in clips)):
            raise ValueError
    except (AttributeError, OSError, KeyError, ValueError, TypeError):
        raise ProjectError.refused(t("The translation was incomplete or did not match the requested dub. Check the language and transcript.",
                             "译文不完整或与所需配音不符，请检查语言和转写。")) from None


class ExecutorSteps:
    """The executor's steps as job steps of the live activity, from its own status: started when the executor starts
    them, with measured progress only (item counts it reports, the worker's fraction, its stage), ended with their
    real state. The overall measured fraction also reaches the job's poll."""

    def __init__(self):
        self._open = {}  # step index -> (ExitStack, activity step)
        self._ended = set()

    def update(self, status):
        steps = status.get("steps") or ()
        for st in steps:
            index = st.get("index")
            if index in self._ended or st.get("state") in (None, "waiting"):
                continue
            if index not in self._open:
                stack = ExitStack()
                op = str(st.get("op") or "")
                handle = stack.enter_context(activity.step("job", op, label=op.split("/")[0].replace("_", " ").capitalize()))
                self._open[index] = stack, handle
            stack, handle = self._open[index]
            self._progress(handle, st)
            if st["state"] in ("done", "failed", "cancelled"):
                self._end(index, st)
        if any(st.get("state") in ("done", "failed", "cancelled") or st.get("frac") or st.get("stage") for st in steps):
            detail = status.get("progress")
            if detail is None:
                report_progress(status.get("frac"))
            else:
                report_progress(detail.get("fraction") if detail["source"] == "measured" else None)

    @staticmethod
    def _progress(handle, st):
        # The progress contract (docs/design/LIVE_ACTIVITY.md, Progress counts): `items` is the step's total and
        # `failed_items` its failed items; done counts every finished item, failed ones included. The executor says
        # how many finished only when the step ended with all of them (done, or failed with every item failed).
        items = st.get("items") if isinstance(st.get("items"), int) and st.get("items") > 0 else None
        failed = st.get("failed_items") if items is not None and isinstance(st.get("failed_items"), int) else None
        finished = st.get("state") == "done" or (st.get("state") == "failed" and failed == items)
        done = items if items is not None and finished else None
        # The executor's fraction is measured once a step has started work (a stage) or moved; before, it is unknown.
        frac = st.get("frac") if isinstance(st.get("frac"), (int, float)) and (st.get("frac") or st.get("stage")) else None
        work = st.get("progress")
        if work is not None:
            # Job estimates stay explicitly marked. The activity fraction remains measured-only.
            frac = None
            done = st.get("completed_items") if items and items > 1 else done
        handle.progress(done=done, total=items, failed=failed, frac=frac, stage=st.get("stage") or None, **({"work": work} if work else {}))

    def _end(self, index, st):
        stack, handle = self._open.pop(index)
        self._ended.add(index)
        if st.get("state") == "cancelled":
            handle.outcome("interrupted")
        elif st.get("state") == "failed" or st.get("failed_items"):
            handle.outcome("failed", code="budget_exceeded" if st.get("budget") else None)
        stack.close()

    def close(self, stopped=False):
        """End steps still open when the job stops waiting on the executor."""
        for index in list(self._open):
            stack, handle = self._open.pop(index)
            self._ended.add(index)
            handle.outcome("interrupted" if stopped else "failed")
            stack.close()


def _render(executor, project, plan, work, cancel, t, *, staged=None, results=None):
    """Hold the private project until the worker actually finishes, including after a cancel."""
    verify(executor.store, project)
    executor.refresh()
    for step in plan:
        plugin, _, missing = executor.choice(step, staged or project)
        if not plugin or plugin.id not in executor.ready() or not _local(plugin) or missing:
            raise ProjectError("The chosen local model is unavailable. Review its setup in Models.")
    # Pending speech clips have a saved script and no previous audio key.
    inputs = {project.clip(s["clip"]).take for s in plan if isinstance(s.get("clip"), str)} - {None}
    _verify_media(work, inputs, t)
    private = stems.private_copy(staged or project, plan)
    private.remote = False  # A later executor refresh must never enable a remote fallback for a local preview.
    work.save(private)
    job = executor.start(project.id, plan, preview_store=work)
    stopped = False
    reported = ExecutorSteps()
    try:
        while True:
            status = executor.wait(job, timeout=.2)
            if status is None:
                raise ProjectError("The render expired.")
            reported.update(status)
            if status["state"] in ("done", "cancelled", "failed"):
                break
            if cancel.is_set() and not stopped:
                executor.cancel(job)
                stopped = True
    finally:
        reported.close(stopped=stopped or cancel.is_set())
    if cancel.is_set() or status["state"] == "cancelled":
        raise ProjectError("Preview cancelled. The project is unchanged.")
    for index, st in enumerate(status["steps"]):
        if st.get("budget"):
            raise budgets.BudgetExceeded.of(st["budget"])
        if st["state"] != "done" or st.get("failed_items"):
            if results is not None or st.get("problem"):
                raise StepFailure(plan, index, t, problem=st.get("problem"), steps=status["steps"])
            raise ProjectError(st.get("error") or status.get("error") or "The preview was incomplete. The timeline is unchanged.")
    if status["state"] != "done":
        raise ProjectError(status.get("error") or "The preview failed.")
    verify(executor.store, project)
    draft = work.load(project.id)
    draft.remote = project.remote
    touched = list(dict.fromkeys(c for s in status["steps"] for c in s["clips"]))
    if any(draft.clip(cid).status == "failed" for cid in touched) or not touched:
        raise ProjectError("No complete take was created.")
    outputs = {k for s in status["steps"] for k in s.get("artifacts", [])}
    for cid in touched:
        clip = draft.clip(cid)
        if clip.take:
            outputs.add(clip.take)
        if clip.kind == "speech" and cid not in project.clips:
            # Automatic dubbing cuts a reference per line outside the worker's result list.
            for ref in (clip.payload.get("voice") or {}).get("refs", []):
                outputs.add(ref["audio"] if isinstance(ref, dict) else ref)
    _verify_media(work, outputs, t)
    for step, result in zip(plan, status["steps"], strict=True):
        if step["op"] == "translate/1":
            _check_translation(work, draft, step, result, t)
    if results is not None:
        results.extend(tuple(st["clips"]) for st in status["steps"])
    return draft, touched, inputs | outputs


def _batch_positions(work, draft, touched, start=0.):
    cursor = start
    for cid in touched:
        clip = draft.clip(cid)
        clip.placement = {"start_s": round(cursor, 6)}
        duration = work.take_dur(clip.take)
        if not duration or cursor + duration > MAX_S:
            raise ProjectError("The dialogue does not fit this timeline. Choose an earlier start.")
        cursor += duration + .25


def full_take(edit, plan, touched, intent, rows):
    """A single new, unprocessed take is its own audition, even over a populated timeline."""
    if len(plan) != 1 or plan[0]["op"] not in {"music/1", "sfx/1", "speak/1"} or len(touched) != 1:
        return None
    cid = touched[0]
    if cid in edit.before.clips:
        return None
    clip = edit.after.clip(cid)
    track = edit.after.track(clip.track)
    if (not clip.take or clip.gain_db or clip.pan or track.gain_db or track.mute
            or clip.trim.get("end_s") is not None or any(clip.trim.values())):
        return None
    t = edit.t
    title = t("Review the new take", "试听新生成的音频")
    detail = t("You’re hearing the new take on its own. Use Solo on its track to hear it this way on the timeline.",
               "此处单独播放完整的新音频。在时间线上可点击该音轨的“独奏”按钮单独收听。")
    if any(tr.solo for tr in edit.after.tracks) and not track.solo:
        detail = t("Another track has Solo enabled. Switch Solo to the new track to hear this take alone on the timeline.",
                   "其他音轨已开启独奏。请切换到新音轨独奏，以便在时间线上单独收听。")
    audio = [dict(label=t("Full take", "完整音频"), url=f"/api/artifacts/{clip.take}/audio")]
    if intent != "plan":
        when, duration = edit.store.times(edit.after)[cid]
        rows = [f"{clip.name or cid} · {when:.2f} s · {duration:.2f} s", *rows]
    return edit.offer(intent, title, detail, audio=audio, details=rows, target=cid)


def _listen(edit, cid, background, t, rows, *, intent, batch=False, batch_start=0., guard=None):
    new, store = edit.after, edit.store
    when, duration = store.times(new)[cid]
    c = new.clip(cid)
    name = c.name or cid
    solo = []
    if c.take and not c.trim.get("start_s") and c.trim.get("end_s") is None:
        label = t("Source", "原录音") if intent == "transcribe" else t("New take", "新录音")
        solo.append(dict(label=label, url=f"/api/artifacts/{c.take}/audio"))
    if batch:
        name = t("Dialogue batch", "批量台词")
        solo = []  # A single last take would not represent this batch.
        when, duration = batch_start, when + duration - batch_start
    if intent == "transcribe":
        words = c.checks.get("transcript", {}).get("segments") or []
        visible, invalid = content.visible_segments(words, float(c.trim.get("start_s") or 0.), duration, store.take_dur(c.take))
        if invalid or not any(r["text"] for r in visible):
            raise ProjectError.refused(t("No complete timed transcript in the selected clip.", "所选片段中没有完整且带时间戳的转写。"))
        rows += [r["text"] for r in visible if r["text"]][:12]
    try:
        audio = edit.compare(max(when - 1, 0), min(35., duration + 2), extra=solo)
    except (ProjectError, ValueError, OSError):
        audio = solo
        rows += [t("Finish incomplete tracks for a mix preview.", "请完成缺失的音轨以便试听混音。")]
    checks, mix_check = rows, None
    if background and len(audio) >= 2:
        mix_check = review.dialogue_margin(store, new, max(when - 1, 0), min(35., duration + 2), t)
        rows = [mix_check["summary"], *rows]
    desc = t("Only this layer will be added. Existing dialogue stays in place.", "只会添加此音层，保留原对白。") if background else t(
        "Review this result before adding it. The saved project is unchanged.", "请先检查此结果，已保存的项目尚未改动。")

    def revise(*, delta_db):
        # This operation only adjusts the level of the private, already-rendered take.
        verify(edit.store, edit.before)
        updated = Edit(edit.studio, edit.before, t)
        updated.after = deepcopy(new)
        layer = updated.after.clip(cid)
        layer.gain_db += delta_db
        return _listen(updated, cid, background, t, checks, intent=intent, guard=guard)

    state = {"revise": revise, "level": revise} if not batch and background else None
    label = f"{name} · {when:g} s · {duration:.2f} s"
    if background:
        label += f" · {c.gain_db:+g} dB"
    proposal = edit.offer(intent, label, desc, audio=audio, details=rows, target=cid, state=state)
    proposal["mix_check"] = mix_check
    return guard(proposal) if guard else proposal


def layer_window(context, view, t):
    """The clicked clip's span on the project clock. A direct layer stays inside it."""
    cid = context.get("clip")
    if not cid or "rangeStart" in context or cid not in view["clips"]:
        raise ProjectError.refused(t("Select one whole clip for this layer.", "请为此音层选择一个完整片段。"))
    clip = view["clips"][cid]
    return clip["start_s"], clip["dur_s"]


def within_clip(window, at, seconds, t, *, rate=None):
    """Use the trimmed clip clock and allow only the renderer's nearest-sample rounding."""
    start, length = window
    rounding = .5 / rate if rate else 1e-6
    if not (type(at) in (int, float) and type(seconds) in (int, float)
            and start <= at and 0 < seconds and at + seconds <= start + length + rounding):
        raise ProjectError.refused(t("Keep the new layer inside this clip or open the project assistant.",
                             "请将新音层限制在当前片段内，或打开项目助手。"))


def check_layers(work, original, draft, touched, window, t):
    """Check actual rendered media, including any crossfaded loops, against the same selection."""
    times = work.times(draft)
    for key in touched:
        if key not in original.clips and draft.clip(key).kind in {"effect", "music"}:
            rate = work.artifacts.record(draft.clip(key).take).get("sample_rate")
            within_clip(window, *times[key], t, rate=rate)


def _audition(studio, project, plan, background, t, intent, batch, cancel, *,
              batch_start=0., actor=None, pending=None, dialogue_only=False, loop_to=None, window=None, role=None):
    executor = studio.workflow.plans
    edit = Edit(studio, project, t)
    # Store all layers and takes in a temporary timeline. Reuse the content-addressed artifact cache
    # for the rendered files so accepting a preview never renders a different random take.
    with tempfile.TemporaryDirectory(prefix="kakapo-draft-") as scratch:
        work = ProjectStore(Path(scratch), executor.artifacts)
        if actor:
            actor.verify(studio, project, t)
        if pending:
            draft, touched, media = pending.render(work, plan, cancel, t)
        else:
            draft, touched, media = _render(executor, project, plan, work, cancel, t)
        if actor:
            actor.verify(studio, project, t)
            if len(touched) != len(plan) or any(cid in project.clips for cid in touched):
                raise ProjectError.refused(t("A speech preview must create a new clip per line.", "语音试听必须为每句新建一个片段。"))
            for cid in touched:
                actor.annotate(draft.clip(cid), t)
        if batch:
            if len(touched) != len(plan) or any(cid in project.clips for cid in touched):
                raise ProjectError("A dialogue batch requires one new clip per line.")
            _batch_positions(work, draft, touched, batch_start)
        cid = touched[-1]
        if background or role:
            c = draft.clip(cid)
            if cid in project.clips:
                raise ProjectError("The new sound requires its own layer.")
            track = draft.track(c.track)
            if loop_to:
                if track.kind != "effects" or len(touched) != 1 or len(plan) != 1 or plan[0]["op"] != "sfx/1":
                    raise ProjectError("The requested background needs a single continuous sound source.")
                mix.loop_source(work, c, loop_to)
                media.add(c.take)
                c.extra["training_allowed"] = False
            if track.kind == "effects":
                track.extra["layer"] = role or "ambience"
            if background and track.kind in {"effects", "music"}:
                _balance(work, draft, c)
        backing.route_generated(project, draft, plan)
        work.save(draft)
        if window:
            check_layers(work, project, draft, touched, window, t)
        edit.after = draft

        def guard(proposal):
            def save():
                if actor:
                    actor.verify(studio, project, t)
                with executor.store.lock:
                    _verify_media(executor.store, media, t)
                    return proposal["execute"]()

            return dict(proposal, execute=save)

        if intent in stems.ACTIONS:
            options = {"dialogue_only": True} if dialogue_only else {}
            return guard(stems.offer(edit, work, executor, touched, intent, plan[0]["clip"], t, cancel, **options))
        if intent == "add-speech":
            times = work.times(draft)
            clips = [(*times[key], draft.clip(key), None) for key in touched]
            scripts = [step["args"]["text"] for step in plan if "text" in step["args"]]
            rows = review.spoken(work, executor, draft, clips, "game_dialogue" if batch else "voiceover", t, cancel, scripts=scripts)
        else:
            rows = review_draft(work, executor, draft, cid, intent, t)
        if cancel.is_set():
            raise ProjectError("Preview cancelled. The timeline is unchanged.")
        proposal = None
        if not (background or batch or pending or window):
            proposal = full_take(edit, plan, touched, intent, rows)
        if proposal:
            proposal = guard(proposal)
        else:
            proposal = _listen(edit, cid, background, t, rows, intent=intent, batch=batch, batch_start=batch_start, guard=guard)
        if actor:
            proposal["details"].insert(0, t("Voice", "声音") + " · " + actor.name)
        return proposal


def _balance(store, project, clip):
    """Use a conservative bed level relative to audible dialogue. Never apply gain to a source clip."""
    _, seconds = store.times(project)[clip.id]
    level = balance.source(store, clip)
    if level < balance.SILENT_DB:
        raise ProjectError("The generated background is nearly silent. Choose another prompt.")
    speech = balance.speech(store, project, clip)
    target = min(-33., max(-43., speech - balance.UNDER_DB)) if speech is not None else -36.
    clip.gain_db = round(min(9., max(-42., target - level)), 1)
    if seconds > .25:
        clip.trim["fade_out_s"] = min(.32, seconds / 8)


@lru_cache(maxsize=1)
def templates():
    """Packaged Studio recipes only. Plugin availability is resolved per request."""
    return {item["id"]: item for item in recipes.load()}


def choices(executor, project, context, previous):
    """Self-contained tools provided by the current clip and installed plugins.

    The app supplies the sole input. Tasks needing words, timing, a voice or
    any other parameter keep their own parameter and consent collection.
    """
    cid = context.get("clip")
    if (not project or not cid or context.get("dirty") or "rangeStart" in context
            or any(previous.get(k) for k in ("pending", "revise", "speaker", "span"))):
        return {}
    try:
        clip = editable(project, cid)
    except ProjectError:
        return {}
    if not clip.take:
        return {}
    from . import recipe_ops

    menu = {i["id"]: i["title"]["en"][:100] for i in templates().values()
            if i["needs"] == "clip" and clip.kind in i["kinds"] and not i["params"]}
    for key, (_, spec) in recipe_ops.legacy(executor, project, context, previous).items():
        menu[key] = spec.purpose
    return menu


def selected(studio, project, context, previous, director, t, recipe, *, recipe_args=None, dialogue_only=False):
    """Bind an offered recipe to the selected clip. Only typed registry calls provide public arguments."""
    if ":" in recipe:
        from . import recipe_ops
        from .dialogue import Dialogue

        available = recipe_ops.legacy(studio.workflow.plans, project, context, previous)
        if recipe not in available:
            raise ProjectError(t("The recipe is no longer available.", "此任务已不可用。"))
        name, spec = available[recipe]
        return spec.prepare(Dialogue(studio, director, context, project, previous, "", "auto"), [{"op": name}])
    return propose(studio, project, context, previous, director, t,
                   recipe=recipe, recipe_args=recipe_args, dialogue_only=dialogue_only)


def sound(studio, project, context, previous, director, t, proposal):
    """Add the model's described sound as a new layer. The selection, not the words, is the scope."""
    if "rangeStart" in context:
        return None
    timing = {k: v for k in ("start_s", "dur_s") if (v := getattr(proposal, k, None)) is not None}

    return propose(studio, project, context, previous, director, t, idea=(proposal.description, proposal.role, timing))


# A discrete event without its own duration lasts this long.
EVENT_SECONDS = 2.


def placement(view, cid, role, timing, t):
    """Where a described sound goes: the model's typed times, else the selected clip or the whole project.

    Ambience spans the rest of the clip (or project); an event lasts two seconds. Typed times must
    stay inside the selected clip. The card shows the times."""
    source = (view.get("clips") or {}).get(cid) if cid else None
    start = (source or {}).get("start_s", 0) or 0
    length = source.get("dur_s") if source else view.get("duration_s")
    at = timing.get("start_s", start)
    end = start + length if length and length > 0 else None
    if source and end is not None and not start <= at < end:
        raise ProjectError.refused(t("Choose a time inside the selected clip.", "请选择所选片段范围内的时间。"))
    if "dur_s" in timing:
        seconds = timing["dur_s"]
    elif role == "effects" or end is None or end <= at:
        seconds = EVENT_SECONDS
    else:
        seconds = round(end - at, 6)
    if source and at + seconds > end + 1e-6:
        raise ProjectError.refused(t("Keep the new sound inside the selected clip.", "请让新声音保持在所选片段之内。"))
    return dict(start_s=at, dur_s=seconds)


def propose(studio, project, context, previous, director, t, *, idea=None, recipe=None,
            recipe_args=None, dialogue_only=False, providers=None):
    """Plan one recipe from typed values: a registry recipe and its arguments, or the model's described sound."""
    executor = studio.workflow.plans
    specialist = False
    executor.refresh()
    registry = executor.registry
    # Only first-party templates enter the free-form fallback. Plugin recipes
    # require the same host projection for both typed plans and legacy Task.
    all_tasks = recipes.everything(None)
    if providers:
        # A verified plugin may supply steps in a host workflow. The host
        # keeps its own template, consent checks, review and commit logic.
        for task in all_tasks:
            if task["id"] == recipe:
                for step in task["steps"]:
                    if owner := providers.get(step["op"]):
                        step["plugin"] = owner
    offered = [recipes.view(i, registry, executor) for i in all_tasks]
    view = executor.store.view(project)
    cid = context.get("clip")
    lang = context["lang"]
    problems = []
    actor = None
    shared = shared_to = None
    loop_to = None
    window = None

    def plan(intent, target, params):
        nonlocal shared, shared_to, loop_to, window
        if context.get("direct") and intent in {"add-effect", "add-music"}:
            window = layer_window(context, view, t)
            # A recipe's default zero means the beginning of the clicked clip.
            if params.get("start_s") == 0:
                params = dict(params, start_s=window[0])
            # Validate the full placement before reducing a long bed to a reusable source.
            within_clip(window, params.get("start_s"), params.get("dur_s"), t)
        if target:
            editable(project, target)
            if cid and target != cid:
                raise ProjectError.refused(t("Select the intended clip first.", "请先选中所需片段。"))
        if intent == "add-effect" and idea and idea[1] == "ambience" and params.get("dur_s", 0.) > sound_request.TEXTURE_SECONDS:
            loop_to = params["dur_s"]
            if loop_to > 600 or loop_to + params.get("start_s", 0.) > MAX_S:
                raise ProjectError.refused(t("Choose up to ten minutes within the timeline for this background.",
                                     "请在时间线内选择最多十分钟的背景音。"))
            params = dict(params, dur_s=sound_request.TEXTURE_SECONDS)
        result = recipes.plan(intent, project, target, params, executor, all_tasks, local_only=True)
        if intent == "dub" and "translate/1" not in (providers or {}):
            if isinstance(specialist, str):
                shared_dub.require(executor, project, specialist, result)
            candidate = shared_translate.choose(executor, project, director, params.get("to"), specialist=specialist)
            if candidate and shared_dub.offer(candidate, result):
                shared, shared_to = candidate, params.get("to")
        if result.get("problem"):
            problems.append(result["problem"][lang])
        return result

    def suggested(intent, target, params):
        # A generated argument never supplies a recording path or a voice reference. The card shows any words.
        recipe = next(i for i in offered if i["id"] == intent)
        if any(p.get("type") == "voice" and params.get(p["name"]) for p in recipe.get("params", [])):
            raise ProjectError.refused(t("Select the authorized reference recording in the editor for this operation.",
                                 "请在编辑器中为此操作选择已授权的参考录音。"))
        if intent == "dub" and target != cid:
            raise ProjectError.refused(t("Select the clip to dub first.", "请先选中要配音的片段。"))
        return plan(intent, target, params)

    if recipe:
        # The registry already selected the recipe and grounded its public
        # arguments. Do not ask a second intent router to choose a different
        # operation. The ordinary protection and worker checks still apply.
        args = recipe_args or {}
        if not cid or "rangeStart" in context:
            raise ProjectError.refused(t("Select one whole clip.", "请选择一个完整片段。"))
        item = next((i for i in offered if i["id"] == recipe and i["needs"] == "clip"
                     and {p["name"] for p in i["params"]} == args.keys() and project.clip(cid).kind in i["kinds"]), None)
        if item is None:
            raise ProjectError(t("The tools for this selection changed. Ask again.", "选区的工具已更改，请重新提出请求。"))
        step, missing = dict(intent=item, clip=cid, params=args), None
    else:
        # A described sound is one new effects layer. Its description and role are the model's
        # typed values; the selection places it. A missing sound recipe is not permission to
        # substitute speech generation or modify a recording.
        item = next((i for i in offered if i["id"] == "add-effect"), None)
        if item is None or not idea:
            return None
        values = dict(placement(view, cid, idea[1], idea[2], t), prompt=idea[0])
        step, missing = recipe_steps.complete_step(item, None, values, view, cid)
    result = recipe_steps.finish([step] if step else [], view, suggested, "model", missing)
    proposals = result["proposals"]
    if not proposals:
        reason = result.get("question") or result["reply"]
        return dict(action="clarify", used=result["used"], title=t("Before we continue", "先确认一下"), detail=reason[lang])
    batch = bool(result.get("batch"))
    batch_start = result.get("start_s", 0.)
    details = _details(proposals, lang, batch=batch)
    if loop_to:
        details.append(t(f"Loop with crossfades to fill {loop_to:g} s.", f"使用交叉淡化循环铺满 {loop_to:g} 秒。"))
    if batch or (len(proposals) == 1 and proposals[0]["intent"] == "add-speech"):
        name = actor.name if actor else t("No voice specified", "未指定声音")
        languages = dict.fromkeys(p["params"]["lang"] for p in proposals)
        details.insert(0, name + " · " + ", ".join(languages))
    title = " · ".join(dict.fromkeys(i["title"][lang].rstrip("…") for p in proposals for i in offered if p["intent"] == i["id"]))
    intent = proposals[-1]["intent"]
    if dialogue_only:
        if len(proposals) != 1 or intent != "dub":
            raise ProjectError.refused(t("Request one whole-clip dub for dialogue only.", "请单独请求整个片段的纯对白配音。"))
        details.insert(0, shared_dub.dialogue_summary(t))
    if problems or not all(p["runnable"] for p in proposals):
        links = [model_catalog_ops.recipe_setup(t, executor, proposals)]
        if intent in {"add-music", "add-effect", "add-speech"}:
            links.append(link(t, "import"))
        return dict(action=intent, used=result["used"], title=title,
                    detail=t("This task needs a local model. Check Models or import a recording.", "此操作需要本机模型，请检查模型或导入录音。"),
                    warning=problems[0] if problems else t("Cannot run this plan.", "当前无法运行。"), details=details,
                    links=links)
    plan_steps = _schedule(proposals)
    for step in plan_steps:
        if step["op"] == "transcribe/1" and isinstance(step.get("clip"), str):
            source = project.clip(step["clip"])
            if source.trim.get("start_s") or source.trim.get("end_s") is not None:
                details.append(t("Transcribe the full take locally. Preview shows only complete lines inside the trim.",
                                 "在本机转写整段录音，预览只显示裁切范围内的完整句子。"))
            if source.checks.get("transcript"):
                details.append(t("Applying replaces this take’s transcript and speaker labels. Undo restores them.",
                                 "应用将替换此录音的转写及说话人标签，可通过撤销恢复。"))
    if any(step["op"] == "separate/1" for step in plan_steps):
        if len(proposals) != 1 or intent not in stems.ACTIONS or not plan_steps[0].get("clip"):
            raise ProjectError.refused(t("Preview one separation or dub at a time.", "请一次试听一个分离或配音操作。"))
        stems.check(project, plan_steps[0]["clip"], t)
        details.append(t("The original is retained as a take. Only the chosen layers play. Check the rights for each voice before continuing.",
                         "原录音保留在版本中，仅播放所选音层。继续前请核实每位说话人的声音使用授权。"))
    for step in plan_steps:
        if shared and step["op"] == "translate/1":
            continue
        plugin, _, _ = executor.choice(step, project)
        if not plugin or not _local(plugin):
            raise ProjectError.refused(t("Choose a local model in Models first.", "请先选择本机模型。"))
        if actor:
            actor.bind(step, plugin, t)
        elif intent == "add-speech" and step["op"] == "speak/1":
            speech.require_automatic(plugin, t)
    background = len(proposals) == 1 and intent in {"add-music", "add-effect"} and bool(idea and idea[1] == "ambience")
    detail = t("Render on a private timeline. Listen before applying.", "先在独立时间线上生成试听，确认后才会保存。")
    if background:
        detail = t("Audition a separate background layer under the current mix.", "单独生成背景音层，与当前混音一起试听。")
        if loop_to:
            detail = t(f"Preview {loop_to:g} s of background using a {sound_request.TEXTURE_SECONDS:g} s loop with crossfades.",
                       f"用 {sound_request.TEXTURE_SECONDS:g} 秒素材交叉淡化循环，试听 {loop_to:g} 秒的背景音。")
    if batch:
        details.append(t(f"Start at {batch_start:g} s. Sequential takes with a 250 ms gap.",
                         f"从第{batch_start:g}秒开始，按顺序排列，间隔250毫秒。"))
    if shared:
        state = shared_translate.remember(project, "", "", dialogue_only)
        return dict(action=intent, title=title, detail=shared.describe(t, shared_to),
                    details=details, warning=shared_translate.alternative(t),
                    confirm=t("Preview translated lines", "预览译文"), state=state,
                    render=lambda cancel: shared_dub.preview(studio, shared, plan_steps, state, cancel, t, dialogue_only=dialogue_only))
    def render(cancel):
        return _audition(studio, project, plan_steps, background, t, intent, batch, cancel,
                         batch_start=batch_start, actor=actor, dialogue_only=dialogue_only, loop_to=loop_to,
                         window=window, role=idea[1] if idea else None)
    return dict(action=intent, title=title, detail=detail, details=details, used=result["used"],
                confirm=t("Render preview", "生成试听"), render=render)
