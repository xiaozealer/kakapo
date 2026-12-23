"""Book-local performance notes and the small excerpt relevant to a Director call.

Keep notes in the book and separate from cached summaries, generated audio and
preference records. Chapter numbers are stable identifiers. Only the table of contents gives
their order. A saved voice identifies the cast at edit time and never recasts a line.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import zip_longest

KINDS = ("performance", "pronunciation", "relationship", "arc", "transition", "character")
MAX_NOTES = 8
MAX_CHARS = 800


def cast(lines):
    """Show actual assignments, including two different voices for the same role."""
    roles = {}
    for line in lines:
        speaker = line.get("label") or line.get("voice")
        if not isinstance(speaker, str) or not speaker.strip() or speaker == "OTHER":
            continue
        voices = roles.setdefault(speaker, [])
        voice = line.get("voice")
        if isinstance(voice, str) and voice and voice not in voices:
            voices.append(voice)
    return roles


def _slot(row):
    # Older entries have no subject. They remain the actor's general instruction.
    return row["speaker"], row["kind"], row.get("subject", "").casefold()


@dataclass(frozen=True)
class Edit:
    """One changed slot. The editor binds it to the exact revision before undo."""
    at: int
    previous: list
    written: int

    def undo(self, book):
        book["direction_notes"][self.at:self.at + self.written] = self.previous


def remember(book, chapter, speaker, kind, note, *, subject="", voice="", stop=False):
    """An empty note removes this chapter's correction. A stop ends an inherited note here."""
    if kind not in KINDS or not any(c["n"] == chapter for c in book["chapters"]):
        raise ValueError("Unknown chapter or note category.")
    if not isinstance(speaker, str) or not speaker.strip() or speaker == "OTHER":
        raise ValueError("Choose a named character or the narrator.")
    subject = " ".join(subject.split())
    if len(subject) > 64 or (subject and kind not in ("pronunciation", "relationship")):
        raise ValueError("Use a short term or character name.")
    note = " ".join(note.split())
    if len(note) > 160 or (stop and note):
        raise ValueError("Keep each direction note within 160 characters.")
    entry = dict(chapter=chapter, speaker=speaker, kind=kind, note=note)
    if subject:
        entry["subject"] = subject
    if voice:
        entry["voice"] = voice
    rows = list(book.get("direction_notes", ()))
    at = next((i for i, row in enumerate(rows) if row["chapter"] == chapter and not row.get("after") and _slot(row) == _slot(entry)), len(rows))
    previous = rows[at:at + 1]
    revised = [entry] if note or stop else []
    if revised == previous:
        return None
    rows[at:at + 1] = revised
    book["direction_notes"] = rows
    return Edit(at, previous, len(revised))


def joined(book, chapter, removed):
    """Carry a joined chapter's ending into subsequent chapters, never back into its opening."""
    rows = book.get("direction_notes", [])
    moved = [r for r in rows if r["chapter"] == removed]
    if moved:
        kept = [r for r in rows if r["chapter"] != removed]
        book["direction_notes"] = kept + [dict(r, chapter=chapter, after=r.get("after", removed)) for r in sorted(moved, key=lambda r: bool(r.get("after")))]


def history(book, chapter, speakers):
    """Return visible revisions in reverse story order, including explicit stops."""
    order = {row["n"]: i for i, row in enumerate(book["chapters"])}
    if chapter not in order:
        return []
    rows = [
        row for row in reversed(book.get("direction_notes", []))
        if row["speaker"] in speakers and row["chapter"] in order
        and order[row["chapter"]] + bool(row.get("after")) <= order[chapter]
    ]
    return sorted(rows, key=lambda row: (order[row["chapter"]], bool(row.get("after"))), reverse=True)


def recall(book, chapter, lines):
    """The most recent active correction for each character, category and optional term."""
    chosen = {}
    for row in history(book, chapter, cast(lines)):
        chosen.setdefault(_slot(row), row)
    return [r for r in chosen.values() if r["note"]]


def _mentioned(term, text):
    # Respect Western word boundaries without requiring spaces in Chinese prose.
    plain = r"[a-zA-Z0-9]"
    left = rf"(?<!{plain})" if re.match(plain, term) else ""
    right = rf"(?!{plain})" if re.match(plain, term[-1]) else ""
    return re.search(left + re.escape(term) + right, text, re.I) is not None


def context(story, book, chapter, lines):
    """Give each speaking role a turn. Include complete instructions or leave them out."""
    # A reused summary must never carry the previous passage's instructions.
    if isinstance(story, dict) and "direction_notes" in story:
        story = {k: v for k, v in story.items() if k != "direction_notes"}
    roles = cast(lines)
    labels_only = set(roles)
    spoken = defaultdict(list)
    for line in lines:
        speaker = line.get("label") or line.get("voice")
        if isinstance(speaker, str):
            spoken[speaker].append(line.get("text") or "")
            if "voice" in line or "req" in line:
                labels_only.discard(speaker)
    groups = defaultdict(list)
    for row in recall(book, chapter, lines):
        speaker, kind, subject = row["speaker"], row["kind"], row.get("subject")
        term = kind == "pronunciation" and subject
        if term and not any(_mentioned(subject, text) for text in spoken[speaker]):
            continue
        # A label-only preview can request book casting hints. An explicitly
        # unassigned line must not inherit an actor from a later chapter.
        voice = book.get("characters", {}).get(speaker, "") if speaker in labels_only else " / ".join(roles[speaker])
        actor = f"{speaker} ({voice})" if voice else speaker
        topic = f"{kind} [{subject}]" if subject else kind
        groups[speaker].append((not term, f"{actor} · {topic} · {row['note']}"))
    if not groups:
        return story
    # Exact pronunciation matches first, then recent direction in chapter order.
    queues = (sorted(groups[s], key=lambda item: item[0]) for s in roles if s in groups)
    text = []
    for batch in zip_longest(*queues):
        for item in batch:
            if item and len(text) < MAX_NOTES and len("\n".join([*text, item[1]])) <= MAX_CHARS:
                text.append(item[1])
    if not text:
        return story
    return {**(story or {"summary": ""}), "direction_notes": "\n".join(text)}
