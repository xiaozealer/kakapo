"""Public approval scope derived from the draft the editor will save.

Never trust an assistant's description of which records it changed. Keep
the identifiers separate from user-editable labels. Do not include file
paths, take keys, transcript text or opaque project metadata.
"""
from __future__ import annotations

import math
from dataclasses import fields, replace

from kakapo.book_project import LINE_ID
from kakapo.project.store import hidden


def subject(kind, key, label, *, change="updated", chapter=None, **details):
    item = dict(kind=kind, id=str(key), label=label or str(key), change=change)
    if chapter is not None:
        item["chapter"] = chapter
    return {**item, **details}


def _line_id(line):
    lid = (line or {}).get(LINE_ID)
    return {"line_id": lid} if isinstance(lid, str) and lid else {}


def lines(changes):
    return [subject("line", c.i + 1, c.before.get("label") or c.before.get("voice"), chapter=c.chapter, **_line_id(c.before))
            for c in changes]


def _public_value(value):
    return type(value) in (int, bool) or (type(value) is float and math.isfinite(value))


def _controls(before, after):
    """Only the record's own mix controls. A nested gain is not an effective output level."""
    if after is None:
        return
    for field in ("gain_db", "pan", "mute", "solo"):
        new = getattr(after, field, None)
        if not _public_value(new):
            continue
        if before is None:
            # New clips in a private preview have no saved side. Omit neutral defaults.
            if new:
                yield {"field": field, "to": new}
        else:
            old = getattr(before, field, None)
            if old != new and _public_value(old):
                yield {"field": field, "from": old, "to": new}


def voice_position(chapter, number, label, old, new, *, line=None):
    item = subject("line", number, label, chapter=chapter, **_line_id(line))
    if old != new and _public_value(old) and _public_value(new):
        item["controls"] = [{"field": "pan", "from": old, "to": new}]
    return item


def _records(kind, old, new, chapter, *, positions=None, interval=None):
    for key in dict.fromkeys((*old, *new)):
        before, after = old.get(key), new.get(key)
        extra = {}
        if positions and before and after:
            a, b = positions
            if a[key] != b[key]:
                extra.update(from_position=a[key], position=b[key])
        if before == after and not extra:
            continue
        if interval and key == interval[0]:
            extra.update(start_s=interval[1], end_s=interval[2])
        if before is None:
            change = "added"
        elif after is None:
            change = "removed"
        elif before == after:
            change = "reordered"
        else:
            change = "updated"
        if controls := list(_controls(before, after)):
            extra["controls"] = controls
        yield subject(kind, key, (before or after).name, change=change, chapter=chapter, **extra)


def control_pair(before, after, subjects):
    """Anonymized controls only if they account for *every* change in the audition."""
    groups = []
    for item in subjects:
        delta = item.get("controls")
        if not delta or item["change"] != "updated" or "position" in item:
            return None
        key = item["id"]
        if item["kind"] == "track":
            old, new = before.track(key), after.track(key)
        elif item["kind"] == "clip":
            old, new = before.clip(key), after.clip(key)
        else:
            return None
        if replace(old, **{d["field"]: d["to"] for d in delta}) != new:
            return None
        groups.append(delta)
    return groups


def _lines(project):
    """A hidden track's clips that carry a book line: the chapter's lines, by clip id, with their number."""
    out = {}
    for track in project.tracks:
        if hidden(track):
            for number, cid in enumerate(track.clips, 1):
                clip = project.clips.get(cid)
                line = (clip.payload or {}).get("line") if clip else None
                if isinstance(line, dict):
                    out[cid] = number, clip, line
    return out


def timeline(before, after, *, chapter=None, interval=None):
    """Compare visible records including additions, shifted tracks and side effects.

    Track membership and order matter even when every individual clip
    survives. A range is expressed in seconds on the visible clip clock.
    A chapter's lines live on a hidden track: a change to one is a line subject.
    """
    items = []
    if chapter is None and any(getattr(before, f.name) != getattr(after, f.name)
                               for f in fields(before) if f.name not in {"tracks", "clips", "updated"}):
        items.append(subject("project", before.id, before.name))
    left, right = ({t.id: t for t in p.tracks if not hidden(t)} for p in (before, after))
    positions = tuple({key: i for i, key in enumerate(table, 1)} for table in (left, right))
    items.extend(_records("track", left, right, chapter, positions=positions))
    old = {key: c for key, c in before.clips.items() if c.track in left}
    new = {key: c for key, c in after.clips.items() if c.track in right}
    items.extend(_records("clip", old, new, chapter, interval=interval))
    old_lines, new_lines = _lines(before), _lines(after)
    for key in dict.fromkeys((*old_lines, *new_lines)):
        was, now = old_lines.get(key), new_lines.get(key)
        if was and now and was[1] == now[1]:
            continue
        number, _, line = now or was
        change = "added" if was is None else "removed" if now is None else "updated"
        items.append(subject("line", number, line.get("label") or line.get("voice"), change=change, chapter=chapter,
                             **_line_id(line)))
    return items
