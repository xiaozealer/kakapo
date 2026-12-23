"""Real chapter takes, immutable source excerpts and standalone score review."""
import shutil
import threading

import pytest

from kakapo import books
from kakapo.project.store import LOCKED
from kakapo.studio import cinematic_session
from tests.test_action_registry import actions, post
from tests.test_assistant_books import rows
from tests.test_assistant_books import studio as studio
from tests.test_book_settings_actions import context, preview
from tests.test_cinematic import dialogue
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import local as local


@pytest.fixture
def book(studio):
    studio.workflow.engine.lock = threading.Lock()
    return context(studio)


@pytest.fixture
def own(studio):
    shelf = studio.workflow.shelf
    n = shelf.own()["chapters"][0]["n"]
    shelf.own_text(n, "Separate chapter")
    shelf.save_lines(books.OWN, n, rows(studio))
    shelf.own_target(n, 7)
    return context(studio, book=books.OWN, chapter=n)


def test_fit_preview_apply_undo_and_stale_target(desk, studio, own):
    shelf = studio.workflow.shelf
    before = shelf.view(books.OWN, 1)[0]
    card = preview(desk, own, "fit_chapter_duration")
    assert "7 s" in card["title"] and len(card["details"]) == 4
    assert shelf.view(books.OWN, 1)[0] == before
    receipt = act(desk, card)
    after = shelf.view(books.OWN, 1)[0]
    assert all(x["speed"] == x["req"]["speed"] > 1 and not x["res"] for x in after)
    act(desk, receipt, undo=True)
    assert shelf.view(books.OWN, 1)[0] == before
    stale = preview(desk, own, "fit_chapter_duration")
    shelf.own_target(1, 30)
    act(desk, stale, status=409)
    assert "0.5" in preview(desk, own, "fit_chapter_duration")["warning"]
    assert "fit_chapter_duration" not in actions(desk, dict(own, line=1))
    studio.workflow.engine.speech.facts = lambda: {"speed": False}
    preview(desk, own, "fit_chapter_duration", status=409)


def test_open_linked_timeline_requires_consent(desk, studio, book):
    card = preview(desk, book, "open_chapter_timeline")
    assert "project" not in card
    current = studio.workflow.shelf.chapters.find(book["book"], 1)
    reply = act(desk, card)
    assert reply["refresh"] == "project" and reply["project"] == current.id
    assert desk.store.load(current.id).tracks[0].extra[LOCKED]


def test_scene_copy_preview_scoped_save_and_undo(desk, studio, book):
    source = studio.workflow.shelf.chapters.find(book["book"], 1)
    ids = {p.id for p in desk.store.list()}
    ctx = dict(book, startLine=2, endLine=4)
    preview(desk, ctx, "copy_scene", first=1, last=2, status=409)
    card = preview(desk, ctx, "copy_scene", spatial=True)
    assert desk.client.get(card["audio"][0]["url"]).content.startswith(b"RIFF")
    assert ids == {p.id for p in desk.store.list()}
    saved = act(desk, card)
    copy, = [p for p in desk.store.list() if p.id not in ids]
    assert len(copy.clips) == 3 and copy.clip("c1").pan and copy.clip("c1").take == source.clip("c2").take
    assert not copy.extra["training_allowed"] and desk.store.load(source.id) == source
    act(desk, saved, undo=True)
    assert not desk.store.exists(copy.id) and desk.store.load(source.id) == source


def test_changed_excerpt_and_copy(desk, studio, book):
    card = preview(desk, book, "copy_scene", first=1, last=3)
    shelf = studio.workflow.shelf
    shelf.update(book["book"], title="New book title")
    act(desk, card, status=409)
    saved = act(desk, preview(desk, book, "copy_scene", first=1, last=3))
    copy, = [p for p in desk.store.list() if p.kind == "drama"]
    copy.name = "Edited"
    desk.store.save(copy)
    act(desk, saved, undo=True, status=409)
    assert desk.store.load(copy.id).name == "Edited"
    with studio.workflow.engine.lock:
        preview(desk, book, "copy_scene", status=409)


