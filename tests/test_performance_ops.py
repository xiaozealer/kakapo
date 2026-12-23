"""Run typed direction proposals against real disposable chapter state."""
from types import SimpleNamespace

import pytest

from kakapo import book_memory, books
from kakapo.studio.conversation import performance_ops
from kakapo.studio.conversation.planning import Planner
from tests.chapter_fixture import make_studio, rows
from tests.test_action_registry import actions, post
from tests.test_conversation import act
from tests.test_conversation import desk as desk


@pytest.fixture
def studio(tmp_path):
    studio = make_studio(tmp_path)
    engine = studio.workflow.engine
    engine.speech.facts = lambda: dict(mix=True, speed=True, pitch=True, volume=True, hold=True,
                                       delivery=True, refs=2)
    for n in (1, 2):
        (tmp_path / f"ref{n}.wav").write_bytes((engine.cache / f"sp_sample_1_{n}.wav").read_bytes())
    engine.bank["Host"] = [dict(id="a", audio="ref1.wav"), dict(id="b", audio="ref2.wav")]
    return studio


def prepare(studio, op="set_performance", message="", typed=False, **kwargs):
    chat = SimpleNamespace(studio=studio, message=message, form=typed, previous={}, ctx=dict(studio.context, enhance="auto"))
    planner = Planner(performance_ops.catalog(chat))
    return planner.prepare(chat, planner.validate(dict(steps=[dict(op=op, **kwargs)])))


def test_apply_mixed_performance_does_not_affect_other_takes(studio):
    old = rows(studio)
    preview = prepare(studio, mood="melancholic", mood2="fearful", mood_mix=.25, mood_strength=.7,
                      speed=1.12, pitch=-3, hold=1.5, volume=-3)
    assert old == rows(studio) and "melancholic" in str(preview["details"])
    apply = preview["execute"]()
    after = rows(studio)
    assert old[0] == after[0] and old[2:] == after[2:]
    changed = after[1]
    assert changed["res"] is None and changed["key"] == books.line_key(changed["req"])
    assert changed["mix"] == changed["req"]["mood_mix"] == .25
    assert changed["mstr"] == changed["req"]["mood_strength"] == .7
    assert changed["speed"] == changed["req"]["speed"] == 1.12
    assert "fearful" in str(prepare(studio, "inspect_performance")["details"])
    apply["undo"]()
    assert old == rows(studio)


@pytest.mark.parametrize("settings", [
    {"speed": 3}, {"pitch": -41}, {"volume": -13}, {"hold": 5}, {"mood2": "sad"},
    {"mood": "sad", "mood2": "sad"}, {"mood_mix": .4}, {"mood": "angry", "delivery_reference": 1},
    {"delivery_strength": .8}, {"reference": 3}, {"reference": 0}, {"ref_id": "b"},
    {"sound": "sigh"}, {"reset": True, "speed": 1.2}, {"speaker": "Teo", "hold": 1.5},
])
def test_refuse_unsupported_fields_scope_and_conflicting_settings(studio, settings):
    old = rows(studio)
    with pytest.raises(ValueError):
        prepare(studio, **settings)
    assert rows(studio) == old


def test_reference_uses_only_this_voice_and_requires_unchanged_inputs(studio):
    before = rows(studio)
    preview = prepare(studio, reference=2, delivery_reference=1, delivery_strength=.47)
    result = preview["execute"]()
    line = rows(studio)[1]
    assert line["req"]["ref_id"] == line["ref_id"] == "b"
    assert line["req"]["delivery_id"] == line["delivery_id"] == "a"
    assert line["dstr"] == line["req"]["delivery_strength"] == .47
    result["undo"]()
    assert rows(studio) == before
    preview = prepare(studio, reference=2)
    engine = studio.workflow.engine
    (engine.root / engine.bank["Host"][1]["audio"]).write_bytes(b"new take")
    with pytest.raises(ValueError, match="changed"):
        preview["execute"]()
    assert rows(studio) == before


def test_plugin_schemas_change_with_capabilities(studio):
    engine = studio.workflow.engine
    engine.speech.facts = lambda: dict(words=True, sounds=["sigh", "unknown"])
    for bad in [dict(sound="unknown"), dict(mood2="sad"), dict(speed=1.15), dict(reference=1)]:
        with pytest.raises(ValueError):
            prepare(studio, **bad)
    before = rows(studio)
    changed = prepare(studio, sound="sigh")["execute"]()
    line = rows(studio)[1]
    assert line["sound"] == line["req"]["sound"] == "sigh"
    changed["undo"]()
    proposal = prepare(studio, sound="sigh")
    engine.speech.facts = lambda: dict(speed=True)
    with pytest.raises(ValueError, match="changed"):
        proposal["execute"]()
    assert rows(studio) == before


