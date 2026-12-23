"""Turn a recipe's intermediate stems into a reversible, audible edit.

Avoid playing stems on top of the original. Built-in tasks can replace
the selected take. Plugin recipes add isolated tracks for each output
and mute only the selected clip, unless the recipe keeps the original.
"""
from __future__ import annotations

import math
import tempfile
from copy import deepcopy
from pathlib import Path

import numpy as np
import soundfile as sf

from kakapo.cinematic.levels import dialogue_gain
from kakapo.project.model import ProjectError
from kakapo.project.store import hidden_last

from .context import editable

ACTIONS = {"dub", "remove-music"}


def check(project, source, t):
    clip = editable(project, source)
    # The separator can intentionally reuse its own outputs. A conversational
    # preview must not refresh earlier manual work or duplicate a previous dub.
    if any(c.payload.get("source") == source and c.payload.get("stem") for c in project.clips.values()):
        raise ProjectError.refused(t("This recording has separate stems already. Select the original in a new clip or undo the previous separation.",
                             "该录音已有分离音轨。请在新片段中选择原录音，或撤销上次分离。"))
    if clip.mute or project.track(clip.track).mute or any(track.solo for track in project.tracks):
        raise ProjectError.refused(t("Unmute the source and clear solo before comparing the new layers.",
                             "请先取消原轨静音和独奏，再对比新音层。"))


def private_copy(project, plan):
    isolated = deepcopy(project)
    if any(step["op"] == "separate/1" for step in plan):
        # The recipe targets tracks by name. Reserve fresh tracks even when
        # the user already has a track called “music”, “speech” or “speech (zh)”.
        for track in isolated.tracks:
            track.name = track.id
    return isolated


def _spoken(stem, lines, times, source, t):
    """Pair translations with whole transcript segments in original take coordinates."""
    tr = stem.checks.get("transcript") or {}
    start, duration = times[source.id]
    lo = float(source.trim.get("start_s") or 0.)
    hi = lo + duration
    expected = {}
    invalid = t("The dub is missing a complete, timed translation. Check the transcript and trim.",
                "未能获得完整的定时译文，请检查转写和裁切范围。")
    if tr.get("take") != stem.take:
        raise ProjectError(invalid)
    for seg in tr.get("segments") or ():
        a, b = seg["start"], seg["end"]
        if not str(seg.get("text") or "").strip() or b <= lo or a >= hi:
            continue
        if not lo <= a < b <= hi + .001 or not seg.get("id") or seg["id"] in expected:
            raise ProjectError(invalid)
        expected[seg["id"]] = seg
    if not expected or len(expected) != len(lines):
        raise ProjectError(invalid)
    checked = []
    for clip in lines:
        link = clip.payload.get("source")
        if not isinstance(link, dict) or link.get("clip") != stem.id:
            raise ProjectError(invalid)
        seg = expected.pop(link.get("segment"), None)
        at, length = times[clip.id]
        if not seg or not clip.take or not clip.payload.get("text") or abs(at - (start + seg["start"] - lo)) > .002:
            raise ProjectError(invalid)
        checked.append((at, length, clip, seg))
    checked.sort(key=lambda row: row[0])
    for i, (at, length, clip, _) in enumerate(checked):
        limit = checked[i + 1][0] if i + 1 < len(checked) else start + duration
        if at + length > limit + .002:
            raise ProjectError(t(f"The dub at {at:.2f} s would overlap the next line or run past this recording. Shorten the text in the editor.",
                                 f"{at:.2f} 秒的配音会与下一句重叠或超出片段，请先在编辑器中缩短译文。"))
    return checked


