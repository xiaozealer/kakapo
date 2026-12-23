"""The model can specify an edit or a picker, never a bank path or consent statement."""
import json
from pathlib import Path

import pytest

from kakapo import book_project, script
from kakapo.studio import voices_api
from kakapo.tts import banks
from tests.chapter_fixture import rows
from tests.test_action_registry import actions, post
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_library_ops import bank as bank

HERE = {"workspace": "voices", "voice": "Sam"}
STUDIO = {"workspace": "studio"}


def request(desk, ctx, op, status=200, **args):
    return post(desk, "preview", ctx, status, steps=[dict(op=op, **args)])


def check(desk, ctx, op, **args):
    card = request(desk, ctx, op, **args)
    assert not {"token", "undo", "confirm", "job"} & card.keys()
    assert card["action"] == op and card["command"] == "review_voice_operation"
    assert card["commandArgs"]["bank"] == desk.service.workflow.engine.bank_name
    step = card["commandArgs"]["step"]
    assert step["op"] == op and args.items() <= step.items()
    assert card["commandArgs"] == post(desk, "preview", ctx, steps=[step])["commandArgs"]
    return card


@pytest.mark.parametrize("step", [
    dict(op="capture_voice", source="record", name="雨声"),
    dict(op="capture_voice", source="files", append=True),
    dict(op="bank_archive", mode="save"),
    dict(op="bank_archive", mode="import"),
    dict(op="build_voice_bank", name="New show"),
    dict(op="remove_voice"),
])
def test_proposals_are_replayable_but_cannot_submit_the_underlying_form(desk, bank, tmp_path, step):
    before = set(tmp_path.rglob("*"))
    old = banks.read_clips(bank.root, bank.bank_name)
    card = check(desk, HERE, **step)
    assert str(tmp_path) not in str(card)
    assert old == banks.read_clips(bank.root, bank.bank_name) and set(tmp_path.rglob("*")) == before
    assert step["op"] not in actions(desk, HERE, external=True)
    post(desk, "preview", HERE, 403, external=True, message="Do this", steps=[step])
    for key in ("path", "file", "note", "basis", "consent", "accept", "sure"):
        post(desk, "preview", HERE, 422, steps=[dict(step, **{key: "yes"})])


def test_voice_and_bank_identity_checks(desk, bank, monkeypatch):
    assert "delete_bank" not in actions(desk, STUDIO)
    assert "remove_voice" in actions(desk, HERE)
    assert "remove_voice" not in actions(desk, {"workspace": "voices"})
    assert "Sam" in str(request(desk, STUDIO, "inspect_voice_bank")["details"])
    request(desk, HERE, "remove_voice", 409, voice="Maya")
    request(desk, HERE, "capture_voice", 409, source="record", name="Maya", append=True)
    request(desk, HERE, "capture_voice", 409, source="files", name="Sam")
    request(desk, HERE, "build_voice_bank", 409, name="../outside")
    initial = check(desk, HERE, "remove_voice")
    banks.set_rights(bank.root, bank.bank_name, ["Sam"], "consent", "Keep this private")
    current = check(desk, HERE, "remove_voice")
    assert "Keep this private" not in str(current) and current["commandArgs"] != initial["commandArgs"]
    banks.create(bank.root, "New")
    bank.use_bank("New")
    banks.set_active(bank.root, "New")
    request(desk, STUDIO, "delete_bank", 409, name="Elsewhere")
    check(desk, STUDIO, "delete_bank", name="New")
    monkeypatch.setattr(voices_api, "starter_view", lambda e: dict(ready=True, model="Fixture", need=None))
    check(desk, STUDIO, "starter_voices")
    assert "New" in banks.names(bank.root) and not bank.voices()


def test_extraction_targets_one_generation_and_no_paths(desk, bank, tmp_path):
    jobs = desk.service.workflow.voice_jobs
    jobs.bank = dict(state="running", name="Radio", started=1., note="secret", log=["not for chat"])
    first = check(desk, STUDIO, "voice_extraction", mode="stop")
    assert "secret" not in str(first) and "not for chat" not in str(first)
    jobs.bank["started"] = 5
    assert first["commandArgs"] != check(desk, STUDIO, "voice_extraction", mode="stop")["commandArgs"]
    request(desk, STUDIO, "voice_extraction", 409, mode="stop", name="Episode")
    jobs.bank["state"] = "cancelled"
    request(desk, STUDIO, "voice_extraction", 409, mode="stop")
    path = tmp_path / "studio/builds/Radio"
    path.mkdir(parents=True)
    for mode in ["resume", "discard"]:
        check(desk, STUDIO, "voice_extraction", mode=mode, name="Radio")
    request(desk, STUDIO, "voice_extraction", 409, mode="discard", name="Unknown")
    assert path.is_dir()


@pytest.fixture
def chapter(studio, desk, bank, monkeypatch):
    # Use the real disposable chapter including pre-existing takes.
    bank.pace = {"gap_same": .2, "gap_change": .45}
    bank.speech.find = lambda: None
    bank.bank["Host"] = bank.bank["Maya"]
    bank.bank["Guest"] = bank.bank["Sam"]
    monkeypatch.setattr(bank, "narrator", lambda: "Host")
    Path(bank.custom_cards).write_text(json.dumps({name: dict(profile={}, sound={}) for name in bank.bank}))
    studio.workflow.ensure_llm = lambda: True
    return dict(studio.context, line=None, castPool=["Sam"])


