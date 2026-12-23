"""The Models sheet and the assistant operate on the same workspace preferences."""
import os
import threading

import pytest

from kakapo import settings
from kakapo.studio.generation_settings import set_preferences
from tests.test_action_registry import actions, post
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import rows
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_conversation import act, stamp
from tests.test_conversation import desk as desk

GLOBAL = dict(workspace="studio")


@pytest.fixture
def engine(studio, monkeypatch):
    for key in ("DIRECTION", "BATCH", "REF_CLIPS", "IDLE_UNLOAD_S"):
        # Register even an absent key with monkeypatch for restoration.
        monkeypatch.setenv("KAKAPO_" + key, "")
        monkeypatch.delenv("KAKAPO_" + key)
    e = studio.workflow.engine
    e.version = "test_speech"
    e.lock = threading.Lock()
    e.direction, e.idle_unload_s, e.ref_clips, e.batch = .8, 1800., 3, None
    e.speech.facts = lambda: {"refs": 3, "batch": {"default": 4, "choices": [1, 2, 4]}}
    return e


def preview(desk, status=200, **values):
    return post(desk, "preview", GLOBAL, status, steps=[dict(op="generation_settings", **values)])


def test_limited_to_global_studio_and_controls_follow_the_model(desk, engine, studio):
    menu = actions(desk, GLOBAL)
    fields = menu["generation_settings"]["parameters"]["properties"]
    assert fields["batch"]["enum"] == [1, 2, 4] and fields["ref_clips"]["maximum"] == 3
    assert fields["direction"]["maximum"] == 1 and fields["idle_unload_s"]["maximum"] == 86400
    for ctx in (studio.context, dict(workspace="timeline", project=desk.p.id, clip="c1"),
                dict(workspace="studio", dirty=True), dict(workspace="voices"), dict(workspace="studio", voice="Host")):
        assert "generation_settings" not in actions(desk, ctx)
    assert "generation_settings" not in actions(desk, GLOBAL, external=True)
    post(desk, "preview", GLOBAL, 403, external=True, message="Global batch of two", steps=[dict(op="generation_settings", batch=2)])
    engine.speech.facts = lambda: {"refs": 1}
    exposed = actions(desk, GLOBAL)["generation_settings"]["parameters"]["properties"]
    assert set(exposed) == {"direction", "idle_unload_s"}
    preview(desk, 422, batch=1)
    preview(desk, 422, ref_clips=1)


def test_inspection_is_read_only_and_does_not_expose_the_settings_file(desk, engine):
    prefs = settings.WorkspaceSettings(engine.root)
    prefs.update(llm_path="unrelated-model", consent="private")
    card = post(desk, "preview", dict(GLOBAL, lang="zh"), steps=[dict(op="list_generation_settings")])
    assert len(card["details"]) == 4 and "每批行数 · 4" in card["details"]
    assert "token" not in card and "private" not in str(card) and "unrelated-model" not in str(card)
    assert prefs.read() == dict(llm_path="unrelated-model", consent="private")


def test_preview_apply_undo_restore_engine_environment_saved_overrides_and_takes(desk, studio, engine, monkeypatch):
    prefs = settings.WorkspaceSettings(engine.root)
    prefs.update(direction=.6, speech=engine.version, drama_batch=4, ref_clips=3)
    monkeypatch.setenv("KAKAPO_DIRECTION", "0.800")
    initial = prefs.read()
    takes = rows(studio)
    project = stamp(desk)
    card = preview(desk, direction=.346, batch=2, ref_clips=1, idle_unload_s=0)
    assert prefs.read() == initial and engine.direction == .8 and engine.batch is None
    assert "Direction strength · 80% → 35%" in card["details"]
    assert "Lines per batch · 4 → 2" in card["details"]
    assert "Studio" in card["confirm"] and "Never" in str(card["details"])
    result = act(desk, card)
    assert result["refresh"] == "generation" and result["details"] == card["details"]
    assert (engine.direction, engine.batch, engine.ref_clips, engine.idle_unload_s) == (.35, 2, 1, 0.)
    assert prefs.read() == dict(initial, direction=.35, batch=2, ref_clips=1, idle_unload_s=0.)
    assert os.environ["KAKAPO_BATCH"] == "2" and os.environ["KAKAPO_DIRECTION"] == "0.35"
    prefs.update(unrelated="new")
    undone = act(desk, result, undo=True)
    assert undone["refresh"] == "generation"
    assert prefs.read() == dict(initial, unrelated="new")
    assert (engine.direction, engine.batch, engine.ref_clips, engine.idle_unload_s) == (.8, None, 3, 1800.)
    assert os.environ["KAKAPO_DIRECTION"] == "0.800"
    assert all("KAKAPO_" + k not in os.environ for k in ("REF_CLIPS", "BATCH", "IDLE_UNLOAD_S"))
    assert rows(studio) == takes and stamp(desk) == project