def _balance(work, reference, pairs, t):
    """Match active speech per line, preserving the source performance's dynamics."""
    with sf.SoundFile(work.artifacts.path(reference)) as file:
        for _, _, clip, segment in pairs:
            file.seek(round(segment["start"] * file.samplerate))
            original = file.read(round((segment["end"] - segment["start"]) * file.samplerate),
                                 dtype="float32", always_2d=True)
            voice, rate = sf.read(work.artifacts.path(clip.take), dtype="float32", always_2d=True)
            if not len(voice) or not np.isfinite(voice).all() or np.max(np.abs(voice)) < .001:
                raise ProjectError.refused(t("A translated line is silent. Recheck its recording.", "译文台词中有无声片段，请先检查录音。"))
            if not len(original) or not np.isfinite(original).all() or np.max(np.abs(original)) < .001:
                continue
            delta = dialogue_gain(voice, rate, clip.pan, False) - dialogue_gain(original, file.samplerate, clip.pan, False)
            peak = float(np.max(np.abs(voice))) * math.sqrt(1 + abs(clip.pan))
            delta = min(delta, max(0., -2 - 20 * math.log10(peak)))
            if abs(delta) > 1:
                clip.gain_db = round(float(np.clip(clip.gain_db + np.clip(delta, -12., 15.), -60., 24.)), 1)


def arrange(edit, work, draft, touched, intent, source, t):
    """Validate all intermediate outputs before deriving the new project."""
    original = edit.before
    check(original, source, t)
    prior = original.clip(source)
    active = "music" if intent == "dub" else "speech"
    existing = {tr.id for tr in original.tracks}
    new = set(draft.clips) - set(original.clips)
    if new != set(touched) or any(draft.clip(k).track in existing for k in new):
        raise ProjectError.refused(t("Could not isolate the new tracks.", "无法分离新音轨。"))
    stems, spoken = {}, []
    for cid in touched:
        clip = draft.clip(cid)
        if clip.payload.get("source") == source and clip.payload.get("stem"):
            stems[clip.payload["stem"]] = clip
        else:
            spoken.append(clip)
    if set(stems) != {"music", "speech"} or len(touched) != len(spoken) + 2 or bool(spoken) != (intent == "dub"):
        raise ProjectError.refused(t("Both stems and all requested lines are required.", "需要两个分离音轨及所有请求的台词。"))
    times = work.times(draft)
    for stem in stems.values():
        if (not stem.take or draft.track(stem.track).clips != [stem.id]
                or abs(work.take_dur(stem.take) - work.take_dur(prior.take)) > .001):
            raise ProjectError.refused(t("The separated tracks do not match the source length.", "分离音轨与原录音长度不一致。"))
    pairs = _spoken(stems["speech"], spoken, times, prior, t) if spoken else []
    chosen = stems[active]
    other = stems["speech" if active == "music" else "music"]
    drafts = [tr for tr in draft.tracks if tr.id not in existing and tr.id != chosen.track]
    # Bring only newly made tracks back into a pristine copy. Preserve
    # unrelated clips, hidden tracks, anchors, faders and transcript history.
    merged = deepcopy(original)
    level = original.track(prior.track).gain_db
    for tr in drafts:
        tr.mute = tr.id == other.track
        tr.gain_db = level
        if tr.mute:
            tr.name = t("Original speech", "原人声") if intent == "dub" else t("Separated background", "分离背景")
        merged.tracks.append(tr)
        for cid in tr.clips:
            clip = draft.clip(cid)
            clip.pan, clip.gain_db = prior.pan, prior.gain_db
            merged.clips[cid] = clip
    hidden_last(merged)
    if pairs:
        _balance(work, stems["speech"].take, pairs, t)
    work.save(merged)
    after, _ = work.add_take(merged.id, source, chosen.take)
    updated = work.times(after)
    if any(updated[cid] != point for cid, point in edit.store.times(original).items()):
        raise ProjectError.refused(t("The edit would shift an existing clip.", "此操作会移动已有片段。"))
    edit.after = after
    return pairs


