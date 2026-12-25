"""Typed book edits and native confirmations on disposable English and Mandarin manuscripts."""
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo import books, portable, script
from kakapo.project.store import LOCKED
from kakapo.studio import books_api
from kakapo.studio.timeline_plan import revision
from tests.test_action_registry import actions
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import rows
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_book_settings_actions import context, preview
from tests.test_chapter_queue_ops import fresh as fresh
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_production_ops import own as own
from tests.test_production_ops import scene as scene


@pytest.fixture
def api(studio):
    app = FastAPI()
    wf = studio.workflow
    wf.checks = wf.takes = None
    books_api.mount(app, wf, None, studio.url_of)
    with TestClient(app) as client:
        yield client


def test_import_requires_file_picker_and_no_external_actions(desk, fresh, own):
    card = preview(desk, fresh, "import_manuscript")
    assert card["command"] == "import_book" and "token" not in card
    preview(desk, fresh, "import_manuscript", path="/private/manuscript", status=422)
    names = {"delete_book", "delete_personal_chapter", "edit_chapter_source", "merge_chapters",
             "comparison_history", "import_manuscript", "import_backing_audio", "resplit_chapter"}
    for ctx in (own, fresh):
        assert not names.intersection(actions(desk, ctx, external=True))
        assert names.intersection(actions(desk, dict(ctx, line=1))) == {"import_backing_audio"}
        assert not names.intersection(actions(desk, dict(ctx, dirty=True)))
    assert "delete_book" not in actions(desk, dict(fresh, enhance="chapter"))
    assert "delete_personal_chapter" in actions(desk, dict(own, enhance="chapter"))


def test_merge_untouched_neighbors_undo_and_refuse_changed_source(desk, studio, fresh):
    shelf, bid = studio.workflow.shelf, fresh["book"]
    source = [shelf.raw(bid, i) for i in (1, 2)]
    book = shelf.get(bid)
    card = preview(desk, fresh, "merge_chapters")
    assert len(card["details"]) == 2 and shelf.get(bid) == book
    receipt = act(desk, card)
    assert shelf.raw(bid, 1) == "\n".join(source)
    assert [c["n"] for c in shelf.get(bid)["chapters"]] == [1, 3, 4]
    act(desk, receipt, undo=True)
    assert shelf.get(bid) == book and [shelf.raw(bid, i) for i in (1, 2)] == source
    card = preview(desk, fresh, "merge_chapters")
    shelf.save_lines(bid, 2, rows(studio))
    act(desk, card, status=409)
    preview(desk, fresh, "merge_chapters", status=409)
    preview(desk, dict(fresh, chapter=4), "merge_chapters", status=409)


def test_new_edits_block_merge_undo(desk, studio, fresh):
    receipt = act(desk, preview(desk, fresh, "merge_chapters"))
    shelf = studio.workflow.shelf
    shelf.update(fresh["book"], title="Changed")
    act(desk, receipt, undo=True, status=409)
    assert shelf.get(fresh["book"])["title"] == "Changed"


def test_source_preserves_lines_and_takes(desk, studio, own):
    shelf = studio.workflow.shelf
    before = shelf.view(books.OWN, 1)[0]
    original = shelf.own()
    op = "edit_chapter_source"
    card = preview(desk, own, op, replace="Separate", text=" 海岸 ")
    assert shelf.raw(books.OWN, 1) == "Separate chapter"
    receipt = act(desk, card)
    assert shelf.raw(books.OWN, 1) == " 海岸  chapter" and shelf.view(books.OWN, 1)[0] == before
    act(desk, receipt, undo=True)
    assert shelf.raw(books.OWN, 1) == "Separate chapter" and shelf.own() == original
    preview(desk, own, op, replace="a", text="b", status=409)
    receipt = act(desk, preview(desk, own, op, text="New text"))
    shelf.own_text(1, "Subsequent edit")
    act(desk, receipt, undo=True, status=409)
    assert shelf.raw(books.OWN, 1) == "Subsequent edit"


def test_source_blocks_ambiguous_phrase_detached_script_and_shared_file(desk, studio, own):
    shelf = studio.workflow.shelf
    shelf.own_text(1, "哈哈哈哈")
    preview(desk, own, "edit_chapter_source", replace="哈哈哈", text="好", status=409)
    proposal = preview(desk, own, "edit_chapter_source", text="好")
    text = Path(shelf.path(books.OWN, "text", "1.txt"))
    other = text.with_name("unrelated.txt")
    other.hardlink_to(text)
    act(desk, proposal, status=409)
    assert text.read_text() == other.read_text() == "哈哈哈哈"
    mirror = Path(shelf.path(books.OWN, "state", "1.json"))
    mirror.rename(mirror.with_name("detached.json"))
    preview(desk, own, "edit_chapter_source", text="好", status=409)