def test_character_note_and_later_conflict(studio):
    shelf = studio.workflow.shelf
    bid = studio.context["book"]
    old = shelf.get(bid)
    step = dict(op="remember_direction_note", kind="pronunciation", subject="隼", note="读作 sǔn")
    preview = prepare(studio, **step)
    assert shelf.get(bid) == old
    applied = preview["execute"]()
    assert "sǔn" in str(prepare(studio, "read_direction_notes")["details"])
    assert book_memory.recall(shelf.get(bid), 2, rows(studio, 2))[0]["speaker"] == "Nia"
    applied["undo"]()
    assert old == shelf.get(bid)
    saved = prepare(studio, **step, typed=True)["execute"]()
    edited = dict(shelf.get(bid), title="Renamed")
    shelf.save(edited)
    with pytest.raises(ValueError, match="changed"):
        saved["undo"]()
    assert shelf.get(bid) == edited


def test_protected_or_stale_lines_are_never_changed(studio):
    proposal = prepare(studio, hold=2)
    lines = rows(studio)
    lines[1]["approved"] = True
    studio.workflow.shelf.save_lines(studio.context["book"], 1, lines)
    with pytest.raises(ValueError, match="changed"):
        proposal["execute"]()
    with pytest.raises(ValueError, match="protected"):
        prepare(studio, hold=2)
    assert rows(studio) == lines


def test_full_editor_api_previews_and_restores_only_selected_take(desk, studio):
    ctx = dict(studio.context, lang="zh")
    original = rows(studio)
    menu = actions(desk, ctx)
    props = menu["set_performance"]["parameters"]["properties"]
    assert {"pitch", "volume", "hold", "mood", "mood2", "speed"} <= props.keys()
    assert "sound" not in props and "direction" not in props
    assert "remember_direction_note" not in actions(desk, dict(ctx, direct=True))
    step = dict(op="set_performance", mood="angry", pitch=7)
    card = post(desk, "preview", ctx, steps=[step])
    assert "token" in card and rows(studio) == original
    receipt = act(desk, card)
    after = rows(studio)
    assert after[1]["pitch"] == 7 and after[0] == original[0] and after[2:] == original[2:]
    act(desk, receipt, undo=True)
    assert rows(studio) == original


def test_combined_style_and_sound_then_reset_speed(studio):
    studio.workflow.engine.speech.facts = lambda: dict(speed=True, words=True, sounds=["sigh"])
    changed = prepare(studio, direction="轻柔而平静", sound="sigh", speed=1.2)["execute"]()
    line = rows(studio)[1]
    assert line["words"] == line["req"]["words"] == "轻柔而平静"
    assert line["sound"] == "sigh"
    prepare(studio, reset=True)["execute"]()
    assert rows(studio)[1]["req"]["speed"] == 1.
    with pytest.raises(ValueError, match="changed"):
        changed["undo"]()


def test_stop_inherited_note_preserves_earlier_chapters_and_restores_on_undo(studio):
    prepare(studio, "remember_direction_note", typed=True, note="Whisper quietly", kind="performance")["execute"]()
    with pytest.raises(ValueError):
        prepare(studio, "stop_direction_note", kind="performance")
    studio.context["chapter"] = 2
    card = prepare(studio, "stop_direction_note", kind="performance")
    assert "Whisper quietly" in str(card["details"])
    result = card["execute"]()
    assert not prepare(studio, "read_direction_notes")["details"]
    studio.context["chapter"] = 1
    assert "Whisper quietly" in str(prepare(studio, "read_direction_notes")["details"])
    result["undo"]()
    studio.context["chapter"] = 2
    assert "Whisper quietly" in str(prepare(studio, "read_direction_notes")["details"])


def test_style_words_do_not_imply_mood_support(studio):
    speech = studio.workflow.engine.speech
    speech.facts = lambda: dict(words=True, refs=1, presets=[])
    speech.find = lambda: SimpleNamespace(manifest=SimpleNamespace(
        serves=lambda op: op == "speak/1", op=lambda op: SimpleNamespace(voice=SimpleNamespace(modes=["preset"]),
                                                          direction={"mood": "none", "strength": "none"})))
    for bad in [dict(mood="angry"), dict(mood_strength=.7), dict(reference=1)]:
        with pytest.raises(ValueError):
            prepare(studio, **bad)
    assert "execute" in prepare(studio, direction="Quiet and calm")


def test_required_reference_transcript_is_not_silently_skipped(studio):
    engine = studio.workflow.engine
    engine.speech.find = lambda: SimpleNamespace(manifest=SimpleNamespace(
        serves=lambda op: op == "speak/1", op=lambda op: SimpleNamespace(
            voice=SimpleNamespace(modes=["clone"], needs_text=True), direction={})))
    with pytest.raises(ValueError, match="transcript"):
        prepare(studio, reference=1)
    engine.bank["Host"][0]["text"] = "What time is the train?"
    assert "execute" in prepare(studio, reference=1)