def _silent_take(work, clip, cancel):
    """An exact silent take preserves trims and anchors without muting a shared track."""
    store = work.artifacts
    parent = store.record(clip.take)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "dialogue-only.flac"
        with sf.SoundFile(store.path(clip.take)) as source:
            rate, channels, frames = source.samplerate, source.channels, source.frames
        if not 8000 <= rate <= 192000 or not 1 <= channels <= 2 or frames < 1:
            raise ProjectError("Unsupported backing format.")
        zeros = np.zeros((65536, channels), dtype=np.int16)
        with sf.SoundFile(path, "w", rate, channels, subtype="PCM_16") as out:
            out.comment = f"Kakapo · mute · {clip.take}"
            for start in range(0, frames, len(zeros)):
                if cancel.is_set():
                    raise ProjectError("Preview cancelled.")
                out.write(zeros[:frames - start])
        return store.put(path, origin="made", op="mute", inputs=[clip.take], licence=parent["licence"],
                         args={"training_allowed": False})


def offer(edit, work, executor, touched, intent, source, t, cancel, *, dialogue_only=False):
    from kakapo.reviewer import backing

    from . import preview, review

    if dialogue_only and intent != "dub":
        raise ProjectError.refused(t("Choose a dubbing task for dialogue only.", "仅对白选项适用于配音。"))
    pairs = arrange(edit, work, edit.after, touched, intent, source, t)
    active = edit.after.clip(source)
    if pairs:
        first = pairs[0]
        when, duration = work.times(edit.after)[source]
        start = max(when - 1., 0.)
        total = when + duration - start + 1.
        title = t(f"Dub · {len(pairs)} lines", f"配音 · {len(pairs)} 句")
        description = t("The source switches to its backing take. Translated lines are editable. Original speech is muted and the original take stays available.",
                        "源片段切换为背景声版本，译文台词可单独编辑。原人声静音，仍可选择原录音。")
        if dialogue_only:
            quiet = _silent_take(work, active, cancel)
            edit.after, active = work.add_take(edit.after.id, source, quiet)
            if work.times(edit.after)[source] != (when, duration):
                raise ProjectError.refused(t("Muting the bed would shift the timeline.", "背景静音后时间轴会偏移。"))
            description = t("Dubbed dialogue only. The original and separated background are available as alternate takes.",
                            "仅保留配音对白。可在录音版本中找回原录音和分离的背景音。")
        rows = review.spoken(work, executor, edit.after, pairs, "dubbing", t, cancel)
        if not dialogue_only:
            ref = edit.after.clip(first[2].payload["source"]["clip"])
            warning = backing.residual(
                work.artifacts.path(ref.take), work.artifacts.path(active.take),
                float(active.trim.get("start_s") or 0), min(35. + start - when, duration),
                dialogue=((at - when, at - when + size) for at, size, _, _ in pairs),
            )
            if warning:
                at = when + warning.at_s
                rows.insert(0, t(f"At {at:.1f} s the faint backing follows the source voice ({warning.level_db:.0f} dB). "
                                 "Listen for original speech or request a dialogue-only dub.",
                                 f"{at:.1f} 秒处的微弱背景声与原人声同步（{warning.level_db:.0f} dB）。请复听是否有原声残留，或要求仅配音对白。"))
        if any(clip.gain_db != active.gain_db for _, _, clip, _ in pairs):
            rows.insert(0, t("Matched levels to the source speech. Adjust each line in the inspector.",
                             "已按原人声匹配音量，可在检查器中逐句调整。"))
        tracks = {clip.track for _, _, clip, _ in pairs}
        solo = edit.studio.listen(t("Dubbed voices", "配音人声"),
                                  preview.sample(edit.after, work.artifacts, start, min(35., total), selected=tracks))
        target = first[2].id
    else:
        when, duration = work.times(edit.after)[source]
        start, total = max(0., when - 1.), duration + 2.
        title = t("Isolated voice", "分离人声")
        description = t("The voice becomes a new take. The backing track starts muted. Your original is still available.",
                        "人声将成为新版本，分离的背景音轨默认静音，原录音保留。")
        rows = review.review_draft(work, executor, edit.after, source, intent, t)
        solo = edit.studio.listen(title, preview.sample(edit.after, work.artifacts, when, min(duration, 35.), selected={active.track}))
        target = source
    if total > 35.:
        rows.insert(0, t(f"First 35 s of this edit from {start:.2f} s.", f"从 {start:.2f} 秒开始试听前 35 秒。"))
    if cancel.is_set():
        raise ProjectError(t("Preview cancelled.", "已取消试听。"))
    audio = edit.compare(start, min(total, 35.), extra=[solo])
    return edit.offer(intent, title, description, audio=audio, details=rows, target=target)


