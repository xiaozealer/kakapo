"""Checks and transcript edits against real project audio. All public identifiers are handles, never paths."""
from __future__ import annotations

import math
import unicodedata

from kakapo.project.model import ProjectError
from kakapo.project.store import hidden
from kakapo.reviewer import listener
from kakapo.studio import transcript_session
from kakapo.studio.review_media import validate_handles
from kakapo.studio.review_request import Request
from kakapo.studio.review_session import Reviewer

from .context import editable, kind, link
from .preview import fingerprint, verify

# The default checks for a clip, by its role. The mix defaults to mastering.
_ROLE_PROFILES = {"music": "music", "ambience": "sfx", "effects": "sfx", "speech": "voiceover"}


def evidence(report, workflow):
    """Small, non-identifying review facts for a planner. Never pass raw artifacts or model messages."""
    if not report:
        return dict(workflow=workflow, status="unavailable")
    issues = [{key: row[key] for key in ("code", "check", "at_s", "action") if key in row}
              for row in report.get("findings", [])[:8]]
    measurements = {}
    for check, values in report.get("evidence", {}).items():
        if check == "listening" and isinstance(values, dict):
            measurements[check] = listener.public_evidence(values)
            continue
        if isinstance(values, dict):
            numbers = {k: v for k, v in values.items() if type(v) in (int, float) and math.isfinite(v)}
            if numbers:
                measurements[check] = numbers
    return dict(workflow=workflow, checked=list(report.get("checked", ())), findings=issues, measurements=measurements,
                missing=list(report.get("missing", ())), uncertain=list(report.get("uncertain", ())),
                recommendation=report.get("recommendation", "ask"))


def report_lines(report, t):
    if not report:
        return [t("Review unavailable. Listen before applying.", "审听暂不可用，请先试听。")]
    rows = [t("Checked", "已检查") + " · " + ", ".join(report["checked"])] if report.get("checked") else []
    if note := listener.summary(report, t):
        rows.append(note)
    for row in report["findings"][:8]:
        at = row["at_s"]
        words = row["message"]
        if isinstance(words, dict):
            words = t(words.get("en", ""), words.get("zh", words.get("en", "")))
        rows.append((f"{at:.2f} s · " if at is not None else "") + str(words))
    if report["missing"]:
        rows.append(t("Unavailable", "暂不可用") + " · " + ", ".join(report["missing"]))
    if report["uncertain"]:
        rows.append(t("Listen for", "请留意") + " · " + ", ".join(report["uncertain"]))
    return rows


def _request(reviewer, project, cid, workflow, intent=None):
    options = reviewer.choices(project.id)
    target = {"clip": cid, "take": project.clip(cid).take} if cid else {"mix": True}
    return dict(contract="review/1", workflow=workflow, revision=options["revision"], target=target, intent=intent or {})


def inspect(reviewer, project, cid, workflow, intent=None):
    return reviewer.request(project.id, _request(reviewer, project, cid, workflow, intent))


def review(studio, project, cid, t, *, profile=None, intent=None, selected=False, comparisons=None):
    """Run the typed workflow's checks on one clip or the mix."""
    store = studio.workflow.plans.store
    clip = project.clip(cid) if cid else None
    workflow = "mastering"
    if clip:
        if hidden(project.track(clip.track)):
            raise ProjectError.refused(t("Open that recording in its chapter.", "请在对应章节中打开该录音。"))
        workflow = _ROLE_PROFILES.get(kind(project, clip), "recording")
    workflow = profile or workflow
    name = (clip.name or cid) if clip else project.name
    scope = project.name + (" · " + name if clip else "")
    reviewer = studio.reviewer
    state = dict(target=cid, revision=fingerprint(project))

    request = _request(reviewer, project, cid, workflow, intent)
    details = [f"{key} · {value}" for key, value in (intent or {}).items()]
    labels = {"source": t("Source", "原始片段"), "reference": t("Voice reference", "声音参考")}
    for role, (handle, description) in (comparisons or {}).items():
        request[role] = handle
        details.append(labels[role] + " · " + description)
    validate_handles(project, Request.parse(request))

    def run():
        verify(store, project)
        report = reviewer.request(project.id, request)
        audio = []
        if clip and clip.take:
            if clip.trim or comparisons:
                # A raw artifact URL plays the entire take, including discarded speech.
                data = reviewer.request(project.id, request, audition=True)
                audio.append(studio.listen(name + t(" · excerpt", " · 节选"), data))
            else:
                audio.append(dict(label=name, url=f"/api/artifacts/{clip.take}/audio"))
        elif comparisons:
            data = reviewer.request(project.id, request, audition=True)
            audio.append(studio.listen(name + t(" · mix excerpt", " · 混音节选"), data))
        for role, (_, description) in (comparisons or {}).items():
            data = reviewer.request(project.id, dict(request, role=role), audition=True)
            audio.append(studio.listen(labels[role] + " · " + description, data))
        return dict(action="review", title=t("Review", "审听") + " · " + name, detail=report["recommendation"],
                    details=report_lines(report, t), audio=audio, links=[link(t, "review")], state=state,
                    evidence=[dict(evidence(report, workflow), selected_clip=bool(cid and selected))])

    return dict(action="review", title=t("Review", "审听") + " · " + name, scope=scope, detail=workflow + " · review/1",
                details=details, confirm=t("Run local checks", "开始本机检查"), execute=run, state=state)


