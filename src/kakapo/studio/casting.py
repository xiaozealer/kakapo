"""Shared character casting for the Speakers sheet and read-only audition plans."""
import collections

from fastapi import HTTPException
from pydantic import BaseModel

from kakapo import books, llm, script
from kakapo.casting import cast as cast_profile
from kakapo.studio import books_api


class CastReq(BaseModel):
    lines: list[dict]  # [{label, voice, text}] of the chapter
    voices: list[str] | None = None  # the voices casting may choose from (None: the whole bank)
    book: str | None = None  # the book the chapter is of: a character who has a voice in the book gets that voice
    everyone: bool = False  # cast every character again, also those who have a voice (Cast Everyone Again)
    profiles: dict[str, dict] | None = None  # {character: {gender, age}} already known (a template's speakers): cast with no LLM
    only: list[str] | None = None  # the characters to cast (None: every one without a voice)


def cast_chapter(r, engine, shelf, ensure_llm, *, save=False):
    lines = [{"label": str(x.get("label") or x.get("voice") or ""), "voice": str(x.get("voice") or ""), "text": str(x.get("text") or "")} for x in r.lines]
    say, narr = lambda m: print(m, flush=True), engine.narrator()
    if r.book is not None:
        books_api.require_book(shelf, r.book)
    map_path = None if r.book or not save else engine.cast_map  # a book keeps its own characters; the bank's file is for texts outside books
    if r.everyone:
        if not ensure_llm():
            raise HTTPException(503, llm.why_not())
        cast_info, unknown = script.cast_unknown(lines, engine.bank, engine.card_files(), map_path, log=say, narrator=narr, pool=r.voices, recast=True, book=r.book)
        if save and r.book and cast_info:  # asked for in so many words: what casting chose now is the book's, also where the chapter's voice did not change
            shelf.update(r.book, characters={c: m["voice"] for c, m in cast_info.items()})
        return {"voices": [x["voice"] for x in lines], "unknown": unknown, "cast": cast_info, "kept": {},
                "characters": shelf.get(r.book).get("characters", {}) if r.book else None}
    voices = set(engine.bank)
    mine = books.chapter_voices(lines, voices, narr)
    known = shelf.get(r.book).get("characters", {}) if r.book else {}
    kept = {c: known[c] for c, v in mine.items() if v is None and known.get(c) in voices and known[c] != narr}
    for x in lines:
        if x["label"] in kept and books.unvoiced(x["voice"], voices, narr):
            x["voice"] = kept[x["label"]]
    todo = sorted(c for c, v in mine.items() if v is None and c not in kept and (r.only is None or c in r.only))
    cast_info, left = {}, []
    described = {c: p for c, p in (r.profiles or {}).items() if c in todo and isinstance(p, dict)}
    if described:  # who they are is known (a template's speakers): voices that fit them, from the voice cards, with no LLM
        cards = {v: c for v, c in script.read_cards(engine.card_files()).items() if v in voices and v != narr and (r.voices is None or v in r.voices)}
        speaking = {x["voice"] for x in lines if x["voice"] in voices and x["voice"] != narr and x["label"] not in described}
        cast_info, left = cast_profile.by_profile(described, cards, speaking, collections.Counter(x["label"] for x in lines))
        for x in lines:
            if x["label"] in cast_info:
                x["voice"] = cast_info[x["label"]]["voice"]
        todo = [c for c in todo if c not in described]  # the LLM is not asked about someone the template described
    unknown = todo
    if todo and ensure_llm():
        have = {**{c: v for c, v in known.items() if v in voices}, **{c: v for c, v in mine.items() if v}, **kept,
                **{c: m["voice"] for c, m in cast_info.items()}}
        got, unknown = script.cast_unknown(lines, engine.bank, engine.card_files(), map_path, log=say, narrator=narr, pool=r.voices, only=todo, have=have, book=r.book)
        cast_info = {**cast_info, **got}
    elif todo and not kept and not described:
        raise HTTPException(503, llm.why_not())
    unknown = sorted(set(unknown) | set(left))
    return {"voices": [x["voice"] for x in lines], "unknown": unknown, "cast": cast_info, "kept": kept}