def offer_layers(edit, work, results, route, source, t, cancel):
    """Merge new stem tracks only. A selected clip can share its track with unrelated audio."""
    from . import preview

    names = route.stems
    original, draft = edit.before, edit.after
    check(original, source, t)
    prior = original.clip(source)
    when, duration = edit.store.times(original)[source]
    times = work.times(draft)
    existing = {tr.id for tr in original.tracks}
    new = set(draft.clips) - set(original.clips)
    invalid = t("The rendered stems do not match this recording.", "分离音轨与原录音不匹配。")
    if not results or len(results) != len(route.inputs):
        raise ProjectError.refused(invalid)
    touched = results[0]
    if new != set(touched) or len(new) != len(names) or len(touched) != len(new):
        raise ProjectError.refused(invalid)
    # Every subsequent processor must return the exact clip it was given.
    for index, ref in enumerate(route.inputs[1:], 1):
        previous = results[ref["step"]]
        expected = previous[names.index(ref["pick"])] if "pick" in ref else previous[0]
        if tuple(results[index]) != (expected,):
            raise ProjectError.refused(invalid)
    merged = deepcopy(original)
    merged.clip(source).mute = not route.keep
    rows = []
    for cid, stem in zip(touched, names, strict=True):
        clip = draft.clip(cid)
        track = draft.track(clip.track)
        start, length = times[cid]
        if (track.id in existing or track.clips != [cid] or clip.payload.get("source") != source
                or clip.payload.get("stem") != stem or not clip.take or clip.status != "ok"
                or abs(start - when) > .001 or abs(length - duration) > .001
                or abs(work.take_dur(clip.take) - work.take_dur(prior.take)) > .001):
            raise ProjectError.refused(invalid)
        track.mute = route.keep
        if clip.mute or track.solo or clip.trim != prior.trim:
            raise ProjectError.refused(invalid)
        merged.tracks.append(track)
        merged.clips[cid] = clip
        rows.append(f"{stem} · {start:.2f} s · {length:.2f} s")
    hidden_last(merged)
    work.save(merged)
    after = work.times(merged)
    if any(after[cid] != point for cid, point in edit.store.times(original).items()):
        raise ProjectError.refused(t("The edit would shift an existing clip.", "此操作会移动已有片段。"))
    if cancel.is_set():
        raise ProjectError(t("Preview cancelled.", "已取消试听。"))
    edit.after = merged
    description = t("Only the original clip is muted. The new tracks play together.",
                    "仅将原片段静音，新音轨将一起播放。")
    solo = merged
    if route.keep:
        description = t("The original stays audible. The new tracks start muted.",
                        "保留原声，新音轨默认静音。")
        solo = deepcopy(merged)
        for cid in touched:
            solo.track(solo.clip(cid).track).mute = False
    # Audition only the outputs the recipe processed, without the backing.
    focus = list(dict.fromkeys(row[0] for row in results[1:])) or touched
    tracks = {solo.clip(cid).track for cid in focus}
    extra = [edit.studio.listen(t("Processed tracks", "处理后的音轨"),
                                preview.sample(solo, work.artifacts, when, min(35., duration), selected=tracks))]
    return edit.offer("plan", t("Review the separated mix", "审听分轨混音"), description,
                      audio=edit.compare(when, min(35., duration), extra=extra), details=rows, target=focus[0])
