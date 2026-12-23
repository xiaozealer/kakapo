"""Stale editor addresses must never point at new material."""
from types import SimpleNamespace

import pytest

from kakapo.studio.conversation import actions_api
from tests.test_action_registry import post
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_conversation import desk as desk
from tests.test_library_ops import bank as bank


def queue(desk, ctx, message, step):
    return "pending/" + post(desk, "preview", ctx, external=True, steps=[step], message=message)["id"]


def test_playhead_relative_proposal_stays_at_original_line(desk, studio):
    studio.workflow.engine.plugin = lambda: None
    ctx = dict(studio.context, line=None, playheadLine=1)
    path = queue(desk, ctx, "Audition this line", dict(op="audition"))
    version = post(desk, "list", ctx)["revision"]
    for position in (2, None):
        moved = dict(ctx, playheadLine=position)
        assert not post(desk, "list", moved)["pending"]
        post(desk, path, moved, 409)
        post(desk, "preview", moved, 409, revision=version, steps=[dict(op="audition")])
    assert post(desk, "list", ctx)["pending"]
    assert post(desk, path, ctx).get("audio")


@pytest.mark.parametrize("incoming,live", [
    (dict(line=None), dict(line=None, playheadLine=3, enhance="auto")),
    (dict(line=2, playheadLine=1), dict(line=2, playheadLine=4)),
    (dict(line=None, startLine=1, endLine=2, playheadLine=1), dict(line=None, startLine=1, endLine=2, playheadLine=4)),
])
def test_cursor_cannot_retarget_a_launcher_chapter_or_explicit_passage(desk, studio, incoming, live):
    seen = []

    @desk.service.actions.action("check_selection", group="test", scope="book", description="Check the selection")
    def probe(chat, steps):
        seen.append(chat.ctx)
        return dict(action="check_selection", title="Checked", detail="Checked")

    original = dict(studio.context, **incoming)
    current = dict(studio.context, **live)
    path = queue(desk, original, "Check this chapter", dict(op="check_selection"))
    assert post(desk, "list", current)["pending"]
    post(desk, path, current)
    assert seen[0].get("playheadLine") == original.get("playheadLine")


@pytest.mark.parametrize("mutation", ["order", "standing", "removed"])
def test_numbered_voice_reference_expires_on_bank_change(desk, bank, mutation):
    ctx = dict(workspace="voices", voice="Sam")
    step = dict(op="voice_reference", change="default", number=1)
    version = post(desk, "list", ctx)["revision"]
    path = queue(desk, ctx, "Choose reference 1", step)
    if mutation == "order":
        bank.bank["Sam"].reverse()
    elif mutation == "standing":
        bank.set_standing("Sam", bank.bank["Sam"][1]["id"])
    else:
        bank.remove_clip("Sam", bank.bank["Sam"][0]["id"])
    assert version != post(desk, "list", ctx)["revision"]
    post(desk, "preview", ctx, 409, revision=version, steps=[step])
    post(desk, path, ctx, 409)


def test_voice_snapshot_without_loaded_bank_is_stable():
    workflow = SimpleNamespace(engine=SimpleNamespace())
    service = SimpleNamespace(workflow=workflow)
    ctx = dict(workspace="voices")
    version = actions_api.selection_revision(service, ctx, None)
    assert version == actions_api.selection_revision(service, ctx, None)
    workflow.engine.bank_name = "New"
    assert version != actions_api.selection_revision(service, ctx, None)


@pytest.mark.parametrize("mutation", ["reordered", "narrator", "bank", "model"])
def test_book_reference_numbers_bind_the_cast_and_speech_model(desk, studio, mutation):
    ctx = studio.context
    engine = studio.workflow.engine
    engine.speech.facts = lambda: {"refs": 1}
    engine.bank["Host"] = [dict(id="active-a", audio="studio/cache/sp_sample_1_0.wav"),
                           dict(id="active-b", audio="studio/cache/sp_sample_1_2.wav")]
    step = dict(op="set_performance", reference=2)
    old = post(desk, "list", ctx)["revision"]
    path = queue(desk, ctx, "Use reference 2", step)
    if mutation == "reordered":
        engine.bank["Host"].reverse()
    elif mutation == "narrator":
        engine.narrator = lambda: "Guest"
    elif mutation == "bank":
        engine.bank_name = "other"
    else:
        engine.version = "Other speech plugin"
    assert old != post(desk, "list", ctx)["revision"]
    post(desk, "preview", ctx, 409, revision=old, steps=[step])
    post(desk, path, ctx, 409)


def test_revision_cannot_be_reused_on_another_clip_range_or_line(desk, studio):
    clip = dict(workspace="timeline", project=desk.p.id, clip="c1")
    selection = dict(clip, rangeStart=0, rangeEnd=1)
    for original, new, step in [
        (clip, dict(clip, clip="c2"), dict(op="timeline_clip", pan=.1)),
        (selection, dict(selection, rangeEnd=1.5), dict(op="range", effect="mute")),
        (studio.context, dict(studio.context, line=1), dict(op="edit_script", text="A new passage.")),
    ]:
        version = post(desk, "list", original)["revision"]
        post(desk, "preview", new, 409, revision=version, steps=[step])


def test_whole_book_proposal_expires_if_another_included_chapter_changes(desk, studio):
    ctx = dict(studio.context, line=None, enhance="book")
    shelf = studio.workflow.shelf
    old = post(desk, "list", ctx)["revision"]
    chapter = shelf.view(ctx["book"], 2)[0]
    chapter[1]["approved"] = True
    shelf.save_lines(ctx["book"], 2, chapter)
    assert old != post(desk, "list", ctx)["revision"]
    post(desk, "preview", ctx, 409, revision=old, steps=[dict(op="set_performance", speed=1.1, speaker="Nia")])


@pytest.mark.parametrize("selection", [
    dict(startLine=2), dict(endLine=2), dict(startLine=3, endLine=2),
    dict(startLine=1, endLine=3, enhance="book"), dict(startLine=1, endLine=2, enhance="chapter"),
    dict(voice="Host"), dict(chapter=None, line=2), dict(book=None),
])
def test_incomplete_or_conflicting_selections_cannot_expand_to_chapter(desk, studio, selection):
    ctx = dict(studio.context, line=None)
    ctx.update(selection)
    post(desk, "list", ctx, 422)
    post(desk, "preview", ctx, 422, steps=[dict(op="review")], external=True, message="Check the chapter")


def test_voice_library_proposals_are_not_studio_wide_commands(desk):
    voice = dict(workspace="voices")
    path = queue(desk, voice, "List the available models", dict(op="models"))
    studio = dict(workspace="studio")
    assert not post(desk, "list", studio)["pending"]
    post(desk, path, studio, 409)
    assert post(desk, path, voice, dismiss=True)["status"] == "dismissed"


def test_empty_scene_can_be_shown_but_cannot_drive_a_preview(desk, studio):
    ctx = dict(studio.context, line=None, enhance="scene")
    assert not post(desk, "list", ctx)["actions"]
    post(desk, "preview", ctx, 409, steps=[dict(op="review")])
