"""kakapo/arena.py (the direction arena prototype), with no model: the scenes, the measures and the bootstrap on
made-up scores, the control's mood, and a whole run on stand-in workers (as tests/test_steps.py builds them)."""
import json
import os
import shutil
import sys
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from kakapo import arena
from kakapo.runtime import registry as rg
from kakapo.runtime.pool import Pool
from tests.helpers import WorkspaceCase

HERE = Path(__file__).resolve().parent


def tone(path, secs=2.0, sr=16000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"\x10\x00" * int(secs * sr))


# ---------------------------------------------------------------- scenes
def test_the_scenes_load_validate_and_spread_their_moods():
    scenes = arena.load_scenes()
    assert [s["lang"] for s in scenes] == ["en", "zh"]
    moods = {}
    for s in scenes:
        assert len(s["lines"]) == 12 and len(s["characters"]) == 3
        assert sum(bool(c.get("narrator")) for c in s["characters"].values()) == 1
        for ln in s["lines"]:
            moods[ln["mood"]] = moods.get(ln["mood"], 0) + 1
    assert set(moods) == set(arena.LABELS)
    assert max(moods.values()) - min(moods.values()) <= 1  # spread evenly over both scenes
    assert [len(s["lines"]) for s in arena.load_scenes(lines=3)] == [3, 3]


@pytest.mark.parametrize("change, said", [
    (lambda s: s["lines"][0].update(mood="melancholic"), "has mood"),
    (lambda s: s["lines"][0].update(who="nobody"), "not a character"),
    (lambda s: s["characters"]["mara"].update(narrator=True), "one of them the narrator"),
    (lambda s: s["characters"]["mara"].update(ref_text=""), "ref_text"),
    (lambda s: s["lines"][1].update(id="01"), "unique id"),
])
def test_a_wrong_scene_says_what_is_wrong(change, said):
    s = json.loads((arena.SCENES / "en_lighthouse.json").read_text(encoding="utf-8"))
    change(s)
    with pytest.raises(arena.SceneError, match=said):
        arena.validate(s)


def test_the_control_mood_is_never_the_target_nor_neutral_and_is_fixed():
    for s in arena.load_scenes():
        for ln in s["lines"]:
            w = arena.wrong_mood(s["id"], ln["id"], ln["mood"])
            assert w != ln["mood"] and w != "neutral" and w in arena.LABELS
            assert w == arena.wrong_mood(s["id"], ln["id"], ln["mood"])
    picked = {arena.wrong_mood("x", str(i), "happy") for i in range(60)}
    assert picked == set(arena.LABELS) - {"happy", "neutral"}  # every other mood comes up


# ---------------------------------------------------------------- what each plugin is sent
def fake_plugin(direction):
    op = SimpleNamespace(direction=direction)
    return SimpleNamespace(id="x.y", manifest=SimpleNamespace(op=lambda name: op))


def test_the_direction_follows_the_manifest():
    assert arena.direction(fake_plugin({"mood": "native"}), "fearful", "en", 0.8) == {"mood": {"primary": "fear", "secondary": None, "mix": 0.0}, "strength": 0.8}
    assert arena.direction(fake_plugin({"mood": "none", "style_text": "native"}), "sad", "zh", 0.8) == {"style_text": "悲伤", "strength": 0.8}
    assert arena.direction(fake_plugin({"mood": "none", "strength": "native"}), "sad", "en", 0.8) == {}
    assert arena.how_directed(fake_plugin({"strength": "native"})) == ""


# ---------------------------------------------------------------- the bootstrap and the measures
def test_the_bootstrap_brackets_the_mean_and_is_repeatable():
    assert arena.bootstrap([0.5] * 10, arena.mean) == {"value": 0.5, "lo": 0.5, "hi": 0.5, "n": 10}
    xs = [0.0] * 50 + [1.0] * 50
    b = arena.bootstrap(xs, arena.mean)
    assert b["value"] == 0.5 and 0.38 < b["lo"] < 0.45 and 0.55 < b["hi"] < 0.62  # about 0.5 +- 1.96 * 0.05
    assert b == arena.bootstrap(xs, arena.mean)
    assert arena.bootstrap([], arena.mean) is None


