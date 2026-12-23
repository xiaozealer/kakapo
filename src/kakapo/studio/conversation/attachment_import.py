"""Place an explicit set of attached recordings on a private audition timeline."""
from __future__ import annotations

import os
import tempfile
from typing import Literal

from pydantic import Field

from kakapo import cancellation
from kakapo.project import mixdown
from kakapo.project.artifacts import ArtifactStore
from kakapo.project.model import MAX_S, Clip, ProjectError
from kakapo.studio import backing, edit_subjects

from . import preview
from .attachments import MAX_REFERENCES
from .planning import Args, Operation
from .quantities import Gain, Seconds


class Placement(Args):
    reference: str = Field(pattern=r"^ref[1-9][0-9]*$", description="Reference label from the current attachments.")
    start_s: Seconds = Field(ge=0, lt=MAX_S, description="Absolute start in seconds on this project timeline.")
    gain_db: Gain = Field(default=0, ge=-60, le=24, description="New clip level in dB.")
    role: Literal["dialogue", "music", "effects"] = Field(default="dialogue", description="Track for this recording.")


class Place(Args):
    items: list[Placement] = Field(min_length=1, max_length=MAX_REFERENCES, description="One entry per placement. Omit comparison references.")


def _usable(ref):
    return ref is not None and (ref.kind in ("audio", "video") or ref.kind == "clip" and bool(ref.source_take))


def catalog(chat):
    if chat.ctx.get("workspace") != "timeline" or not any(_usable(a) for a in getattr(chat, "attachments", {}).values()):
        return {}
    return {"place_attachments": Operation(
        "Add attached audio, video soundtracks or pinned clip ranges to the timeline as separate editable layers. "
        "Use their ref labels. Never import reference-only material, text or saved voices. Original clips stay untouched.",
        Place, _prepare, label="Place attached recordings", label_zh="放置附件录音", external=False)}


def _stage(edit, attached, items):
    project, store, t = edit.after, edit.store, edit.t
    if any(track.solo for track in project.tracks):
        raise ProjectError.refused(t("Turn off Solo to hear the new layers.", "请关闭独奏以试听新增音层。"))
    details, imports, takes, used = [], {}, set(), set()
    for item in items:
        label, start, role = item["reference"], item["start_s"], item["role"]
        ref = attached.get(label)
        if not _usable(ref):
            raise ProjectError.refused(t("Choose attached recordings or timeline clips.", "请选择已附加的录音或时间线片段。"))
        if not ref.duration_s or start + ref.duration_s > MAX_S:
            raise ProjectError.refused(t("Keep the full recording within 24 hours.", "请将整段录音放在 24 小时范围内。"))
        if (label, start) in used:
            raise ProjectError.refused(t("The same recording is repeated at the same position.", "同一段录音在同一位置重复放置。"))
        used.add((label, start))
        name = ref.name[:200]
        track = backing.empty(project, role, role) or store._new_track(project, name, role, "anchored")
        # A copied trim keeps its original take and provenance, including voice withdrawal.
        key = ref.source_take or ref.digest
        clip = Clip(id=project.next_clip_id(), track=track.id, name=name, takes=[key], gain_db=item["gain_db"])
        if ref.source_take:
            clip.trim.update(start_s=ref.source_start_s, end_s=ref.source_end_s)
            if ref.voice:
                clip.payload["voice"] = {"name": ref.voice}
        else:
            imports[key] = ref
        takes.add(key)
        store._insert(project, track, clip, start, 0.)
        lane = {"dialogue": t("Dialogue", "对白"), "music": t("Music", "音乐"), "effects": t("Effects", "音效")}[role]
        if track.name != name:
            lane += f" ({track.name})"
        details.append(f"{label} · {name} · {lane} · {start:g} s · {clip.gain_db:+g} dB")
    return imports, takes, details


def _put(artifacts, imports, t):
    for key, ref in imports.items():
        if artifacts.put(ref.path, ext="wav", name=ref.name, share=True) != key:
            raise ProjectError(t("The attached audio changed. Attach it again.", "附件录音已更改，请重新添加。"))


def _audition(edit, imports, items):
    """Keep uploads out of the persistent artifact store until Apply, even on failure."""
    store, t = edit.store, edit.t
    with tempfile.TemporaryDirectory(dir=store.workspace / "studio") as scratch:
        private = ArtifactStore(scratch)
        # Both the mixer and its media guards use content-addressed local files.
        # Link existing takes on the same volume without copying a long project.
        for key in {c.take for c in edit.after.clips.values() if c.take} - imports.keys():
            cancellation.checkpoint()
            record = private.record_path(key)
            record.parent.mkdir(parents=True, exist_ok=True)
            src = store.recording_path(key)
            os.link(store.artifacts.record_path(key), record)
            os.link(src, record.with_suffix(src.suffix))
        _put(private, imports, t)
        # Include every insertion in a bounded set of before/after excerpts.
        starts = sorted({x["start_s"] for x in items})
        length = min(24., 36. / len(starts))
        audio, end = [], -1
        before = store.duration_s(edit.before) if any(tr.clips for tr in mixdown.playing_tracks(edit.before)) else 0
        for start in starts:
            if start + .5 < end:
                continue
            cancellation.checkpoint()
            at = max(start - .5, 0.)
            end = at + length
            suffix = f" · {at:g} s"
            if before > at:
                data = preview.sample(edit.before, private, at, length)
                audio.append(edit.studio.listen(t("Before", "原混音") + suffix, data))
            data = preview.sample(edit.after, private, at, length)
            audio.append(edit.studio.listen(t("Preview mix", "试听混音") + suffix, data))
        return audio


def _prepare(chat, steps):
    [step] = steps
    items, t = step["items"], chat.t
    edit = preview.Edit(chat.studio, chat.project, t)
    store = edit.store
    imports, takes, details = _stage(edit, chat.attachments, items)
    try:
        preview.verify_media(store, takes - imports.keys(), t)
        audio = _audition(edit, imports, items)
    except (KeyError, OSError, RuntimeError):
        raise ProjectError.refused(t("Check the attached audio and timeline recordings.", "请检查附件和时间线录音。")) from None
    count = "1 clip" if len(items) == 1 else f"{len(items)} clips"
    card = dict(action=step["op"], title=t("Place attached recordings", "放置附件录音"),
                detail=t(f"Add {count}. Existing layers stay in place.",
                         f"添加 {len(items)} 个片段，保留已有音层。"), details=details, audio=audio)

    def apply():
        with store.lock:
            preview.verify(store, edit.before)
            _put(store.artifacts, imports, t)
            preview.verify_media(store, takes, t)
            return edit.offer(**card)["execute"]()

    return dict(**card, subjects=edit_subjects.timeline(edit.before, edit.after),
                execute=apply, confirm=t("Apply to timeline", "应用到时间线"))