def test_backing_picker_selection_and_revision_guards(desk, studio):
    ctx = context(studio, line=3)
    shelf = studio.workflow.shelf
    op = "import_backing_audio"
    card = preview(desk, ctx, op, layer="music")
    args = card["commandArgs"]
    assert card["command"] == "pick_backing_audio" and "token" not in card
    assert args["line"] == 3 and args["start"] >= 4 and args["track"] is None
    preview(desk, ctx, op, layer="effects", line=2, status=409)
    p = shelf.chapters.find(ctx["book"], 1)
    assert args["projectRevision"] == revision(p.to_dict())
    p, tr = desk.store.add_track(p.id, "Score", "music", "anchored")
    after_card = preview(desk, ctx, op, layer="music")
    assert "Score" in after_card["detail"]
    after = after_card["commandArgs"]
    assert after["track"] == tr.id and after["editorRevision"] == args["editorRevision"]
    assert after["projectRevision"] != args["projectRevision"] and after["projectRevision"] == revision(p.to_dict())
    p.track(tr.id).extra[LOCKED] = True
    desk.store.save(p)
    preview(desk, ctx, op, layer="music", status=409)


def test_comparison_coordinates_hide_withdrawal_handles(desk, studio):
    ctx = context(studio)
    path = Path(studio.workflow.shelf.path(ctx["book"], "comparisons.json"))
    path.write_text(json.dumps({"private": dict(position=2, chapter=1, training_allowed=False, version="secret")}))
    card = preview(desk, ctx, "comparison_history")
    assert card["details"] == ["Chapter 1 · line 2"]
    assert "token" not in card and "secret" not in str(card) and "private" not in str(card)


def test_removal_requires_review_and_fresh_native_confirmation(api, desk, studio):
    ctx = context(studio)
    bid = ctx["book"]
    shelf = studio.workflow.shelf
    card = preview(desk, ctx, "delete_book")
    assert card["command"] == "confirm_book_removal" and "token" not in card
    assert len(shelf.get(bid)["chapters"]) == 2
    shelf.update(bid, title="Renamed")
    endpoint = "/api/books/" + bid
    assert api.delete(endpoint, params=dict(expected=card["commandArgs"]["editorRevision"])).status_code == 409
    current = preview(desk, ctx, "delete_book")["commandArgs"]["editorRevision"]
    p = shelf.chapters.find(bid, 2)
    p.clip("c1").extra[LOCKED] = True
    desk.store.save(p)
    preview(desk, ctx, "delete_book", status=409)
    assert api.delete(endpoint, params=dict(expected=current)).status_code == 409
    assert shelf.get(bid)["title"] == "Renamed"
    p.clip("c1").extra.pop(LOCKED)
    desk.store.save(p)
    reviewed = preview(desk, ctx, "delete_book")["commandArgs"]["editorRevision"]
    assert api.delete(endpoint, params=dict(expected=reviewed)).status_code == 200


def test_personal_delete_bound_to_exact_chapter(api, desk, studio, own):
    shelf = studio.workflow.shelf
    card = preview(desk, own, "delete_personal_chapter")
    stamp = card["commandArgs"]["editorRevision"]
    endpoint = f"/api/books/{books.OWN}/chapters/1"
    shelf.own_text(1, "Keep me")
    assert api.delete(endpoint, params=dict(expected=stamp)).status_code == 409
    assert shelf.raw(books.OWN, 1) == "Keep me"
    reviewed = preview(desk, own, "delete_personal_chapter")["commandArgs"]["editorRevision"]
    assert api.delete(endpoint, params=dict(expected=reviewed)).status_code == 200
    assert shelf.own()["chapters"][0]["n"] != 1


@pytest.fixture
def split(studio, fresh):
    wf = studio.workflow
    wf.split = lambda text, known, partial, on_chunk, before: script.split_text(text, wf.engine.bank, use_llm=False, narrator="Host")
    bid = fresh["book"]
    sample = rows(studio)[1]
    wf.shelf.save_lines(bid, 1, [sample, dict(text="Original line", label="NARRATOR", voice="Host")])
    wf.shelf.update(bid, characters={"小林": "Guest"})
    Path(wf.shelf.path(bid, "text", "1.txt")).write_text(f"Nia: {sample['text']}\n小林：今晚出发。", encoding="utf-8")
    return fresh


