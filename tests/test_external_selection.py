"""A launcher's proposal can narrow a selection. It cannot redirect it."""
import pytest

from tests.test_action_registry import actions, post
from tests.test_action_scope_guards import queue
from tests.test_assistant_books import rows
from tests.test_assistant_books import studio as studio
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_library_ops import bank as bank


def snapshot(studio):
    return [rows(studio, n) for n in (1, 2)]


VOICE = dict(op="edit_script", speaker="narrator", voice="Guest")


@pytest.mark.parametrize("selection, message, step", [
    (dict(line=1), "Use Guest for the narrator on line 3 in chapter 2.", dict(VOICE, chapter=2, first_line=3)),
    (dict(line=1), "Use Guest for the narrator on line 3.", dict(VOICE, first_line=3)),
    (dict(line=1), "Use Guest for the narrator throughout this book.", dict(VOICE, whole_book=True)),
    (dict(line=1), "Use Guest for the narrator in this chapter.", dict(VOICE, chapter=1)),
    (dict(line=1), "第 3 行的旁白用 Guest。", dict(VOICE, line_ids=["missing"])),
    (dict(startLine=1, endLine=2, enhance="scene"), "Use Guest for the narrator on line 3.", dict(VOICE, first_line=3)),
    (dict(), "Use Guest for the narrator in chapter 2.", dict(VOICE, chapter=2)),
    (dict(line=1), "Set line 3 to speed 1.1.", dict(op="set_performance", speed=1.1, first_line=3)),
])
def test_inspected_request_never_changes_its_book_address(desk, studio, selection, message, step):
    ctx = dict(studio.context, line=None) | selection
    before = snapshot(studio)
    item = queue(desk, ctx, message, step)
    result = post(desk, item, ctx, 422)
    assert "token" not in result and snapshot(studio) == before


@pytest.mark.parametrize("selection", [
    dict(line=1), dict(startLine=1, endLine=2), dict(), dict(enhance="book"),
])
def test_scoped_proposal_can_narrow_to_one_line_and_undo(desk, studio, selection):
    ctx = dict(studio.context, line=None) | selection
    before = snapshot(studio)
    msg = "Use Guest for the narrator on line 1 in chapter 1."
    proposal = post(desk, queue(desk, ctx, msg, dict(VOICE, chapter=1, first_line=1)), ctx)
    assert proposal.get("token") and snapshot(studio) == before
    applied = act(desk, proposal)
    first, other = snapshot(studio)
    assert first[0]["voice"] == "Guest" and first[1:] == before[0][1:] and other == before[1]
    act(desk, applied, undo=True)
    assert snapshot(studio) == before


def test_explicit_external_book_includes_only_versioned_chapters(desk, studio):
    ctx = dict(studio.context, line=None, enhance="book")
    shelf = studio.workflow.shelf
    book = shelf.get(ctx["book"])
    shelf.chapter(book, 2)["include"] = False
    shelf.save(book)
    item = queue(desk, ctx, "Use Guest for the narrator on line 1 in chapter 2.", dict(VOICE, chapter=2, first_line=1))
    post(desk, item, ctx, 422)


def test_external_menu_preserves_local_book_authority(desk, studio):
    line = dict(studio.context, line=1)
    wider = {"copy_performance", "export", "models", "new_project"}
    assert wider <= actions(desk, line).keys()
    assert not wider.intersection(actions(desk, line, external=True))
    chapter = dict(line, line=None)
    assert "book_settings" in actions(desk, chapter)
    assert "book_settings" not in actions(desk, chapter, external=True)
    assert "book_settings" in actions(desk, dict(chapter, enhance="book"), external=True)
    post(desk, "list", dict(line, _fixed_selection=False), 422)


def test_fixed_voice_cannot_change_the_active_library_or_other_voices(desk, bank):
    ctx = dict(workspace="voices", voice="Sam")
    assert {"new_bank", "switch_bank"}.issubset(actions(desk, ctx))
    external = actions(desk, ctx, external=True)
    assert "voice_reference" in external
    assert not {"models", "new_bank", "switch_bank", "restore_voices", "set_narrator"}.intersection(external)
    other = dict(op="voice_reference", voice="Guest", change="default", number=1)
    post(desk, queue(desk, ctx, "Use Guest reference 1", other), ctx, 409)


def test_scoped_exports_cannot_switch_to_a_mix_or_another_clip(desk):
    ctx = dict(workspace="timeline", project=desk.p.id, clip="c1")
    external = actions(desk, ctx, external=True)
    assert "export" in external
    assert not {"new_project", "duplicate_project", "models"}.intersection(external)
    for target in ("mix", "recordings"):
        post(desk, "preview", ctx, 422, external=True, steps=[dict(op="export", target=target)],
             message="Export the entire mix as WAV.")
    path = queue(desk, ctx, "Export the selected clip as WAV.", dict(op="export", target="selected"))
    assert post(desk, path, ctx).get("token")
