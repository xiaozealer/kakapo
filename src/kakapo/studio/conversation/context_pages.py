"""Bound model context by the serialized evidence, independent of the editor's row count."""
from __future__ import annotations

import json
from typing import Annotated

from pydantic import Field

from . import memory

# Leave room for schemas, observations and the user's own conversation. A page is a share of the
# selected model's declared context window (memory.context_chars); these are the sizes for a model
# that declares none, and the schema bound of one record.
PAGE_CHARS = 18000
RECORD_CHARS = 3000
PAGE_SHARE = .15


def page_chars():
    """Characters of one page of evidence for the selected chat model."""
    return memory.context_chars(PAGE_SHARE, PAGE_CHARS)


def record_chars():
    """Characters of one record within a page: a sixth of it, never more than the schema bound."""
    return min(RECORD_CHARS, page_chars() // 6)


def size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c").replace(">", r"\u003e"))


def page(rows, budget=None):
    """Return a contiguous prefix and whether more input remains. Never split a record."""
    budget = page_chars() if budget is None else budget
    result = []
    for row in rows:
        budget -= size(row) + 1
        if budget < 0:
            return result, True
        result.append(row)
    return result, False


PageCount = Annotated[int, Field(ge=1, description=(
    "Requested number of entries. A large result may be paged. Continue with first=next_first."))]


def detail_page(numbered, count, *, prefix=()):
    """Page display rows and model evidence together, including sparse chapter numbers.

    next_first belongs to the read result only. It is not an editor ticket or ID.
    """
    details = list(prefix)
    budget = page_chars() - size(details)
    for index, (number, text) in enumerate(numbered):
        budget -= size(text) + 1
        if index == count or (budget < 0 and index > 0):
            return dict(details=details, next_first=number)
        details.append(text)
    return dict(details=details, next_first=None)


class Incomplete(ValueError):
    """The full set cannot be staged safely. No partial proposal may execute."""


# Leave output room for one structured proposal per input record. A page is
# a unit of inference only. Validation and user approval cover the entire plan.
RECORDS_PER_PAGE = 16
MAX_PAGES = 64


def windows(rows, budget=None, limit=MAX_PAGES):
    """Take consecutive, non-overlapping pages. Keep one overflow marker, not an unbounded manuscript."""
    budget = page_chars() if budget is None else budget
    pages = []
    used = 0
    for row in rows:
        length = size(row) + 1
        if not pages or len(pages[-1]) >= RECORDS_PER_PAGE or used + length > budget:
            if len(pages) == limit:
                return pages, True
            pages.append([])
            used = 0
        pages[-1].append(row)
        used += length
    return pages, False