def test_spread_is_the_mean_per_character_standard_deviation():
    assert arena.spread([("a", 0.5), ("a", 0.7), ("b", 0.9), ("b", 0.9), ("c", 0.1)]) == pytest.approx(0.05)


def scores(**kw):
    s = {m: 0.0 for m in arena.LABELS}
    s.update(kw)
    s["neutral"] = round(1.0 - sum(v for k, v in s.items() if k != "neutral"), 6)
    return s


def made_up_rows(lift):
    """Ten lines of one model: the DIRECTED take's target mood `lift` above its PLAIN take, the wrong mood unchanged."""
    rows = []
    for i in range(10):
        mood = ["happy", "sad", "angry", "fearful", "disgusted", "surprised", "neutral", "happy", "sad", "angry"][i]
        wrong = arena.wrong_mood("s", str(i), mood)
        base = {"model": "m", "scene": "s", "line": str(i), "who": "ab"[i % 2], "mood": mood, "wrong": wrong, "text": "x", "lang": "en", "ok": True, "dur": 2.0, "path": f"takes/{i}.wav"}
        plain = scores(**({mood: 0.1} if mood != "neutral" else {}), **{wrong: 0.05})
        directed = scores(**({mood: 0.1 + lift} if mood != "neutral" else {}), **{wrong: 0.05})
        rows.append({**base, "mode": "plain", "emotion": plain, "cer": 0.0 if i < 8 else 0.5, "sim": 0.8})
        rows.append({**base, "mode": "directed", "emotion": directed, "cer": 0.1, "sim": 0.6 if i % 2 else 0.7})
    return rows


def test_the_measures_on_made_up_scores():
    meta = {"m": {"name": "M", "licence": "L", "takes_direction": True, "speed": {"compute_s": 10.0}}}
    (m,) = arena.measures(made_up_rows(0.3), meta)
    assert m["direction"]["value"] == pytest.approx(0.3) and m["direction"]["n"] == 9  # the neutral line is left out
    assert m["control"]["value"] == pytest.approx(0.0)
    assert m["gap"]["lo"] > 0 and m["critic_sees_direction"] is True
    assert m["words_right"]["value"] == pytest.approx((8 * 1.0 + 2 * 0.5) / 10)
    assert m["voice_mean"]["value"] == pytest.approx((5 * 0.75 + 5 * 0.7) / 10)
    assert m["voice_spread"]["value"] == pytest.approx(0.0)  # each character the same on every line
    assert m["speed"]["x_realtime"] == pytest.approx(40.0 / 10.0) and m["speed"]["failures"] == 0
    # a share of the directed takes: its interval is a share too
    assert 0.0 <= m["direction_top"]["value"] <= 1.0
    (flat,) = arena.measures(made_up_rows(0.0), meta)
    assert flat["direction"]["value"] == pytest.approx(0.0) and flat["critic_sees_direction"] is False


def test_a_model_that_takes_no_direction_has_no_direction_measures_and_failures_count_as_wrong_words():
    rows = [r for r in made_up_rows(0.3) if r["mode"] == "plain"]
    rows[0] = {**rows[0], "ok": False, "cer": None}
    (m,) = arena.measures(rows, {"m": {"name": "M", "licence": "L", "takes_direction": False, "speed": {}}})
    assert "direction" not in m and m["speed"]["failures"] == 1
    assert m["words_right"]["value"] == pytest.approx(7 / 10)


def test_the_listening_pairs_carry_the_critics_pick():
    rows = made_up_rows(0.3) + [dict(r, model="n") for r in made_up_rows(0.0)]
    pairs = arena.critic_pairs(rows)
    assert len(pairs) == 9 and all(p["mood"] != "neutral" for p in pairs)
    for p in pairs:
        better = "a" if p["a"]["model"] == "m" else "b"
        assert p["critic"] == better and {p["a"]["model"], p["b"]["model"]} == {"m", "n"}


def test_error_rate_by_language():
    assert arena.error_rate("It is a seal!", "it is a seal", "en") == 0.0
    assert arena.error_rate("seat", "eats", "en") == 0.5
    assert arena.error_rate("我爱北京", "爱北京我", "zh") == 0.5
    assert arena.error_rate("ab", "abcde", "en") == 1.5
    assert arena.error_rate("abcd", "abxd", "en") == 0.25
    assert arena.error_rate("你还知道回来？", "你还知道回来", "zh") == 0.0


