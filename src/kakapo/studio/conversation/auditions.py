"""Audition another part of an existing proposal without changing the approval."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Auditions:
    """Only labels and positions cross the wire. The host owns every audio source."""

    kind: Literal["line", "mix"]
    items: list[dict]
    selected: int
    load: Callable[[int], list[dict]]

    def menu(self):
        return dict(kind=self.kind, items=self.items, selected=self.selected)

    def listen(self, index):
        if type(index) is not int or not 0 <= index < len(self.items):
            raise ValueError("Choose a listed preview.")
        return [dict(label=take["label"], url=take["url"]) for take in self.load(index)]

    def index(self, zh):
        """The model can page through the same marks as the listener without fetching audio."""
        rows = []
        for item in self.items:
            n = item["chapter"]
            if self.kind == "line":
                line = item["line"]
                where = f"第 {n} 章第 {line} 行" if zh else f"Chapter {n} · line {line}"
                rows.append((n, f"{where} · {item['label']}"))
            else:
                where = f"第 {n} 章" if zh else f"Chapter {n}"
                rows.extend((n, f"{where} · {cue['at']:.2f} s · {cue['label']}") for cue in item["cues"])
        return rows


def preview_index(card, choices, zh):
    """Keep the full list private. Only its counts and requested pages enter a model call."""
    if isinstance(choices, Auditions):
        rows = choices.index(zh)
        summary = dict(kind=choices.kind, chapters=len({n for n, _ in rows}), entries=len(rows))
        if choices.kind == "mix":
            summary["changes"] = sum(item["changes"] for item in choices.items)
    else:
        rows = [(None, row) for row in card.get("details") or () if isinstance(row, str)]
        summary = dict(kind="details", entries=len(rows))
    return summary, rows
