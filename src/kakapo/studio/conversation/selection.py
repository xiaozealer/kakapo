"""Resolve typed names against saved items: voices, tracks and other labels. Never the request's words."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable

from kakapo.studio.language_request import QUOTES

from .feedback import Issue, Preflight, TargetBatch

LABEL = re.compile(QUOTES + r"|《[^》]+》|«[^»]+»")


def _name_key(value):
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def _name_spans(part, labels):
    """Find complete, unquoted name spans in canonicalized text."""
    def token(ch):
        # Chinese names often touch verbs and particles. Latin words and
        # model numbers must not match inside a longer identifier.
        return ch.isascii() and (ch.isalnum() or ch == "_")

    spans = []
    for label in labels:
        at = part.find(label)
        while at != -1:
            end = at + len(label)
            if not ((at and token(label[0]) and token(part[at - 1])) or
                    (end < len(part) and token(label[-1]) and token(part[end]))):
                spans.append((at, -end, label))
            at = part.find(label, at + 1)
    # Longest first at a shared start. Keep crossing matches ambiguous.
    farthest = 0
    for at, negative_end, label in sorted(spans):
        if -negative_end > farthest:
            yield at, -negative_end, label
            farthest = -negative_end


def _name_parts(text, labels):
    """Resolve quotes on the original text before normalizing individual spans.

    A combining mark beside an apostrophe can change the quote boundary
    after normalization. Retain leading and trailing spaces between parts.
    """
    def plain(part):
        part = re.sub(r"[^\S\n]+", " ", unicodedata.normalize("NFC", part).casefold())
        return part, _name_spans(part, labels)

    start = 0
    for match in LABEL.finditer(text):
        yield plain(text[start:match.start()])
        label = _name_key(match[0][1:-1])
        yield match[0], [(0, len(match[0]), label)] if label in labels else []
        start = match.end()
    yield plain(text[start:])


def _labels(choices):
    labels: dict[str, set[str]] = {}
    for name in choices:
        if name and (label := _name_key(name)):
            labels.setdefault(label, set()).add(name)
    return labels


def unique_label(value: str, choices: Iterable[str]) -> str | None:
    """Resolve a whole label with the same normalization and ties as names_in."""
    matches = _labels(choices).get(_name_key(value), ())
    return next(iter(matches)) if len(matches) == 1 else None


def names_in(text: str, choices: Iterable[str]) -> set[str]:
    """The known names a typed value spells out, for example a voice argument.

    Quoted labels must match in full. Outside quotes a longer known label owns
    its span, so a shorter prefix cannot stand for a different item. Return
    original spellings, including ties. The caller checks cardinality.
    """
    labels = _labels(choices)
    return {name for _, spans in _name_parts(text, labels) for _, _, label in spans for name in labels[label]}


def _track_key(label):
    return unicodedata.normalize("NFKC", label).strip().casefold()


def unique_track(tracks, name):
    """Resolve a public name only among the tracks eligible for this operation."""
    if name.isprintable() and _track_key(name):
        matches = [track for track in tracks if _track_key(track.name) == _track_key(name)]
        if len(matches) == 1:
            return matches[0]
    return None


def track_choices(tracks):
    """Use only unambiguous names from the original lookup and the public summary."""
    labels = [t.name for t in tracks]
    counts = Counter(_track_key(label) for label in labels)
    return {label for label in labels if label.isprintable() and counts[_track_key(label)] == 1}


def bind_tracks(steps, resolve, *, renames=()):
    """Resolve all typed names against saved tracks, before the first draft edit.

    One unresolved member is reported with its position in the batch. A reference
    to a draft rename or two failed lookups end the binding.
    """
    bound = {}
    missing = None
    for index, step in enumerate(steps):
        try:
            bound[index] = resolve(step)
        except Preflight as error:
            name = step.get(error.field)
            if (len(steps) < 2 or missing is not None or error.issue is not Issue.TARGET
                    or any(_track_key(name) == _track_key(new) for new in renames)):
                raise
            missing, position = error, index
    if missing is not None:
        fixed = {track.id for track in bound.values()}
        if len(fixed) == len(bound):
            missing.batch = TargetBatch(position, len(steps))
        raise missing
    return list(bound.values())
