"""Personal duration metadata and protected performance copies in disposable saved books."""
import pytest

from kakapo import book_project, books
from tests.chapter_fixture import rows
from tests.test_action_registry import actions, post
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_performance_ops import studio as studio


@pytest.fixture
def own(studio):
    shelf = studio.workflow.shelf
    n = shelf.own()["chapters"][0]["n"]
    shelf.own_text(n, "A short announcement.")
    shelf.save_lines(books.OWN, n, rows(studio))
    return dict(book=books.OWN, chapter=n, workspace="script", lang="en")


def duration(desk, ctx, target, status=200, message=""):
    return post(desk, "preview", ctx, status, steps=[dict(op="set_chapter_duration", target_s=target)], message=message)


def test_set_and_clear_duration_without_retiming_existing_work(desk, studio, own):
    shelf = studio.workflow.shelf
    before = shelf.own()
    project = shelf.chapters.find(books.OWN, own["chapter"])
    original = project.to_dict()
    card = duration(desk, own, 34.56)
    assert "No target → 34.6 s" in card["details"] and "music" in card["warning"]
    assert shelf.own() == before
    saved = act(desk, card)
    assert saved["refresh"] == "book"
    assert shelf.chapter(shelf.own(), own["chapter"])["target_s"] == 34.6
    cleared = act(desk, duration(desk, own, 0))
    assert "target_s" not in shelf.chapter(shelf.own(), own["chapter"])
    act(desk, cleared, undo=True)
    act(desk, saved, undo=True)
    assert shelf.own() == before
    assert desk.store.load(project.id).to_dict() == original


def test_duration_scope_authority_and_exact_values(desk, studio, own):
    assert "set_chapter_duration" in actions(desk, own)
    for ctx in (studio.context, dict(studio.context, line=None), dict(own, line=1), dict(own, direct=True, line=1),
                dict(own, dirty=True), dict(own, enhance="book"), dict(own, enhance="scene", startLine=1, endLine=2)):
        assert "set_chapter_duration" not in actions(desk, ctx)
    for bad in (-1, 3601, True):
        duration(desk, own, bad, 422)
    duration(desk, own, .5, 409)
    card = duration(desk, dict(own, lang="zh"), 25, message="将目标时长设为25秒")
    assert "25 秒" in card["details"][0]
    studio.workflow.shelf.own_target(own["chapter"], 40)
    act(desk, card, status=409)
    assert studio.workflow.shelf.own()["chapters"][0]["target_s"] == 40


@pytest.fixture
def selected(studio):
    bid = studio.context["book"]
    lines = rows(studio)
    for i, mood, strength in ((0, "angry", .8), (2, "sad", .5)):
        line = lines[i]
        line.update(mood=mood, mstr=strength)
        line["req"].update(mood=mood, mood_strength=strength)
        if not i:
            line.update(speed=1.2, pitch=3, volume=-2, hold=1.5)
            line["req"].update(speed=1.2, pitch=3., volume=-2., hold=1.5)
        line["key"] = books.line_key(line["req"])
    studio.workflow.shelf.save_lines(bid, 1, lines)
    return dict(studio.context, line=1)


def copy(desk, ctx, destination, status=200, *, message="", **values):
    return post(desk, "preview", ctx, status, message=message, steps=[dict(op="copy_performance", destination=destination, **values)])


def test_same_speaker_preview_and_undo_preserve_per_line_characterization(desk, studio, selected):
    original = rows(studio)
    others = rows(studio, 2)
    project = studio.workflow.shelf.chapters.find(selected["book"], 1)
    old_take = book_project.narration_clips(project)[2].take
    card = copy(desk, selected, "same_speaker")
    assert "line 1" in card["title"] and all("line 3" in item for item in card["details"])
    assert rows(studio) == original
    saved = act(desk, card)
    result = rows(studio)
    assert result[:2] + result[3:] == original[:2] + original[3:]
    assert result[2]["res"] is None and result[2]["key"] == books.line_key(result[2]["req"])
    for key in ("speed", "pitch", "volume", "hold", "mood_strength"):
        assert result[2]["req"][key] == original[0]["req"][key]
    assert result[2]["mstr"] == .8 and result[2]["mood"] == "sad"
    assert old_take in book_project.narration_clips(desk.store.load(project.id))[2].takes
    act(desk, saved, undo=True)
    assert rows(studio) == original and rows(studio, 2) == others


def test_explicit_chapter_copy_and_single_line_subset(desk, studio, selected):
    before = rows(studio)
    result = act(desk, copy(desk, selected, "chapter", controls=["speed"]))
    assert rows(studio)[0] == before[0]
    for i in (1, 2, 3):
        after = rows(studio)[i]
        assert after["req"] == dict(before[i]["req"], speed=1.2)
        assert after["speed"] == 1.2
    act(desk, result, undo=True)
    card = copy(desk, dict(selected, lang="zh"), "line", target_line=4, controls=["pitch"], message="把选中行的音高复制到第4行")
    applied = act(desk, card)
    assert rows(studio)[:3] == before[:3] and rows(studio)[3]["req"] == dict(before[3]["req"], pitch=3.)
    act(desk, applied, undo=True)
    assert rows(studio) == before


def test_copy_requires_explicit_source_and_destination_and_valid_controls(desk, studio, selected):
    for ctx in (dict(selected, direct=True), dict(selected, line=None), dict(selected, dirty=True)):
        assert "copy_performance" not in actions(desk, ctx)
    for invalid in (dict(target_line=4), dict(voice="Guest"), dict(controls=["text"]), dict(controls=["reference"])):
        copy(desk, selected, "chapter", 422, **invalid)
    for n in (1, 8):
        copy(desk, selected, "line", 422, target_line=n)
    # The destination is a typed field. Address words in the message are not a second destination.
    copy(desk, selected, "chapter", 422, chapter=2)
    studio.workflow.engine.speech.facts = lambda: {"speed": True}
    copy(desk, selected, "same_speaker", 422, controls=["pitch"])


@pytest.mark.parametrize("scope", ["book", "chapter", "project", "track", "clip"])
def test_new_approval_invalidates_pending_copy_and_prevents_replacement(desk, studio, selected, scope):
    before = rows(studio)
    card = copy(desk, selected, "chapter")
    shelf = studio.workflow.shelf
    if scope in ("book", "chapter"):
        book = shelf.get(selected["book"])
        protected = book if scope == "book" else book["chapters"][0]
        protected["approved"] = True
        shelf.save(book)
    else:
        project = shelf.chapters.find(selected["book"], 1)
        owner = {"project": project, "track": book_project.narration_track(project),
                 "clip": book_project.narration_clips(project)[1]}[scope]
        owner.extra["approved"] = True
        desk.store.save(project)
    act(desk, card, status=409)
    copy(desk, selected, "chapter", 422)
    assert before == rows(studio)


def test_recheck_new_approval_before_undo(desk, studio, selected):
    applied = act(desk, copy(desk, selected, "same_speaker"))
    after = rows(studio)
    project = studio.workflow.shelf.chapters.find(selected["book"], 1)
    book_project.narration_clips(project)[2].extra["approved"] = True
    desk.store.save(project)
    act(desk, applied, undo=True, status=409)
    assert after == rows(studio)
