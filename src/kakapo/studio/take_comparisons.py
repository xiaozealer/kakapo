"""Optional, revocable preferences between saved takes of the same line.

A comparison is separate from the chapter and the generation log. Auditioning
never writes a decision or selects a take. Keep one record per unordered pair
in the local book directory, outside project exports. Call under the shelf lock.
"""

import hashlib
import json
import uuid
from collections import Counter
from pathlib import Path

from kakapo import book_project, books
from kakapo.project.artifacts import sha256_file
from kakapo.storage import locked_update, read_json, write_json

REASONS = {"", "delivery", "clarity", "identity", "pacing", "words", "naturalness"}


class Changed(ValueError):
    """The chapter, a recording or a prior choice changed while the panel was open."""


def _fingerprint(*values):
    return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _history_path(shelf, bid, n):
    # Keep ordinary book history accessible after chapters merge. Standalone
    # scripts share a shelf entry but must never share their feedback.
    if bid == books.OWN:
        return Path(shelf.path(bid, "comparisons", f"{n}.json"))
    return Path(shelf.path(bid, "comparisons.json"))


def _auditions(shelf, bid, n, line, url_of):
    """Use only artifacts associated with this persistent line and its exact wording and voice."""
    project = shelf.chapters.find(bid, n)
    if not project:
        return []
    clip = next((c for c in book_project.narration_clips(project) if c.payload.get("line", {}).get("id") == line.get("id")), None)
    if not clip or not clip.take:
        return []
    made = clip.extra.get(book_project.MADE, {})
    if not isinstance(made, dict) or not isinstance(made.get(clip.take), dict) or made[clip.take].get("key") != line["key"]:
        raise Changed
    req = line.get("req") or line
    arts = shelf.chapters.arts
    available = []
    for key in dict.fromkeys([clip.take, *reversed(clip.takes)]):
        try:
            record = arts.record(key)
            path = arts.path(key)
        except KeyError:
            continue
        args = record.get("args")
        if not isinstance(args, dict) or not isinstance(made.get(key), dict):
            continue
        old = args.get("request")
        expected = made[key].get("key")
        # A cache hit may predate the request metadata. Do not guess which script it represents.
        if not isinstance(old, dict) or not expected or expected != books.line_key(old):
            continue
        if not old.get("text") or not old.get("voice") or any(old.get(k) != req.get(k) for k in ("text", "voice")):
            continue
        settings = dict(take=key, request=expected, model=record.get("plugin"), seed=args.get("seed"), variation=old.get("take"), reference=args.get("ref_id"))
        if old.get("support_ref_id"):
            settings["support_reference"] = old["support_ref_id"]
        available.append(dict(key=key, project=project.id, path=path, url=url_of(str(path)), seconds=record.get("dur"), settings=settings))
    return available if available and available[0]["key"] == clip.take else []


def _read(path):
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(
        isinstance(v, dict) and isinstance(v.get("version"), str) and v["version"] and isinstance(v.get("chapter"), int) and isinstance(v.get("position"), int) and v.get("training_allowed") is False
        for v in data.values()
    ):
        raise ValueError("Invalid comparison history")
    return data


def _pairs(path, n, line, takes, saved):
    # Keep existing stored keys stable. Only the permission to save a new vote
    # depends on this particular book, project, speaker and withdrawal history.
    revision = read_json(path.with_suffix(".revision"), None)
    for other in takes[1:]:
        current = takes[0]
        sides = sorted([current["settings"], other["settings"]], key=lambda x: x["take"])
        key = _fingerprint(n, line["id"], sides)
        version = saved.get(key, {}).get("version")
        token = _fingerprint(str(path), current["project"], line.get("label"), revision, key, current["key"], version)
        yield other, key, token, sides


def _public(take):
    return {k: take[k] for k in ("key", "url", "seconds")}


def _entries(saved):
    return [dict(chapter=r["chapter"], position=r["position"], version=r["version"]) for r in saved.values()]


def history(shelf, bid):
    """Minimal withdrawal handles for a whole book, independent of surviving takes."""
    return _entries(_read(_history_path(shelf, bid, None)))


def evidence(shelf, bid, chapters):
    """Count retained editorial decisions, never plays, generations or withdrawn votes.

    A reason describes what the listener compared. It cannot by itself tell us
    which direction to give the next actor. No comparison is cleared for training.
    """
    decisions, reasons = Counter(), Counter()
    lines = set()
    for key, row in _read(_history_path(shelf, bid, None)).items():
        if row["chapter"] not in chapters:
            continue
        choice, reason, pair = row.get("choice"), row.get("reason", ""), row.get("takes")
        if not isinstance(pair, list) or len(pair) != 2 or not isinstance(row.get("line"), str):
            raise ValueError("Invalid comparison history")
        takes = {t["take"] for t in pair if isinstance(t, dict) and isinstance(t.get("take"), str) and t["take"]}
        if (len(takes) != 2 or key != _fingerprint(row["chapter"], row["line"], pair)
                or not isinstance(choice, str) or choice not in takes | {"tie", "neither"}
                or not isinstance(reason, str) or reason not in REASONS):
            raise ValueError("Invalid comparison history")
        decisions[choice if choice in ("tie", "neither") else "decisive"] += 1
        lines.add((row["chapter"], row["line"]))
        if reason:
            reasons[reason] += 1
    return dict(lines=len(lines), decisive=decisions["decisive"], ties=decisions["tie"], neither=decisions["neither"], reasons=dict(reasons), training_allowed=False)


def compare(shelf, bid, n, line, url_of, enabled, *, vote=None):
    """A vote is bound to the rendered pair, its order and the previous decision."""
    path = _history_path(shelf, bid, n)
    takes = _auditions(shelf, bid, n, line, url_of)
    if vote is not None:
        if not enabled:
            raise ValueError("Feedback recording is off")
        with locked_update(path):
            saved = _read(path)
            for other, key, ticket, sides in _pairs(path, n, line, takes, saved):
                if ticket != vote.ticket:
                    continue
                if vote.rating not in ("tie", "neither", takes[0]["key"], other["key"]) or vote.note not in REASONS:
                    raise ValueError("Invalid comparison")
                for item in (takes[0], other):
                    if sha256_file(item["path"]) != item["key"]:
                        raise Changed
                saved[key] = dict(version=uuid.uuid4().hex, chapter=n, line=line["id"], position=vote.index + 1, takes=sides, choice=vote.rating, reason=vote.note, training_allowed=False)
                write_json(path, saved)
                break
            else:
                raise Changed
    saved = _read(path)
    alternatives = []
    for other, key, ticket, _ in _pairs(path, n, line, takes, saved):
        last = saved.get(key, {})
        alternatives.append(dict(**_public(other), ticket=ticket, choice=last.get("choice"), reason=last.get("reason"), version=last.get("version")))
    return dict(enabled=enabled, current=_public(takes[0]) if alternatives else None, alternatives=alternatives, history=_entries(saved))


def withdraw(shelf, bid, n, version):
    """Deleting a choice remains possible with feedback disabled or either recording gone."""
    path = _history_path(shelf, bid, n)
    with locked_update(path):
        saved = _read(path)
        kept = {k: v for k, v in saved.items() if v["version"] != version}
        if len(kept) == len(saved):
            raise Changed
        # A delayed retry of the very first save must not recreate a withdrawn
        # vote. Rotate before removing it, keeping only a random value per book.
        write_json(path.with_suffix(".revision"), uuid.uuid4().hex)
        if kept:
            write_json(path, kept)
        else:
            path.unlink()
