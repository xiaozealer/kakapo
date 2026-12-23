"""The typed intent of a score request: its layers, change and levels, from the tool's arguments only."""
from __future__ import annotations

from dataclasses import dataclass, field

from kakapo.studio.book_scope import Scope

_ALL = ("ambience", "effects", "music")


@dataclass(frozen=True)
class Intent:
    verb: str
    layers: tuple[str, ...]
    spatial: bool = False
    sparse: bool = False
    level: float = 0.
    explicit_music: bool = False
    # Distance below the measured narration chosen for a layer. Unnamed layers use the shared default.
    under: dict = field(default_factory=dict)

    @property
    def force_music(self):
        return self.explicit_music and not self.sparse

    @classmethod
    def typed(cls, request: Scope, choice):
        """The tool's typed arguments are the whole intent. The request's words are not parsed."""
        selected = tuple(k for k in _ALL if k in (choice.get("layers") or ()))
        if change := choice.get("change"):
            if not selected:
                request.ask("Name the backing layers to change.", "请指明要更改的背景音层。")
            if (change == "lower") != ("change_db" in choice):
                request.ask("Give a level change only to lower a layer.", "仅在调低音层时提供音量变化。")
            return cls(change, selected, level=float(choice.get("change_db", 0.)))
        if choice.get("change_db") is not None:
            request.ask("Choose lower for a level change.", "调整音量时请选择调低。")
        if not selected and not choice.get("place_voices"):
            request.ask("Choose the layers to add, or a change to existing layers.", "请选择要添加的音层，或对现有音层的更改。")
        under = {key: float(choice[f"{key}_under_db"]) for key in selected if choice.get(f"{key}_under_db") is not None}
        return cls("create", selected, spatial=bool(choice.get("place_voices")), sparse=bool(choice.get("sparse_music")),
                   level=-4. if choice.get("soft_backing") else 0., explicit_music="music" in selected, under=under)