# ---------------------------------------------------------------- a whole run on stand-in workers
class Run(WorkspaceCase):
    """test.tone (speak/1, takes no direction), test.moody (test.tone with a mood control), test.transcribe as the
    "asr" row and test.emotion as the "emotion" row, all in a "bundled" folder; the voice from a stand-in embed."""

    def setUp(self):
        super().setUp()
        root = Path(self.ws) / "bundled"
        shutil.copytree(HERE / "plugins" / "test.tone", root / "test.tone")
        shutil.copytree(HERE / "plugins" / "test.tone", root / "test.moody")
        for f in ("plugin.toml", "worker.py"):
            p = root / "test.moody" / f
            p.write_text(p.read_text().replace("test.tone", "test.moody").replace('strength = "native"', 'strength = "native"\nmood = "native"'))
        for name, row, src in (("test.transcribe", "asr", HERE / "plugins"), ("test.emotion", "emotion", HERE / "arena_plugins")):
            shutil.copytree(src / name, root / name)
            toml = root / name / "plugin.toml"
            toml.write_text(toml.read_text().replace("[[variant]]", f'[catalogue]\nid = "{row}"\n\n[[variant]]', 1))
        self.env = mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "mlx"})
        self.env.start()
        self.reg = rg.Registry(backend="mlx", bundled=root, installed=False)
        assert self.reg.problems == []
        self.pool = Pool(lambda plugin: sys.executable, workspace=self.ws, env=lambda: dict(os.environ), make_room=False)

    def tearDown(self):
        self.pool.stop_all()
        self.env.stop()
        super().tearDown()

    def test_a_run_writes_every_output_and_names_who_takes_no_direction(self):
        out = Path(self.ws) / "arena"
        embed = lambda paths, work: {p: [1.0, 0.0] if "refs" in p else [0.8, 0.6] for p in paths}  # noqa: E731
        board = arena.run(out, arena.load_scenes(lines=2), self.reg, self.pool, ready=lambda p: True, embed=embed,
                          say=lambda voice, text, f: tone(f), log=lambda *a: None)
        for f in ("scores.json", "leaderboard.json", "leaderboard.html", "listen.html"):
            assert (out / f).stat().st_size > 0, f
        takes = json.loads((out / "scores.json").read_text())["takes"]
        assert len(takes) == 2 * 2 * 2 + 2 * 2  # moody: 4 lines x 2 takes; tone: 4 lines, PLAIN only
        assert all((out / t["path"]).exists() and t["ok"] and t.get("heard") and t.get("emotion") and t["sim"] == 0.8 for t in takes)
        moody = [t for t in takes if t["model"] == "test.moody" and t["mode"] == "directed"]
        assert all(t["direction"]["mood"]["primary"] == arena.MOOD_NAMES.get(t["mood"], t["mood"]) and t["direction"]["strength"] == 0.8 for t in moody)
        assert all(t["direction"] == {} for t in takes if t["mode"] == "plain")
        by = {m["model"]: m for m in board["models"]}
        assert set(by) == {"test.tone", "test.moody"}
        assert by["test.tone"]["takes_direction"] is False and "direction" not in by["test.tone"]
        assert by["test.moody"]["direction"] is not None and by["test.moody"]["speed"]["x_realtime"] > 0
        page = (out / "leaderboard.html").read_text()
        assert "takes no direction" in page and "Test Tone" in page and "What this can claim" in page
        assert set(board["info"]["listeners"]) == {"words", "moods", "voice"}
        assert self.pool.clients == {}  # every worker was stopped after its part
        # the pages again from scores.json, as --pages does
        (out / "leaderboard.html").unlink()
        assert arena.main(["--out", str(out), "--pages"]) == 0 and (out / "leaderboard.html").exists()

    def test_a_plugin_that_is_not_ready_is_left_out_and_said(self):
        keep, left = arena.contestants(self.reg, ready=lambda p: p.id != "test.tone")
        assert [p.id for p in keep] == ["test.moody"] and left == [("test.tone", "not installed here")]