def check_view(chat, *, view="draft", workflow=None, scope="selection"):
    """The Reviewer's findings on the selected clip or the mix as one view shows it, as a read for the model.

    The view is the one every read uses (views.timeline): a current pending draft's after-state by default,
    rendered and checked privately through a read-only store, or the saved state with ``view: saved``. It
    offers no card and changes no turn state, so a pending draft and its approval stay exactly as they were:
    the model can generate, review and refine before the user approves. Nothing is saved.
    """
    from kakapo.reviewer.profiles import PROFILES

    from . import views

    t = chat.t
    shown = views.timeline(chat, view)
    project = shown.project
    cid = None if scope == "mix" else chat.ctx.get("clip")
    clip = None
    if cid:
        clip = project.clips.get(cid)
        if clip is None:
            raise ProjectError.refused(
                "The selected clip is not in the pending draft. Review the mix, or the saved state with view saved."
                if shown.name == views.DRAFT else "The selected clip is not in the saved state.",
                code="unknown_selection", view=shown.name)
        if hidden(project.track(clip.track)):
            raise ProjectError.refused(t("Open that recording in its chapter.", "请在对应章节中打开该录音。"))
    profile = workflow or (_ROLE_PROFILES.get(kind(project, clip), "recording") if clip else "mastering")
    if not clip and not PROFILES[profile].mix:
        raise ProjectError.refused("This workflow checks one clip. Select a clip, or choose a mix workflow.",
                                   code="needs_clip", workflow=profile)
    if clip and (clip.status != "ok" or not clip.take):
        raise ProjectError.refused("The selected clip has no finished audio to check in this view.",
                                   code="nothing_to_review", view=shown.name)
    store = chat.studio.workflow.plans.store
    reviewer = Reviewer(views.ViewStore(chat, shown.name, store), chat.studio.workflow.plans)
    # One project analysis at a time across Studio, whichever view it reads.
    reviewer.slot = chat.studio.reviewer.slot
    report = reviewer.request(project.id, _request(reviewer, project, cid, profile))
    name = (clip.name or cid) if clip else project.name
    return dict(action="review", title=t("Review", "审听") + " · " + name, view=shown.public(),
                target="clip" if clip else "mix", details=report_lines(report, t)[:24],
                evidence=evidence(report, profile))