def test_local_pool_is_part_of_selection_revision_and_never_a_model_parameter(desk, bank, chapter):
    before = post(desk, "list", chapter)["revision"]
    args = dict(op="casting_pool", mode="include", voices=["Maya"])
    card = request(desk, chapter, **args)
    assert card["command"] == "apply_casting_pool" and "token" not in card
    assert card["commandArgs"]["before"] == ["Sam"]
    assert set(card["commandArgs"]["after"]) == {"Maya", "Sam"}
    request(desk, chapter, "casting_pool", 409, mode="include", voices=["Host"])
    post(desk, "list", chapter, 422, external=True)
    post(desk, "preview", dict(chapter, castPool=None), 409, revision=before, steps=[args])
    post(desk, "list", dict(STUDIO, castPool=["Sam"]), 422)
    assert "recast_speakers" not in actions(desk, dict(chapter, line=2))
    assert "recast_speakers" not in actions(desk, dict(chapter, enhance="book"))
    request(desk, chapter, "recast_speakers", 422, castPool=["Maya"])


def test_recast_preview_is_local_and_reversible(desk, bank, studio, chapter, monkeypatch):
    log = []

    def cast(lines, cards, *a, **kw):
        log.append((sorted(cards), kw["only"]))
        return {"Nia": {"voice": "Sam"}}

    monkeypatch.setattr(script.casting, "cast", cast)
    initial, second = rows(studio), rows(studio, 2)
    book = studio.workflow.shelf.get(chapter["book"])
    old_take = book_project.narration_clips(studio.workflow.shelf.chapters.find(chapter["book"], 1))[1].take
    ready = request(desk, chapter, "recast_speakers")
    assert not log
    preview = act(desk, ready)
    assert log == [(["Sam"], ["Nia"])] and rows(studio) == initial
    assert "Sam" in str(preview["details"]) and not Path(bank.cast_map).exists()
    receipt = act(desk, preview)
    changed = rows(studio)
    assert changed[1]["voice"] == "Sam" and not changed[1]["res"]
    assert changed[:1] + changed[2:] == initial[:1] + initial[2:] and rows(studio, 2) == second
    assert old_take in book_project.narration_clips(studio.workflow.shelf.chapters.find(chapter["book"], 1))[1].takes
    assert book.get("characters") == studio.workflow.shelf.get(chapter["book"]).get("characters")
    act(desk, receipt, undo=True)
    assert rows(studio) == initial


def test_recast_respects_stale_bank_and_approval(desk, studio, bank, chapter, monkeypatch):
    monkeypatch.setattr(script.casting, "cast", lambda *a, **kw: {"Nia": {"voice": "Sam"}})
    before = rows(studio)
    preview = act(desk, request(desk, chapter, "recast_speakers", mode="everyone"))
    assert rows(studio) == before
    assert "Sam" in str(preview["details"])
    Path(bank.custom_cards).write_text("{}")
    act(desk, preview, status=409)
    assert rows(studio) == before


def test_scripted_model_can_stage_a_recording_without_receiving_pool(desk, model, bank, chapter):
    queue, log = model
    queue.append(plan(dict(op="capture_voice", name="Luca", source="record")))
    result = desk.client.post("/api/assistant", json=dict(context=chapter, message="Record a voice named Luca."))
    assert result.status_code == 200 and result.json()["command"] == "review_voice_operation", result.text
    assert "castPool" not in str(log) and "token" not in result.json()


def test_casting_pool_card_follows_the_typed_voices_whatever_the_wording(desk, model, bank, chapter):
    # The typed voices decide the change. The card shows the exact before and after, so the user checks it.
    queue, _ = model
    for message in ("Include Maya in automatic casting, do not add Guest.", "把 Guest 加进候选名单。", "OK"):
        queue.append(plan(dict(op="casting_pool", mode="include", voices=["Guest"])))
        result = desk.client.post("/api/assistant", json=dict(context=chapter, message=message))
        assert result.status_code == 200 and "token" not in result.json(), result.text
        assert result.json()["command"] == "apply_casting_pool"
        assert set(result.json()["commandArgs"]["after"]) == {"Sam", "Guest"}
        assert result.json()["details"] == ["Sam", "→ Sam, Guest"]


def test_casting_enforces_the_full_set_of_unprotected_voices(desk, bank, chapter):
    def check(ctx, mode, names=None, status=409, message="Change automatic casting."):
        args = dict(op="casting_pool", mode=mode)
        if names:
            args["voices"] = names
        return post(desk, "preview", ctx, status, message=message, steps=[args])

    # Only structure is checked: eligible exact names, no duplicates, a real change.
    check(chapter, "include", ["Nobody"])
    check(chapter, "include", ["Maya", "Maya"])
    check(chapter, "all", ["Maya"])
    check(chapter, "include", ["Sam"])
    check(chapter, "include", ["Ma"])
    for message in ("Add Maya, leave Sam unchanged.", "只让 Maya 和 Guest 参与选角。", "Leave Maya alone."):
        check(chapter, "include", ["Maya"], 200, message)
        check(chapter, "only", ["Maya", "Guest"], 200, message)
