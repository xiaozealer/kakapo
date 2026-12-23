"""Stream local checks of a fixed chapter in manuscript order.

The scan never edits, starts speech generation, or exports an audio file.
The editor must review a current line again before requesting a correction.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from kakapo import book_project
from kakapo.runtime import protocol
from kakapo.studio import listening


def identity(line):
    return dict(id=line.get("id"), key=line.get("key"), path=(line.get("res") or {}).get("path"))


def stamp(root, path):
    if not path:
        return None
    p = (root / path).resolve()
    if not p.is_relative_to(root) or not p.is_file():
        return None
    st = p.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def cast_snapshot(engine, chapter):
    """Freeze the assignment order and the active clips used by the listener."""
    root = Path(engine.root).resolve()
    roles, clips = [], {}
    for line in chapter:
        refs = listening.references(engine, line)
        roles.append((line.get("voice"), tuple(r.get("id") for r in refs)))
        for ref in refs:
            path = ref.get("audio")
            key = (ref.get("id"), path, ref.get("text"))
            if key not in clips:
                clips[key] = stamp(root, path)
    return getattr(engine, "bank_name", None), roles, clips


def snapshot(engine, chapter):
    """Revalidate all inputs at the end, including files read early in the scan."""
    root = Path(engine.root).resolve()
    rows = [(identity(x), x.get("label"), x.get("text"), (x.get("req") or x).get("text")) for x in chapter]
    files = {take["path"] for take, *_ in rows if take["path"]}
    return rows, {path: stamp(root, path) for path in files}, cast_snapshot(engine, chapter)


DECISIONS = "review_decisions"


def revision(project, clip, line):
    """A decision belongs to one assignment and one exact saved take, independent of its row number."""
    fields = [project.id, clip.id, clip.take, line.get("id"), line.get("key"), line.get("text"),
              line.get("label"), line.get("voice"), line.get("req")]
    return hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def disposition(project, clip, line):
    """Editorial protection is separate from writing a preference to the optional feedback log."""
    rev = revision(project, clip, line)
    stored = project.extra.get(DECISIONS, {}).get(clip.id) or {}
    active = stored.get("choice") if stored.get("revision") == rev else None
    if line.get("locked") or clip.extra.get("locked") or project.extra.get("locked"):
        return "locked"
    if line.get("approved") or clip.extra.get("approved") or active == "approve":
        return "approved"
    if active == "ignore":
        return "ignored"
    return None


def flags(project, clip, line):
    state = disposition(project, clip, line)
    return dict(revision=revision(project, clip, line), ignored=state == "ignored", locked=state in {"approved", "locked"})


def line_flags(project, line):
    if not project:
        return {}
    clip = next((c for c in book_project.narration_clips(project) if c.payload["line"].get("id") == line.get("id")), None)
    return flags(project, clip, line) if clip else {}


def inspect_chapter(executor, engine, chapter, project, *, scan=None):
    """Defer emotion estimates unless the manuscript supplies a named target."""
    session = listening.ListeningPass(executor, project)
    if scan:
        session.ready = scan.ready
    root = Path(engine.root).resolve()
    for index, line in enumerate(chapter):
        event = dict(index=index, **identity(line))
        if not event["path"]:
            yield dict(event, state="missing")
            continue
        try:
            before = stamp(root, event["path"])
            if not before:
                yield dict(event, state="unavailable")
                continue
            review = scan.cached(index) if scan else None
            if review is None:
                review = listening.inspect_line(executor, engine, line, project, chapter=chapter, include_emotion=False, session=session)
            else:
                event["reused"] = True
            if before != stamp(root, event["path"]):
                yield dict(event, state="changed")
                continue
            yield dict(event, state="checked", review=review)
        except protocol.Cancelled:
            raise
        except (OSError, ValueError, RuntimeError, protocol.WorkerError):
            yield dict(event, state="unavailable")


def line_event(event):
    """Send just the evidence the chapter view can display."""
    if "review" not in event:
        return event
    r = event["review"]
    coverage = r["checked"]
    partial = bool(r["missing"]) or not {"speaker", "transcript"}.issubset(coverage)
    return dict(
        index=event["index"],
        id=event["id"],
        key=event["key"],
        path=event["path"],
        state="checked",
        complete=not partial,
        heard=r.get("heard"),
        confirmation=r.get("confirmation"),
        differences=(r.get("differences") or [])[:4],
        pace=r.get("review", {}).get("evidence", {}).get("pace"),
        issues=[dict(code=x["code"], at_s=x.get("at_s")) for x in r["issues"]],
        closer_voice=r["closer_voice"],
        coverage=coverage,
        missing=list(r["missing"]),
    )


def stream(workflow, bid, n, chapter, project, *, actions=None, changed_only=False):
    """One JSON record per line. A truncated response never means success."""

    def encode(message):
        return json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"

    bank = workflow.engine.bank
    try:
        yield encode(dict(state="start", total=len(chapter)))
        before = snapshot(workflow.engine, chapter)
        scan = actions.scan(chapter, project, changed_only) if actions and project else None
        for event in inspect_chapter(workflow.plans, workflow.engine, chapter, project, scan=scan):
            if bank is not workflow.engine.bank or event["state"] == "changed":
                yield encode(dict(state="changed"))
                return
            row = line_event(event)
            if scan:
                row.update(scan.observe(event))
            yield encode(row)
        current, _ = workflow.shelf.view(bid, n)
        state = "complete" if bank is workflow.engine.bank and before == snapshot(workflow.engine, current) else "changed"
        if state == "complete" and scan and not scan.publish(bid, n):
            state = "changed"
        yield encode(dict(state=state))
    except protocol.Cancelled:
        yield encode(dict(state="stopped"))
    except (OSError, ValueError, KeyError, RuntimeError):
        yield encode(dict(state="unavailable"))
