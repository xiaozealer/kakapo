"""Template cues use saved line positions and the same preview, approval and undo as scoring."""
import pytest

from kakapo import books
from kakapo.studio import chapter_strip
from tests.test_action_registry import actions, post
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import rows
from tests.test_assistant_books import studio as studio
from tests.test_conversation import act
from tests.test_conversation import desk as desk


@pytest.fixture
def personal(desk, sfx, studio):
    shelf = studio.workflow.shelf
    n = shelf.own()["chapters"][0]["n"]
    shelf.own_rename(n, "Cue test")
    shelf.save_lines(books.OWN, n, rows(studio))
    items = [dict(task="add-effect", at="line", quote="Is anyone", line=1, prompt="soft chime", dur_s=2),
             dict(task="add-effect", at="end", prompt="two footsteps", dur_s=1)]
    shelf.own_todo(n, items=items)
    return shelf, dict(workspace="script", book=books.OWN, chapter=n), items


def _pending(shelf, ctx):
    return shelf.chapter(shelf.get(books.OWN), ctx["chapter"]).get("todo") or []


def _make(desk, ctx, *, status=200, **args):
    return post(desk, "preview", ctx, status, steps=[dict(op="generate_template_layers", **args)])


@pytest.mark.parametrize("args,count", [({}, 2), ({"number": 1}, 1)])
def test_template_is_a_private_plan_then_approved_then_reversible(desk, personal, args, count):
    shelf, ctx, items = personal
    n = ctx["chapter"]
    before = shelf.view(books.OWN, n)[0]
    lay = chapter_strip.layout(shelf.root, before, desk.service.workflow.engine.pace)
    card = _make(desk, ctx, **args)
    assert card.get("token") and not desk.service.workflow.plans.jobs, card
    preview = act(desk, card)
    assert preview.get("token") and len(preview["audio"]) >= 2, preview
    assert preview["auditionRequired"] == 2 and preview["audio"][1]["label"] == "Preview mix"
    assert not chapter_strip.shown(chapter_strip.find_companion(desk.store, books.OWN, n))
    assert _pending(shelf, ctx) == items
    saved = act(desk, preview)
    p = chapter_strip.narrate(desk.store, books.OWN, n, before, lay, desk.service.workflow.engine.pace, persist=False)
    times = desk.store.times(p)
    starts = sorted(times[cid][0] for track in chapter_strip.shown(p) for cid in track.clips)
    assert starts == pytest.approx([lay["lines"][1]["start_s"], lay["duration_s"]][:count], abs=.001)
    assert _pending(shelf, ctx) == items[count:] and before == shelf.view(books.OWN, n)[0]
    act(desk, saved, undo=True)
    assert _pending(shelf, ctx) == items
    assert before == shelf.view(books.OWN, n)[0]
    assert not chapter_strip.shown(chapter_strip.find_companion(desk.store, books.OWN, n))


def test_changed_template_cannot_be_applied_and_moved_quotes_must_match(desk, personal):
    shelf, ctx, items = personal
    assert "generate_template_layers" not in actions(desk, dict(ctx, line=1))
    preview = act(desk, _make(desk, ctx, number=1))
    shelf.own_todo(ctx["chapter"], items=[dict(items[0], quote="This quote has changed")])
    act(desk, preview, status=409)
    assert not chapter_strip.shown(chapter_strip.find_companion(desk.store, books.OWN, ctx["chapter"]))
    _make(desk, ctx, status=409)
    _make(desk, ctx, status=409, number=2)


def test_failed_pending_cue_update_rolls_back_backing_and_template(desk, personal, monkeypatch):
    shelf, ctx, items = personal
    n = ctx["chapter"]
    before = shelf.view(books.OWN, n)[0]
    preview = act(desk, _make(desk, ctx, number=1))
    write = shelf.own_todo

    def fail(*args, **fields):
        write(*args, **fields)
        raise ValueError("interrupted cue update")

    monkeypatch.setattr(shelf, "own_todo", fail)
    act(desk, preview, status=409)
    assert _pending(shelf, ctx) == items
    assert shelf.view(books.OWN, n)[0] == before
    assert not chapter_strip.shown(chapter_strip.find_companion(desk.store, books.OWN, n))


def test_saved_solo_cannot_produce_an_inaudible_template_preview(desk, personal):
    shelf, ctx, items = personal
    companion = chapter_strip.find_companion(desk.store, books.OWN, ctx["chapter"])
    _, track = desk.store.add_track(companion.id, "Solo music", "music")
    desk.store.change_track(companion.id, track.id, solo=True)
    denied = _make(desk, ctx, status=409)
    assert "Solo" in denied["detail"] and not desk.service.workflow.plans.jobs
    assert _pending(shelf, ctx) == items and desk.store.load(companion.id).track(track.id).solo