@pytest.fixture
def scene(tmp_path, desk):
    store = desk.store
    p = store.create("School reunion")
    _, track = store.add_track(p.id, "Spoken words", "dialogue", "flow")
    for row in dialogue(tmp_path):
        key = store.artifacts.put(row["audio"])
        store.add_clip(p.id, track.id, takes=[key], kind="speech", name=row["id"], gap_s=.15,
                       payload=dict(text=row["text"], speaker="Narrator" if row["role"] == "N" else "Guest"))
    return dict(project=p.id, workspace="timeline")


def test_score_scope_protection_and_unknown_arguments(desk, scene):
    assert "score_scene" in actions(desk, scene)
    assert "score_scene" not in actions(desk, scene, external=True)
    assert "score_scene" not in actions(desk, dict(scene, clip="c1"))
    preview(desk, scene, "score_scene", effect="bell", status=422)
    preview(desk, scene, "score_scene", music_break_line=8, status=409)
    _, bed = desk.store.add_track(scene["project"], "Under dialogue", "music")
    p = desk.store.load(scene["project"])
    desk.store.add_clip(p.id, bed.id, takes=[p.clip("c1").take])
    preview(desk, scene, "score_scene", status=409)
    assert "Mute 1" in preview(desk, scene, "score_scene", mute_existing=True)["details"][0]
    p = desk.store.load(p.id)
    p.clip("c1").extra[LOCKED] = True
    desk.store.save(p)
    assert "score_scene" not in actions(desk, scene)
    post(desk, "preview", scene, 422, steps=[dict(op="score_scene", mute_existing=True)])


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="mix verification needs ffmpeg")
def test_scoring_actual_dsp_preview_apply_and_undo(desk, scene):
    before = desk.store.load(scene["project"]).to_dict()
    # Studio reads no sound from the words: the editor names the cue and its line.
    card = preview(desk, scene, "score_scene", setting="bridge", mood="mystery", music_break_line=4,
                   effect="bell", effect_line=1)
    proposed = act(desk, card)
    original, scored = [desk.client.get(x["url"]).content for x in proposed["audio"]]
    assert original.startswith(b"RIFF") and scored.startswith(b"RIFF") and original != scored
    assert desk.store.load(scene["project"]).to_dict() == before
    assert "bell" in str(proposed["details"]) and proposed["auditionRequired"] == 2
    receipt = act(desk, proposed)
    assert receipt["refresh"] == "project"
    assert len(desk.store.load(scene["project"]).tracks) > 1
    act(desk, receipt, undo=True)
    assert dict(desk.store.load(scene["project"]).to_dict(), updated=before["updated"]) == before


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="mix verification needs ffmpeg")
@pytest.mark.parametrize("undo", [False, True])
def test_score_preserves_changes_made_after_audition_or_apply(desk, scene, undo):
    proposal = act(desk, preview(desk, scene, "score_scene", mood="mystery"))
    if undo:
        proposal = act(desk, proposal)
    p = desk.store.load(scene["project"])
    p.clip("c1").extra["approved"] = True
    desk.store.save(p)
    before = desk.store.load(p.id).to_dict()
    act(desk, proposal, undo=undo, status=409)
    assert desk.store.load(p.id).to_dict() == before


def test_local_score_limits_the_model_to_requested_fields(desk, scene, local):
    queue, log = local
    body = dict(context=scene, message="配一段悲伤的音乐，保留对白音量。")
    choose = ["plan", "plan", {"steps": ["score_scene"]}, {"fields": ["mood"]}]
    queue.extend([*choose, {"mood": "grief"}, {"decision": "keep"}])
    card = desk.client.post("/api/assistant", json=body).json()
    assert card["action"] == "score_scene" and card["token"], (card, [key for key, _ in log])
    assert "grief" in card["detail"] and not card.get("details")
    queue.extend([*choose, {"mood": "grief", "balance": True}])
    rejected = desk.client.post("/api/assistant", json=body).json()
    assert rejected["action"] == "clarify" and "token" not in rejected


def test_missing_review_blocks_apply(desk, scene, monkeypatch):
    monkeypatch.setattr(cinematic_session, "_blocked", lambda *args: "missing")
    result = act(desk, preview(desk, scene, "score_scene", mood="grief"))
    assert len(result["audio"]) == 2 and "missing" in result["warning"] and "token" not in result
