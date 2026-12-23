"""The shared Director can return an emotional arc without prompting twice."""
import hashlib
import json
from types import SimpleNamespace

import numpy as np
import pytest

from kakapo import director_profile as profile
from kakapo.cinematic import palette, reading
from kakapo.cinematic.plan import ARCS, Line, plan


def _profile(tmp_path, data):
    for f in ("config.json", "tokenizer.json", "model.safetensors"):
        (tmp_path / f).write_text("pinned")
    (tmp_path / profile.MUSIC).write_bytes(data)
    info = dict(version=1, files=profile.fingerprint(tmp_path), tasks=dict(translate=True, music=hashlib.sha256(data).hexdigest()))
    (tmp_path / profile.PROFILE).write_text(json.dumps(info))
    return tmp_path


def _rows():
    return [Line(str(i + 1), role, text, i * 3.2, i * 3.2 + 3)
            for i, (role, text) in enumerate([("N", "The ribbon was blue."), ("A", "真的吗？"), ("B", "Yes.")])]


@pytest.mark.parametrize("changed", ["tokenizer.json", "config.json", "model.safetensors", "extra.safetensors", "chat_template.jinja"])
def test_renaming_is_safe_but_changing_a_model_disables_its_profile(tmp_path, changed):
    path = tmp_path / "model"
    path.mkdir()
    _profile(path, b"abc")
    path = path.rename(tmp_path / "renamed")
    assert profile.supports(path, "translate")
    assert profile.music(path) == b"abc"
    (path / changed).write_text("different")
    assert not profile.supports(path, "translate")
    assert profile.music(path) is None


def test_no_other_capabilities_enabled_by_untrusted_or_missing_entries(tmp_path):
    assert not profile.supports(None, "translate")
    assert not profile.supports(tmp_path, "translate")
    for value in ("", "[]", "{", "null", '{"tasks":"translate"}'):
        (tmp_path / profile.PROFILE).write_text(value)
        assert profile.music(tmp_path) is None
        assert not profile.supports(tmp_path, "translate")


def test_music_reads_line_and_emotion_positions_in_order():
    tokens, positions = palette.prepare(_rows(), lambda s: list(s))
    assert len(positions) == 6
    assert [tokens[i] for i in positions] == [".", ":", "？", ":", ".", ":"]
    assert "".join(tokens).count("The ribbon was blue.") == 2
    assert set(palette.LABELS) == set(ARCS) | {"ordinary"}


def test_optional_shared_weights_are_checked_before_any_inference(tmp_path):
    offset = np.zeros(len(palette.LABELS))
    offset[palette.LABELS.index("discovery")] = 1
    data = np.concatenate(([.2], offset, np.zeros(4), np.ones(4), np.zeros(4 * len(offset)))).astype("<f4").tobytes()
    folder = _profile(tmp_path, data)
    calls = []

    def features(prepare):
        _, positions = prepare(lambda s: list(s))
        calls.append(positions)
        return np.zeros((len(positions), 2))

    complete = SimpleNamespace(folder=folder, features=features)
    rows = _rows()
    assert palette.suggest(rows, complete) == ("discovery",) * 3
    (folder / profile.MUSIC).write_bytes(b"wrong")
    assert palette.suggest(rows, complete) is None and len(calls) == 1
    assert profile.supports(folder, "translate")
    assert palette.suggest(rows, lambda *args: None) is None
    assert palette.suggest(rows[:1], complete) is None
    with pytest.raises(ValueError):
        palette.classify(np.zeros((3, 6)), data)
    with pytest.raises(ValueError):
        palette.classify(np.zeros((3, 4)), data[:-1])


def test_steady_arc_does_not_dither_on_a_single_weak_reading():
    scores = np.zeros((4, len(palette.LABELS)))
    scores[:, 1] = 1
    scores[1, 2] = 1.1
    scores[-1, 2] = 2
    assert palette.decode(scores, .2) == ("mystery", "mystery", "mystery", "urgency")


def test_a_mixed_scene_can_have_an_unscored_intro_interlude_and_ending():
    rows = [Line(str(i), "A", "…", i * 3, (i + 1) * 3) for i in range(7)]
    changes = ("ordinary", "ordinary", "grief", "ordinary", "grief", "ordinary", "ordinary")
    result = reading.read(rows, palette=changes)
    assert result.automatic_music
    score = plan(result.lines, 21, result.mood, result.setting)
    assert [(m.mood, m.start_s, m.end_s) for m in score.music] == [
        ("grief", 6, pytest.approx(8.96)), ("grief", 12, pytest.approx(14.96))]
    assert all(b["muted"] == ["music"] for b in score.breaks)
    explicit = reading.read(rows, palette=changes, force_music=True)
    assert all(row.music_mood != "ordinary" for row in explicit.lines)


def test_inferred_musical_rests_defer_to_scene_silence_and_user_layer_directions():
    rows = [
        Line("a", "N", "The hall went silent.", 0, 3, silence=True),
        Line("b", "N", "雨过天晴。", 3, 6, muted=("effects",)),
        Line("c", "N", "…", 6, 9), Line("d", "A", "…", 9, 12)]
    result = reading.read(rows, palette=("ordinary", "ordinary", "release", "release"))
    score = plan(result.lines, 12, result.mood, result.setting)
    silent, typed = score.breaks
    assert silent["line"] == "a" and set(silent["muted"]) == {"ambience", "effects", "music"}
    # The editor rested only the effects here, so the palette's "ordinary" does not stop the music.
    assert typed["line"] == "b" and typed["muted"] == ["effects"]


def test_one_pass_replaces_only_the_stakes_and_music_prompts():
    asked = []

    def ask(prompt, schema, **kwargs):
        asked.append(set(schema["properties"]))
        return dict(cues={"1": {"sound": "none", "air": "normal"}}, location="room")

    response = reading.read(_rows(), ask, palette=("ordinary", "ordinary", "memory"))
    assert not response.automatic_music and not response.fallback
    assert asked == [{"cues", "location"}]
    asked.clear()
    response = reading.read(_rows(), ask, palette=("grief", "grief", "resolve"), layers=("music",))
    assert response.automatic_music and response.inferred and not response.fallback
    assert response.lines[2].music_mood == "resolve"
    assert asked == []
    rows = _rows()
    # A typed emotion is kept over the model's colors; delivery words are the model's to read.
    rows[-1] = Line("3", "B", "Yes.", 6.4, 9.4, emotion="release")
    response = reading.read(rows, ask, palette=("grief", "grief", "tension"), layers=("music",))
    assert response.lines[-1].music_mood == "release"
    assert asked == [{"delivery"}]
    asked.clear()
    reading.read(rows, ask, palette=("mystery",), layers=("music",))
    assert asked == [{"delivery"}, {"colors"}]
