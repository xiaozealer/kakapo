"""A score must keep its audition clock even before the first timeline refresh."""

import pytest

from kakapo import books
from kakapo.studio import chapter_strip
from kakapo.studio.conversation.preview import fingerprint
from tests.chapter_fixture import rows
from tests.test_assistant_books import studio as studio
from tests.test_conversation_score import book as book
from tests.test_conversation_score import preview, project, speech


@pytest.mark.parametrize("unfinished", [False, True])
def test_unopened_chapter_keeps_audition_clock_through_apply_followup_and_undo(book, unfinished):
    engine = book.workflow.engine
    if unfinished:
        lines = rows(book)
        line = lines[0]
        line.update(text="Awaiting narration.", speed=1.25, res=None)
        line["req"] = dict(line["req"], text=line["text"], speed=line["speed"])
        line["key"] = books.line_key(line["req"])
        book.workflow.shelf.save_lines(book.bid, 1, lines)
    original, other = fingerprint(project(book)), fingerprint(project(book, 2))
    narration = chapter_strip.narration_track(project(book))
    voices = speech(book)
    layout = chapter_strip.layout(engine.root, rows(book), engine.pace)
    onset = layout["lines"][2]["start_s"]
    assert book.store.times(project(book))[voices[2][0]][0] != pytest.approx(onset)

    draft = preview(book, choice=dict(layers=["ambience"]), enhance="auto", line=3)
    assert fingerprint(project(book)) == original
    receipt = draft["execute"]()
    applied = project(book)
    track, = chapter_strip.shown(applied)
    cid, = track.clips
    assert book.store.times(applied)[cid][0] == pytest.approx(onset)
    assert applied.clip(cid).placement["start_s"] == pytest.approx(onset)
    assert chapter_strip.narration_track(applied) == narration
    assert speech(book) == voices
    assert fingerprint(project(book, 2)) == other

    revised = receipt["state"]["level"](delta_db=-3)["execute"]()
    assert book.store.times(project(book))[cid][0] == pytest.approx(onset)
    revised["undo"]()
    assert fingerprint(project(book)) == fingerprint(applied)
    receipt["undo"]()
    assert fingerprint(project(book)) == original
    assert fingerprint(project(book, 2)) == other


def test_a_followup_never_rewrites_a_chapter_it_did_not_change(book, monkeypatch):
    layers = dict(layers=["music", "ambience"])
    preview(book, choice=layers)["execute"]()
    before = [fingerprint(project(book, n)) for n in (1, 2)]
    # Chapter 1 already has both layers, so the book-wide score only adds to chapter 2.
    draft = preview(book, choice=layers, enhance="book")
    receipt = draft["execute"]()
    first, second = project(book), project(book, 2)
    assert fingerprint(first) == before[0] and fingerprint(second) != before[1]
    save, writes = book.store.save, []

    def record(project):
        writes.append(project.id)
        return save(project)

    monkeypatch.setattr(book.store, "save", record)
    revised = receipt["state"]["level"](delta_db=-3)["execute"]()
    assert fingerprint(project(book, 2)) != fingerprint(second)
    revised["undo"]()
    assert writes == [second.id, second.id]
    assert fingerprint(project(book)) == fingerprint(first)
    assert fingerprint(project(book, 2)) == fingerprint(second)
    receipt["undo"]()
    assert [fingerprint(project(book, n)) for n in (1, 2)] == before
