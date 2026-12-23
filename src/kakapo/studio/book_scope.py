"""The scope of a book or chapter edit: the editor's selection and the tool's typed arguments.

The user's words are never read here. The model reads the request and fills in typed scope
fields (chapter, whole_book, first_line, last_line, line_ids, speakers, exclude_speakers);
the editor supplies the open book, chapter, selection and playhead. Studio binds those to
the saved chapters and refuses, with a reason, anything it cannot bind exactly.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from kakapo.action_schema import ToolError

# Typed scope arguments, as the tools declare them (see conversation/book_args.py).
FIELDS = ("chapter", "whole_book", "first_line", "last_line", "line_ids", "speakers", "exclude_speakers")
# Speaker groups a scope may name besides a saved character.
GROUPS = ("narrator", "dialogue")
# One chapter only: these change or audition a single passage.
_ONE_CHAPTER = {"ambience", "crowd-edit", "sound", "sound-edit", "audition", "repair", "performance", "quieter"}
# Follow-ups that stay on the chapter of the draft they revise.
_FOLLOW = {"sound-edit", "crowd-edit", "quieter"}


class Clarify(ValueError):
    """The scope cannot be bound without guessing. The message is host text, never worker output."""

    def __init__(self, message, *, setup=False, tool_error=None):
        super().__init__(message)
        self.setup = setup
        self.tool_error = tool_error


def role(line):
    speaker = (line.get("label") or line.get("voice") or "").strip().casefold()
    if speaker in {"narrator", "旁白", "叙述者", "解说"}:
        return "narrator"
    return speaker if speaker not in {"other", "unknown", "其他", "未知"} else ""


def _names(values):
    return {role({"label": str(value)}) or str(value).strip().casefold() for value in values or ()}


@dataclass
class Scope:
    context: dict
    kind: str
    prior: dict = field(default_factory=dict)
    # Typed scope from the tool's arguments.
    chapter: int | None = None
    whole_book: bool = False
    first_line: int | None = None
    last_line: int | None = None
    line_ids: tuple = ()
    speakers: tuple = ()
    exclude_speakers: tuple = ()
    # Typed proposal values for the book sound and pace tools.
    sound: str = ""
    layer: str = "ambience"
    bed: str = ""
    delta_db: float | None = None
    inferred: tuple = ()
    place_cues: bool = False
    pace_direction: str | None = None
    pace_percent: float | None = None
    styles: tuple = ()
    flagged: bool = False
    sound_model: str | None = None
    sound_options: dict | None = None
    resolve_targets: bool = False  # Supplied by the editor, never a tool argument.

    @classmethod
    def of(cls, context, kind, prior=None, args=None, **typed):
        """Bind the typed scope fields of one tool call. Unknown keys stay with the tool."""
        args = args or {}
        scope = {k: args[k] for k in FIELDS if args.get(k) is not None}
        for key in ("line_ids", "speakers", "exclude_speakers"):
            if key in scope:
                scope[key] = tuple(scope[key])
        return cls(context, kind, prior or {}, **scope, **typed)

    def say(self, en, zh):
        return zh if self.context.get("lang") == "zh" else en

    def ask(self, en, zh, *, setup=False, tool_error=None):
        raise Clarify(self.say(en, zh), setup=setup, tool_error=tool_error)

    @property
    def auto(self):
        return self.context.get("enhance") == "auto" or (
            self.context.get("playheadLine") is not None and not self.context.get("enhance"))

    @property
    def typed_lines(self):
        return self.first_line is not None or self.last_line is not None or bool(self.line_ids)

    @property
    def has_lines(self):
        return bool(self.context.get("direct") or self.typed_lines)

    @property
    def addresses_chapter(self):
        return self.chapter is not None or self.whole_book

    def chapters(self, book):
        ctx = self.context
        named = self.chapter
        whole = self.whole_book or (ctx.get("enhance") == "book" and named is None and not self.typed_lines)
        if ctx.get("direct") and (whole or (named is not None and named != ctx.get("chapter"))):
            self.ask("This action is limited to the selected line.", "此操作仅限点选的台词。")
        if whole and named is not None:
            self.ask("Choose one chapter or the whole book.", "请选择一章或整本书。")
        if whole:
            if self.typed_lines:
                self.ask("Give line numbers with one chapter, not the whole book.", "行号只能对应一章，不能用于整本书。")
            if ctx.get("_fixed_selection") in {"passage", "chapter"}:
                self.ask("This proposal is limited to the original chapter.", "此提议仅限原先选择的章节。")
            if self.kind in _ONE_CHAPTER:
                self.ask("Choose one chapter for this action.", "此操作请指定一章。")
            return [c["n"] for c in book["chapters"] if c["include"]]
        current = named if named is not None else ctx.get("chapter")
        if self.kind in _FOLLOW and named is None and not self.typed_lines:
            current = self.prior.get("chapter", current)
        if type(current) is not int or not any(c["n"] == current for c in book["chapters"]):
            self.ask("Open a saved chapter or give its number.", "请打开已保存的章节或指定章号。")
        fixed = ctx.get("_fixed_selection")
        if fixed == "book":
            if not any(c["n"] == current and c["include"] for c in book["chapters"]):
                self.ask("Choose an included chapter.", "请选择本书已包含的章节。")
        elif fixed and current != ctx.get("chapter"):
            self.ask("This proposal is limited to the original chapter.", "此提议仅限原先选择的章节。")
        return [current]

    def _typed(self, lines):
        """The typed line range, by lasting line id or by one-based number. None when not given."""
        if self.line_ids:
            where = {line.get("id"): i for i, line in enumerate(lines) if line.get("id")}
            if any(value not in where for value in self.line_ids):
                self.ask("Use line ids from the chapter excerpt.", "请使用章节摘录中的行 ID。")
            found = sorted(where[value] for value in self.line_ids)
            if found != list(range(found[0], found[-1] + 1)):
                self.ask("Choose one contiguous run of lines.", "请选择连续的多行。")
            first, last = found[0] + 1, found[-1] + 1
            if self.first_line is not None and (self.first_line, self.last_line or self.first_line) != (first, last):
                self.ask("The line ids and numbers name different lines.", "行 ID 与行号不一致。")
            return first, last
        if self.first_line is None:
            if self.last_line is not None:
                self.ask("Give the first line of the range.", "请指定范围的起始行。")
            return None
        return self.first_line, self.last_line if self.last_line is not None else self.first_line

    def _focus(self, lines, *, single=False):
        """Prefer an intentional selection. Playback points at a passage, not a selection."""
        ctx = self.context
        if ctx.get("startLine") is not None or ctx.get("endLine") is not None:
            return ctx.get("startLine"), ctx.get("endLine")
        anchor = ctx.get("line") or ctx.get("playheadLine")
        if anchor is None:
            if single or not lines:
                return None, None
            anchor = 1
        if single or not 1 <= anchor <= len(lines) or ctx.get("line"):
            return anchor, anchor
        # A run of saved scene labels, or a heading and its following
        # dialogue. Don't join two non-contiguous visits to the same place.
        i = anchor - 1
        while i > 0 and not lines[i].get("scene") and role(lines[i]) not in {"narrator", ""}:
            i -= 1
        scene = lines[i].get("scene")
        j = anchor
        if scene:
            while i and lines[i-1].get("scene") == scene:
                i -= 1
        while j < len(lines):
            label = lines[j].get("scene")
            if label:
                if label != scene:
                    break
            elif role(lines[j]) in {"narrator", ""}:
                break
            j += 1
        return i + 1, j

    def check_selection(self, indices):
        """Constrain the resolved zero-based lines to the launcher's fixed scope."""
        if self.context.get("_fixed_selection") == "passage":
            first = self.context.get("line") or self.context.get("startLine")
            last = self.context.get("line") or self.context.get("endLine")
            if first and any(not first <= i + 1 <= last for i in indices):
                self.ask("This proposal is limited to the selected lines.", "此提议仅限原先选择的台词。")
        return indices

    def _uses_scene(self):
        return self.context.get("enhance") == "scene" and not self.addresses_chapter

    def span(self, n, lines, *, default_selected=False):
        """Zero-based indices of chapter n: typed lines, then the editor's selection, then the whole chapter."""
        ctx = self.context
        typed = self._typed(lines)
        if typed:
            first, last = typed
        elif ctx.get("direct"):
            first = last = ctx.get("line") if n == ctx.get("chapter") else None
        elif default_selected:
            first = last = None
            if n == ctx.get("chapter"):
                if ctx.get("startLine") == ctx.get("endLine") and ctx.get("startLine"):
                    first = last = ctx["startLine"]
                else:
                    first = last = ctx.get("line") or ctx.get("playheadLine")
        elif self.auto and not self.addresses_chapter and n == ctx.get("chapter") and (ctx.get("line") or ctx.get("startLine")):
            first, last = self._focus(lines, single=self.layer == "effects")
        elif self._uses_scene():
            first, last = ctx.get("startLine"), ctx.get("endLine")
            if first is None and last is None:
                first = last = ctx.get("line")
            if n != ctx.get("chapter") or type(last) is not int:
                self.ask("Select a scene in the current chapter.", "请在本章中选择场景。")
        else:
            return self.check_selection(list(range(len(lines))))
        if ctx.get("direct") and not (first == last == ctx.get("line")):
            self.ask("This action is limited to the selected line.", "此操作仅限点选的台词。")
        if type(first) is not int or type(last) is not int or not 1 <= first <= last <= len(lines):
            self.ask("Select a saved line or give a valid line range in one chapter.",
                     "请选择已保存的行，或指定同一章内有效的行号范围。")
        return self.check_selection(list(range(first - 1, last)))

    def reference(self, n, lines):
        """Read-only focus: typed lines, otherwise the current editor position."""
        ctx = self.context
        if not self.typed_lines and not self.addresses_chapter and ctx.get("startLine") and ctx.get("endLine"):
            return ctx["startLine"], ctx["endLine"]
        if self.has_lines or self._uses_scene():
            indices = self.span(n, lines)
            if indices:
                return indices[0] + 1, indices[-1] + 1
        if self.addresses_chapter or n != ctx.get("chapter"):
            return 1, len(lines)
        first = ctx.get("startLine") or ctx.get("line") or ctx.get("playheadLine") or 1
        return first, ctx.get("endLine") or first

    def bind_passage(self, first, last, rows):
        """Only called after matching each proposed line against the supplied chapter excerpt."""
        self.check_selection(range(first - 1, last))
        self.inferred = tuple(rows)
        self.context = dict(self.context, startLine=first, endLine=last)

    def speaker_filter(self, lines):
        """A filter from the typed speakers and exclude_speakers fields, checked against the saved cast.

        Returns the line filter and the set of included speakers. No field means every speaker.
        """
        cast = {role(line) for line in lines}
        known = (cast - {""}) | set(GROUPS)
        allow, avoid = _names(self.speakers), _names(self.exclude_speakers)
        if (allow | avoid) - known:
            self.ask("Use narrator, dialogue or a character name from the chapter.",
                     "请使用旁白、对白或章节中的角色名。", tool_error=ToolError.SPEAKER)
        if allow & avoid:
            self.ask("A speaker cannot be both included and excluded.", "同一说话人不能既包含又排除。")
        if self.kind == "repair" and len(allow) > 1:
            self.ask("Choose one speaker for this repair.", "请指定一个要修复的说话人。")

        def matches(line):
            speaker = role(line)
            keys = {speaker} | ({"dialogue"} if speaker and speaker != "narrator" else set())
            return ((not allow or bool(keys & allow)) and not keys & avoid
                    and (bool(speaker) or not (allow or avoid)))

        return matches, allow

    def factor(self):
        """The typed relative pace change as a speed factor. Each speech model's own speed range is checked per line."""
        percent = self.pace_percent
        if self.pace_direction not in ("faster", "slower") or percent is None:
            self.ask("Give the direction (faster or slower) and the size of the change in percent.",
                     "请指定加快或放慢，以及变化的百分比。")
        if not 1 <= percent < 100:
            self.ask("Choose a change from 1% to below 100%.", "请选择 1% 至 100% 以下的变化。")
        return round(1 + (1 if self.pace_direction == "faster" else -1) * percent / 100, 5)