def test_model_plan_previews_the_same_changes_and_waits_for_approval(desk, engine, model):
    queue, log = model
    queue.append(plan(dict(op="generation_settings", batch=2)))
    response = desk.client.post("/api/assistant", json=dict(context=dict(GLOBAL, lang="zh"), message="将工作室全局语音生成批次改为每次两行"))
    assert response.status_code == 200, response.text
    assert "generation_settings" in str(log)
    draft = response.json()
    assert "每批行数 · 4 → 2" in draft["details"] and engine.batch is None
    done = act(desk, draft)
    assert engine.batch == 2
    act(desk, done, undo=True)
    assert engine.batch is None


def test_invalid_and_unsupported_values_fail_as_a_unit(desk, engine):
    for bad in [dict(direction=1.2), dict(batch=True), dict(batch=3), dict(ref_clips=4), dict(idle_unload_s=12),
                dict(idle_unload_s=86401), dict(speech="something"), dict(consent=True), dict(llm_path="something")]:
        preview(desk, 422, **dict({"direction": .5}, **bad))
    preview(desk, 409, direction=.801, batch=4)
    preview(desk, 409)
    assert engine.direction == .8 and settings.WorkspaceSettings(engine.root).read() == {}


def test_unrequested_and_unchanged_preferences_are_not_reverted(desk, engine):
    card = preview(desk, direction=.8, batch=2)
    assert len(card["details"]) == 1
    set_preferences(engine, direction=.25)
    result = act(desk, card)
    act(desk, result, undo=True)
    assert engine.direction == .25
    assert settings.WorkspaceSettings(engine.root).read() == {"direction": .25}


@pytest.mark.parametrize("changed", ["busy", "model", "saved", "manual", "manifest", "environment"])
def test_stale_preview_cannot_apply(desk, engine, changed, monkeypatch):
    prefs = settings.WorkspaceSettings(engine.root)
    draft = preview(desk, batch=2, ref_clips=1)
    if changed == "model":
        engine.version = "new-speech"
    elif changed == "saved":
        prefs.update(ref_clips=2)
    elif changed == "manual":
        set_preferences(engine, ref_clips=2)
    elif changed == "manifest":
        engine.speech.facts = lambda: {"refs": 2}
    elif changed == "busy":
        engine.lock.acquire()
    else:
        monkeypatch.setenv("KAKAPO_BATCH", "1")
    saved = prefs.read()
    act(desk, draft, status=409)
    assert prefs.read() == saved and engine.batch is None


def test_a_manual_change_blocks_undo(desk, engine):
    applied = act(desk, preview(desk, idle_unload_s=600))
    set_preferences(engine, idle_unload_s=900)
    act(desk, applied, undo=True, status=409)
    assert engine.idle_unload_s == 900 and os.environ["KAKAPO_IDLE_UNLOAD_S"] == "900.0"


def test_failed_save_restores_live_settings(desk, engine, monkeypatch):
    def fail(*args):
        raise OSError("simulated storage failure")

    monkeypatch.setattr(settings, "write_json", fail)
    card = preview(desk, direction=.4, ref_clips=1)
    act(desk, card, status=409)
    assert engine.direction == .8 and engine.ref_clips == 3 and not engine.lock.locked()
    assert "KAKAPO_DIRECTION" not in os.environ and "KAKAPO_REF_CLIPS" not in os.environ