def test_split_staged_from_actual_script_keeps_recording_and_undo(desk, studio, split):
    shelf, bid = studio.workflow.shelf, split["book"]
    before = shelf.view(bid, 1)[0]
    candidate = act(desk, preview(desk, split, "resplit_chapter"))
    assert shelf.view(bid, 1)[0] == before and "小林 · Guest" in candidate["details"][1]
    result = act(desk, candidate)
    after = shelf.view(bid, 1)[0]
    assert after[0] == before[0] and after[1]["text"] == "今晚出发。"
    act(desk, result, undo=True)
    assert shelf.view(bid, 1)[0] == before


def test_split_rejects_stale_source_and_lost_recordings(desk, studio, split):
    shelf, bid = studio.workflow.shelf, split["book"]
    before = shelf.view(bid, 1)[0]
    candidate = act(desk, preview(desk, split, "resplit_chapter"))
    Path(shelf.path(bid, "text", "1.txt")).write_text("Host: Another line\nGuest: Again", encoding="utf-8")
    act(desk, candidate, status=409)
    act(desk, preview(desk, split, "resplit_chapter"), status=409)
    assert shelf.view(bid, 1)[0] == before


def test_queue_revalidates_plan_after_final_consent(desk, studio, fresh, monkeypatch):
    from types import SimpleNamespace

    wf = studio.workflow
    wf.checks = wf.takes = wf.engine.cancel = None
    wf.voice_jobs = SimpleNamespace(bank_busy=lambda: False)
    started = []
    wf.runner.start = lambda bid, ns, *a, **kw: started.append(ns) or {"state": "running"}
    app = FastAPI()
    books_api.mount(app, wf, None, studio.url_of)
    card = preview(desk, fresh, "plan_chapter_queue", chapters=[1, 2])
    body = dict(book=fresh["book"], chapters=[2], expected=dict(chapters=[1, 2], revision=card["queueRevision"]))
    monkeypatch.setattr(wf.shelf, "summary", lambda *_: pytest.fail("must not migrate saved work"))
    with TestClient(app) as api:
        for chosen in ([True], ["2"], [2.0]):
            assert api.post("/api/books/run", json={**body, "chapters": chosen}).status_code == 422
        assert api.post("/api/books/run", json={**body, "chapters": "remaining"}).status_code == 409
        assert api.post("/api/books/run", json={**body, "chapters": [4]}).status_code == 409
        assert api.post("/api/books/run", json={**body, "chapters": [2, 1]}).status_code == 409
        assert api.post("/api/books/run", json={**body, "steps": ["cast"]}).status_code == 409
        assert not started
        assert api.post("/api/books/run", json=body).status_code == 200
        wf.shelf.save_lines(fresh["book"], 1, rows(studio))
        assert api.post("/api/books/run", json=body).status_code == 409
        assert started == [[2]]


@pytest.mark.parametrize("undo", [False, True])
@pytest.mark.parametrize("operation", ["edit_chapter_source", "merge_chapters"])
def test_write_failure_rolls_back_source_and_metadata(desk, studio, own, fresh, monkeypatch, operation, undo):
    shelf = studio.workflow.shelf
    ctx = own if operation == "edit_chapter_source" else fresh
    args = dict(text="城外刮起了风。") if ctx is own else {}
    proposal = preview(desk, ctx, operation, **args)
    if undo:
        proposal = act(desk, proposal)

    root = Path(shelf.path(ctx["book"]))

    def contents():
        return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    before = contents()

    def fail(_):
        raise OSError("Simulated index write failure")

    monkeypatch.setattr(shelf, "save", fail)
    act(desk, proposal, undo=undo, status=409)
    assert contents() == before
    assert not list(root.glob(".edit-*"))


def test_restore_failure_keeps_the_backup_and_still_restores_the_neighbor(desk, studio, fresh, monkeypatch):
    shelf = studio.workflow.shelf
    text = Path(shelf.path(fresh["book"], "text"))
    first, second = text / "1.txt", text / "2.txt"
    before = first.read_bytes(), second.read_bytes()
    proposal = preview(desk, fresh, "merge_chapters")
    replace = portable.replace

    def fail(_):
        raise OSError("Simulated publication failure")

    def restore(path, target):
        if target == first:
            raise OSError("Simulated restore failure")
        return replace(path, target)

    monkeypatch.setattr(shelf, "save", fail)
    monkeypatch.setattr(portable, "replace", restore)
    act(desk, proposal, status=409)
    backup, = text.glob(".edit-*/1.txt")
    assert (backup.read_bytes(), second.read_bytes()) == before