def _normal(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _speakers(rows):
    # Segments are ordered by start. In overlapping speech the last segment to
    # end determines the left side of the next gap. Shared endings are ambiguous.
    labels, previous = {}, {}
    edge, latest = None, 0
    for row in rows:
        key = row["id"]
        labels[key] = _normal(row["speaker"]) if isinstance(row.get("speaker"), str) else ""
        previous[key] = edge
        if row["end"] > latest:
            edge, latest = key, row["end"]
        elif row["end"] == latest and labels.get(edge) != labels[key]:
            edge = None
    return labels, previous






def _select(clip, kinds, min_pause_s, speaker, available, t):
    """Choose transcript cuts from typed kinds, an optional pause threshold and one optional speaker label."""
    labels, previous = _speakers(available["segments"])
    if speaker is not None:
        known = set(labels.values()) - {"", "unknown", "未知"}
        speaker = _normal(speaker)
        if speaker not in known:
            raise ProjectError.refused(
                t("Use one exact speaker label from the transcript.", "请使用转写中的一个确切说话人标签。"),
                code="unknown_speaker", speakers=sorted(known)[:32])
    chosen = {}
    for hint in available["hints"]:
        kind_, segment = hint["kind"], hint["segment"]
        if kind_ not in kinds:
            continue
        if kind_ == "pause" and min_pause_s is not None:
            # Subtracting transcript timestamps can add a few ulps.
            if round(hint["seconds"], 9) <= min_pause_s:
                continue
        if speaker is not None:
            sides = {labels[segment]}
            if kind_ == "pause":
                sides.add(labels.get(previous[segment]))
            if speaker not in sides:
                continue
            if len(sides) > 1:
                raise ProjectError.refused(t("A pause crosses speaker turns. Choose the gap in the transcript editor.",
                                     "停顿位于不同说话人的交界处，请在转写编辑器中选择该停顿。"))
        if segment in chosen:
            raise ProjectError.refused(t("Two edits share one boundary. Select them separately in the transcript editor.",
                                 "两项剪辑共用一个边界，请在转写编辑器中分别选择。"))
        chosen[segment] = kind_
    return chosen


def cuts(studio, project, cid, t, *, kinds, min_pause_s=None, speaker=None):
    """Preview typed transcript cuts on the selected recording."""
    if not cid:
        raise ProjectError.refused(t("Select a recording first.", "请先选择录音。"))
    clip = editable(project, cid)
    if not clip.checks.get("transcript"):
        return dict(action="transcript", title=t("A timed transcript is needed", "需要带时间戳的转写"),
                    detail=t("Ask to transcribe the selected recording, then request cuts.", "请先转写所选录音，再请求剪辑。"))
    wanted = set(kinds)
    return cut_preview(studio, project, clip, t, lambda available: _select(clip, wanted, min_pause_s, speaker, available, t))


def cut_preview(studio, project, clip, t, choose):
    """Explicit segments and inferred suggestions share approval, meaning checks and undo."""
    cid = clip.id
    store = studio.workflow.plans.store

    def call(action, **body):
        return transcript_session.request(store, project.id, cid, action, body)

    available = call("inspect", take=clip.take)
    info = dict(take=clip.take, revision=available["revision"], remove=[], restarts=[], pauses=[])
    selected = choose(available)
    if not selected:
        return dict(action="transcript", title=t("No clear cuts found", "未发现明确的剪切点"), detail=t("The recording is unchanged.", "录音未改动。"))
    for segment, hint_kind in selected.items():
        info[{"pause": "pauses", "restart": "restarts"}.get(hint_kind, "remove")].append(segment)
    data = call("preview", **info)
    info["approval"] = data["approval"]
    if any(x.get("attention") for x in data["cuts"]) or available["ripple"]:
        return dict(action="transcript", title=t("Review the proposed cuts", "请检查拟剪辑的位置"),
                    detail=t("These cuts may affect meaning or later clips. Confirm them in the transcript editor.", "可能影响含义或后续片段，请在转写编辑器确认。"),
                    links=[link(t, "inspector")])
    audio = [studio.listen(t("Cut", "剪切") + f" {i + 1}", call("listen", **info, index=i)) for i in range(min(3, len(data["cuts"])))]
    duration = f"{data['before_s']:.1f} s → {data['after_s']:.1f} s"

    def save():
        with store.lock:
            verify(store, project)
            result = call("apply", **info)
            after = store.load(project.id)

        def undo():
            with store.lock:
                verify(store, after)
                call("undo", take=result["take"], source=clip.take)
            return dict(action="undo", title=t("Restored", "已恢复"), detail=clip.name, refresh="project")

        return dict(action="transcript", title=t("New take", "新录音版本"), detail=duration, refresh="project",
                    audio=[dict(label=clip.name or cid, url=f"/api/artifacts/{result['take']}/audio")], undo=undo)

    labels = {r["id"]: r.get("speaker") for r in available["segments"]}
    gaps = {h["segment"]: h["seconds"] for h in available["hints"] if h["kind"] == "pause"}
    details = []
    for cut in data["cuts"]:
        first = cut["segments"][0]
        names = dict.fromkeys(str(labels[k]) for k in cut["segments"] if labels[k])
        if cut["kind"] == "pause":
            content = t("Pause", "停顿") + f" · {gaps[first]:.2f} s"
        else:
            content = " · ".join([*names, cut["text"]])
        details.append(f"{cut['join_s']:.2f} s · " + content)
    return dict(action="transcript", title=t("Transcript cuts", "按转写剪辑"), detail=duration,
                details=details, audio=audio, confirm=t("Save a new take", "另存为新录音版本"), execute=save)


def dialogue_margin(store, project, at, seconds, t):
    """Bound the speech-band comparison to the audition and keep intelligibility advisory."""
    from kakapo.reviewer import masking
    from kakapo.reviewer.report import Review

    report = Review("mastering", {})
    masking.inspect(report, project, store.artifacts, window=(at, at + seconds))
    facts = report.evidence.get("masking", {})
    margin = facts.get("median_margin_db")
    # A layer's gain setting has no common reference with a measured level
    # difference. Supply the louder source explicitly to conversational clients.
    check = dict(scope="preview", intelligibility="requires listening")
    if report.findings:
        time = report.findings[0]["at_s"]
        check.update(masking="possible", at_s=time)
        label = t(f"Check the mix at {time:.2f} s. Dialogue may be hard to hear.",
                  f"请试听 {time:.2f} 秒处的混音，可能听不清台词。")
    elif margin is None or facts["overlap_windows"] < masking.MIN_WINDOWS:
        check.update(masking="insufficient evidence")
        label = t("Too little overlap to assess masking. Listen to the mix.",
                  "有效重叠太短，暂时无法评估遮蔽，请试听混音。")
    else:
        relation = t("above", "高") if margin >= 0 else t("below", "低")
        check.update(masking="no sustained warning", louder_in_speech_band="speech" if margin >= 0 else "backing",
                     median_difference_db=round(abs(margin), 1))
        label = t(f"Speech measured {abs(margin):.1f} dB {relation} the backing in this preview "
                  "(median in the speech band). Listen for clarity.",
                  f"试听时，台词比背景声在语音频段的电平中位数{relation} {abs(margin):.1f} dB。请试听是否清晰。")
    return dict(check, summary=label)


def review_draft(store, executor, p, cid, intent, t):
    if cid is None:
        return []
    clip = p.clip(cid)
    role = kind(p, clip)
    profile = {"effects": "sfx", "ambience": "sfx", "music": "music"}.get(role, "recording")
    if intent == "transcribe":
        profile = "transcription"
    elif intent == "remove-music":
        profile = "separation"
    try:
        result = inspect(Reviewer(store, executor), p, cid, profile)
    except (ProjectError, OSError):
        result = None
    return report_lines(result, t)


def spoken(store, executor, project, lines, workflow, t, cancel, *, scripts=None):
    """Check each spoken take against its own script. Keep issue clocks on the project timeline."""
    reviewer = Reviewer(store, executor)
    rows, checked, missing, uncertain = [], None, set(), set()
    if scripts is not None and len(lines) != len(scripts):
        raise ProjectError(t("The number of spoken lines changed.", "录制的台词数量发生变化。"))
    for index, (at, duration, clip, source) in enumerate(lines):
        if cancel.is_set():
            raise ProjectError(t("Preview cancelled.", "已取消试听。"))
        words = scripts[index] if scripts is not None else clip.payload["text"]
        goal = dict(script=words)
        if clip.payload.get("lang") in {"en", "zh"}:
            goal["language"] = clip.payload["lang"]
        if source:
            goal.update(translation=words, source_text=source["text"], cue_s=at, duration_s=source["end"] - source["start"])
        label = f"{at:.2f} s · {duration:.2f} s · "
        if len(rows) < 24:
            rows.append(label + (f"{source['text']} → " if source else "") + words)
        try:
            report = inspect(reviewer, project, clip.id, workflow, goal)
        except (ProjectError, OSError):
            rows.append(label + t("Review unavailable.", "审听暂不可用。"))
            checked = set()
            continue
        current = set(report["checked"])
        checked = current if checked is None else checked & current
        missing.update(report["missing"])
        uncertain.update(report["uncertain"])
        for finding in report["findings"]:
            message = finding["message"]
            if isinstance(message, dict):
                message = t(message.get("en", ""), message.get("zh", message.get("en", "")))
            offset = finding["at_s"]
            point = label + t("Whole line", "整句") if offset is None else f"{at + offset:.2f} s"
            rows.append(point + " · " + message)
    common = dict(checked=sorted(checked or []), missing=sorted(missing), uncertain=sorted(uncertain), findings=[])
    return report_lines(common, t) + rows
