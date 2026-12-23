"""Typed scope arguments for book and chapter tools. Studio binds them; the request's words never are."""
from __future__ import annotations

from pydantic import Field

from .planning import Args


class LineRange(Args):
    first_line: int = Field(default=None, ge=1, le=999999, description=(
        "First line of the passage, counting from 1 in the chapter. Omit to use the editor's selection."))
    last_line: int = Field(default=None, ge=1, le=999999, description="Last line of the passage, inclusive. Omit for one line.")
    line_ids: list[str] = Field(default=None, min_length=1, max_length=400, description=(
        "Lasting line_id values from the chapter excerpt for one contiguous passage, instead of line numbers."))


class BookScope(LineRange):
    chapter: int = Field(default=None, ge=1, le=99999, description=(
        "Chapter number from the reference. Omit for the open chapter."))
    whole_book: bool = Field(default=None, description=(
        "True to act on every included chapter of the book. Omit to act on one chapter."))


class Speakers(BookScope):
    speakers: list[str] = Field(default=None, min_length=1, max_length=24, description=(
        "Only these speakers: saved character names, narrator or dialogue. Omit for every speaker."))
    exclude_speakers: list[str] = Field(default=None, min_length=1, max_length=24, description=(
        "Speakers to leave unchanged: saved character names, narrator or dialogue."))