@pytest.mark.parametrize("undo", [False, True])
def test_re_split_failure_reverts_to_the_last_saved_performances(desk, studio, split, monkeypatch, undo):
    shelf, bid = studio.workflow.shelf, split["book"]
    proposal = act(desk, preview(desk, split, "resplit_chapter"))
    if undo:
        proposal = act(desk, proposal)
    saved = shelf.view(bid, 1)[0]
    project = shelf.chapters.find(bid, 1)
    path = desk.store._file(project.id)
    files = [path, path.with_suffix(".json.bak"), Path(shelf.path(bid, "state", "1.json"))]

    def contents():
        return {p: p.read_bytes() for p in files if p.is_file()}

    before = contents()
    write = shelf.put_state
    attempts = []

    def fail_once(*args):
        attempts.append(True)
        write(*args)
        if len(attempts) == 1:
            raise OSError("Simulated publication failure")

    monkeypatch.setattr(shelf, "put_state", fail_once)
    act(desk, proposal, undo=undo, status=409)
    assert len(attempts) == 1 and contents() == before
    assert shelf.view(bid, 1)[0] == saved and shelf.chapters.find(bid, 1).to_dict() == project.to_dict()


def _propose(desk, model, context, message, operation, **options):
    queue, _ = model
    queue.append(plan(dict(op=operation, **options)))
    response = desk.client.post("/api/assistant", json=dict(context=context, message=message))
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("personal", [True, False])
def test_deletion_is_a_confirmation_command_on_the_open_selection(desk, studio, model, own, fresh, personal):
    # The selection decides what would be deleted; the words do not. Only the user's native confirmation deletes.
    shelf = studio.workflow.shelf
    if personal:
        target, other = own["chapter"], shelf.own_add()
        rename = shelf.own_rename
        ctx, op = own, "delete_personal_chapter"
    else:
        target, other = fresh["book"], studio.context["book"]
        def rename(bid, title):
            shelf.update(bid, title=title)
        ctx, op = fresh, "delete_book"
    rename(target, "Cinder")
    rename(other, "Cinder Archive")
    before = shelf.get(ctx["book"])
    card = _propose(desk, model, ctx, "Delete Cinder Archive", op)
    assert card.get("command") == "confirm_book_removal" and "token" not in card, card
    assert "Archive" not in card["detail"]
    assert shelf.get(ctx["book"]) == before


def test_merge_joins_the_open_chapter_with_its_neighbour(desk, model, fresh):
    card = _propose(desk, model, fresh, "Join chapters 1 and 4", "merge_chapters")
    assert "token" in card and card["details"][:2] == ["1 · Room 1", "2 · Room 2"], card


def test_score_card_names_every_backing_track_it_mutes(desk, model, scene):
    # mute_existing is the model's typed choice. The card names each track it mutes, whatever the wording.
    project = desk.store.load(scene["project"])
    for name in ("Air", "Air Pad"):
        _, bed = desk.store.add_track(project.id, name, "music")
        desk.store.add_clip(project.id, bed.id, takes=[project.clip("c1").take])
    for text in ("Mute Air for a new score", "Mute both backing layers but preserve Air Pad", "给这一场配新音乐"):
        card = _propose(desk, model, scene, text, "score_scene", mute_existing=True)
        assert card.get("token") and "Mute 2" in card["details"][0], card
        assert "Air, Air Pad" in card["details"][0]


def test_picker_prefers_the_compatible_empty_lane(desk, studio):
    ctx = context(studio, line=1)
    p = studio.workflow.shelf.chapters.find(ctx["book"], 1)
    _, occupied = desk.store.add_track(p.id, "Busy", "effects")
    desk.store.add_clip(p.id, occupied.id, takes=[p.clip(p.tracks[-1].clips[0]).take])
    p, air = desk.store.add_track(p.id, "Atmosphere", "effects")
    air.extra["layer"] = "ambience"
    desk.store.save(p)
    _, free = desk.store.add_track(p.id, "Stage", "effects")
    card = preview(desk, ctx, "import_backing_audio", layer="effects")
    assert card["commandArgs"]["track"] == free.id
