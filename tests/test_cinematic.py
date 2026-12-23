"""Original mathematical takes. No model weights, microphone, downloads or borrowed sound."""

import json
import math
from dataclasses import replace

import numpy as np
import pytest
import soundfile as sf

from kakapo.cinematic import scene, score_scene
from kakapo.cinematic.dsp import RATE, frames
from kakapo.cinematic.foley import ambience, effect
from kakapo.cinematic.music import play
from kakapo.cinematic.plan import ACTIONS, ARCS, Line, Passage, Sound, Spot, plan
from kakapo.cinematic.render import audio_digest
from kakapo.project import archive, mixdown
from kakapo.project.artifacts import sha256_file
from kakapo.project.model import ProjectError
from kakapo.project.store import ProjectStore


def dialogue(tmp_path):
    takes = []
    for i, (role, text) in enumerate((
        ("N", "The station bell rang twice."),
        ("M", "Ed, do you remember who rang the bell?"),
        ("N", "Outside, a shoe caught on the step."),
        ("B", "It was me."),
        ("N", "She turned the page."),
        ("M", "The rest is up to us."),
    )):
        path = tmp_path / f"{i}.wav"
        t = np.arange(frames(1.45)) / RATE
        carrier = (340 + 45 * i) * t
        x = np.sin(2 * np.pi * carrier) * (1 - np.cos(2 * np.pi * t * 4)) * (.025 if i == 3 else .085)
        sf.write(path, x, RATE, subtype="PCM_16")
        takes.append(dict(role=role, text=text, audio=path, id=f"line{i}", sha256=sha256_file(path)))
    return takes


def heard(text, phrase, action, isolated=False, count=1):
    """The sound a model read in a line, grounded at the exact phrase."""
    at = text.index(phrase)
    return Sound(action, (at, at + len(phrase)), isolated, count)


def read_by_model(monkeypatch, takes, sounds):
    """score_scene takes no model: attach the sounds a model read (by take index) to the staged lines."""
    staged = scene.arrange

    def arrange(project, artifacts, lines, **options):
        lines = [replace(row, inferred_sound=heard(takes[i]["text"], *sounds[i])) if i in sounds else row
                 for i, row in enumerate(lines)]
        return staged(project, artifacts, lines, **options)

    monkeypatch.setattr(scene, "arrange", arrange)


def test_reversible_scene_with_real_stems_and_anchored_ring(tmp_path, monkeypatch):
    takes = dialogue(tmp_path)
    takes[0]["timings"] = [dict(text="rang", start=.33, end=.5)]
    read_by_model(monkeypatch, takes, {0: ("rang", "bell", False, 2), 4: ("turned", "paper")})
    takes[3]["intent"] = "whisper"
    takes[3]["silence"] = True
    out = tmp_path / "scene"
    result = score_scene(takes, out, title="A visitor", mood="revelation", chapter=8)
    assert result == json.loads((out / "report.json").read_text())
    assert not result["training_allowed"]
    assert len({part["mood"] for part in result["music"]}) >= 2
    assert [(x["line"], x["effect"]) for x in result["effects"]] == [("line0", "bell"), ("line4", "paper")]
    bell, _ = result["effects"]
    trigger = result["timeline"][0]["start_s"] + .33
    assert bell["source"] == "aligned" and bell["start_s"] == pytest.approx(trigger, abs=1 / RATE)
    # The first clear 160 ms breath in the repeat window starts when
    # the spoken line ends. The initial strike remains word-aligned.
    end = result["timeline"][0]["start_s"] + 1.45
    assert bell["hits_s"] == pytest.approx([trigger, end], abs=1 / RATE)
    assert result["review"]["contract"] == "review/1"
    assert result["review"]["evidence"]["breaks"][0]["clear"]
    assert result["review"]["uncertain"]["sync"] == "estimated_word_position"
    assert result["timeline"][1]["pan"] < 0 < result["timeline"][3]["pan"]
    dry, rate = sf.read(out / "standard.wav", dtype="float32")
    full, _ = sf.read(out / "cinematic.wav", dtype="float32")
    assert rate == RATE and full.shape == dry.shape
    assert np.isfinite(full).all() and np.max(abs(full)) <= mixdown.CEILING + 1e-6
    stems = {p.stem: sf.read(p, dtype="float32")[0] for p in (out / "stems").glob("*.wav")}
    assert set(stems) == {"dialogue", "music", "effects", "ambience"}
    np.testing.assert_allclose(sum(stems.values()), full, atol=1e-6)
    np.testing.assert_array_equal(stems["dialogue"], dry)
    assert not np.array_equal(full, dry)
    br, = result["breaks"]
    clip_range = slice(frames(br["start_s"]), frames(br["end_s"]))
    np.testing.assert_array_equal(full[clip_range], dry[clip_range])
    assert np.any(abs(full[clip_range]) > .01)
    store = ProjectStore(tmp_path / "import")
    p = store.load(archive.read(out / "scene.vsproj", store, store.artifacts))
    assert not p.remote and p.policy == "personal" and not p.extra["training_allowed"]
    assert audio_digest(mixdown.mix(p, store.artifacts).audio) == result["mix_digest"]
    for line, original in zip(result["timeline"], takes, strict=True):
        assert line["take"] == original["sha256"] == sha256_file(original["audio"]) == p.clip(line["clip"]).take
    dialogue_id = p.tracks[0].id
    store.change_track(p.id, dialogue_id, solo=True)
    np.testing.assert_allclose(mixdown.mix(store.load(p.id), store.artifacts).audio, dry, atol=2e-7)
    store.change_track(p.id, dialogue_id, solo=False)
    assert audio_digest(mixdown.mix(store.load(p.id), store.artifacts).audio) == result["mix_digest"]
    store.move_clip(p.id, result["timeline"][0]["clip"], start_s=0)
    assert store.times(store.load(p.id))[bell["clip"]][0] == pytest.approx(.33, abs=1 / RATE)


def test_dry_reveal_then_rain_only_preserves_every_spoken_frame(tmp_path, monkeypatch):
    takes = dialogue(tmp_path)
    takes[3].update(text="They found the original.", silence=True)
    takes[4]["text"] = "All they could hear was the rain."
    read_by_model(monkeypatch, takes, {4: ("the rain", "rain", True)})
    out = tmp_path / "rain"
    report = score_scene(takes, out, title="At the window", mood="revelation", setting="office")
    reveal, weather = report["breaks"]
    assert weather["ambience"] == "rain" and report["rain"]
    assert all(x["clear"] for x in report["review"]["evidence"]["breaks"])
    stems = {p.stem: sf.read(p, dtype="float32")[0] for p in (out / "stems").glob("*.wav")}
    dry, _ = sf.read(out / "standard.wav", dtype="float32")
    full, _ = sf.read(out / "cinematic.wav", dtype="float32")
    np.testing.assert_array_equal(stems["dialogue"], dry)
    begin = frames(reveal["start_s"])
    end = frames(reveal["end_s"])
    resume = frames(weather["end_s"])
    np.testing.assert_array_equal(full[begin:end], dry[begin:end])
    assert not np.any(stems["music"][begin:resume])
    assert not np.any(stems["effects"][begin:resume])
    assert np.any(stems["ambience"][end:resume])
    assert np.any(stems["music"][resume:])
    np.testing.assert_allclose(full[end:resume], (dry + stems["ambience"])[end:resume], atol=1e-6)


def test_without_a_cue_or_a_model_reading_the_words_make_no_sound():
    lines = [
        Line("a", "M", "The door opened.", 0, 1, inferred_sound=heard("The door opened.", "opened", "door")),
        Line("b", "N", "The bell rang.", 2, 3),
        Line("c", "N", "钟响了两声。", 4, 5),
        Line("d", "N", "Rain hammered the roof.", 6, 7),
        Line("e", "N", "The bell rang.", 8, 9, cue=[], inferred_sound=heard("The bell rang.", "rang", "bell")),
    ]
    score = plan(lines, 10, "mystery", "office")
    assert not score.effects and not score.rain and not score.breaks


def test_translation_and_local_estimates():
    score = plan([
        Line("a", "N", "林乔敲了两下钟。", 2, 5, timings=({"text": "敲", "start": 1, "end": 1.26},),
             inferred_sound=heard("林乔敲了两下钟。", "敲", "bell")),
        # A second reading of the same prop within a few seconds stays sparse.
        Line("b", "N", "站钟又响了。", 5, 6, inferred_sound=heard("站钟又响了。", "响", "bell")),
        Line("c", "B", "他们把门锁上了。", 6, 7, silence=True),
        Line("d", "N", "随后，雾里传回来一声汽笛。", 8, 10, timings=({"text": "汽笛", "start": 3},),
             inferred_sound=heard("随后，雾里传回来一声汽笛。", "汽笛", "whistle")),
    ], 11, "revelation", "station")
    assert [(x.line, x.source) for x in score.effects] == [("a", "aligned"), ("d", "estimated")]
    assert score.effects[0].at_s == 3
    assert len(score.breaks) == 1 and score.breaks[0]["line"] == "c"
    assert all(m.end_s < 6 or m.start_s > 7 for m in score.music)


def test_ambiguous_repeat_requires_complete_word_order():
    text = "她敲了两下钟，还想再敲。"
    words = tuple(dict(text=c, start=i / 5) for i, c in enumerate("她敲了两下钟还想再敲"))
    sound = heard(text, "敲", "bell")
    exact = Line("a", "N", text, .4, 3.2, timings=words, inferred_sound=sound)
    cue, = plan([exact], 4, "resolve", "platform").effects
    assert cue.source == "aligned" and cue.at_s == pytest.approx(.6)
    for times in (words[1:3], words[::-1], (words[-1],), (dict(text="敲", start=float("nan")),)):
        partial = Line("a", "N", text, .4, 3.2, timings=times, inferred_sound=sound)
        cue, = plan([partial], 4, "resolve", "platform").effects
        assert cue.source == "estimated"


def test_music_waits_for_a_signal_after_silence():
    clear = Line("r", "N", "只听得见河水。", 4, 6, silence=True)
    reply = Line("s", "N", "传来一声汽笛。", 7, 10, cue="whistle")
    score = plan([Line("a", "N", "到河边了。", .2, 3), clear, reply, Line("b", "M", "看到了！", 10.5, 14)],
                 15, "resolve", "bridge")
    assert len(score.music) == 2
    assert score.music[0].end_s < clear.start_s and score.music[1].start_s >= reply.end_s


@pytest.mark.parametrize(("cue", "text", "token"), [
    ("keys", "一把小钥匙碰到硬币。", "碰"),
    ("keys", "她把钥匙轻轻推过柜台。", "推"),
    ("clock", "传来滴答声。", "滴"),
    ("paper", "她把文件翻了过来。", "翻"),
])
def test_mandarin_cue_on_the_action(cue, text, token):
    words = tuple(dict(text=c, start=i / 5) for i, c in enumerate(text))
    source = Line("a", "N", text, .4, 4, timings=words, inferred_sound=heard(text, token, cue))
    marker, = plan([source], 5, "resolve", "station").effects
    assert marker.source == "aligned" and marker.at_s == pytest.approx(.4 + text.index(token) / 5)
    # A manual cue has no phrase to follow, so it sits on the line.
    manual, = plan([replace(source, cue=cue, inferred_sound=None)], 5, "resolve", "station").effects
    assert manual.source == "line" and manual.at_s == pytest.approx(.4 + .34 * 3.6)


@pytest.mark.parametrize("cue", ACTIONS)
def test_each_effect_has_finite_audible_samples(cue):
    line = Line("a", "N", "Two rings.", .45, 3.62)
    audio, _ = effect(Spot(cue, .55, "a", "line"), line, seed=1023)
    assert audio.shape[1] == 2 and np.isfinite(audio).all()
    assert .001 < np.max(abs(audio)) < .8
    assert abs(audio[[0, -1]]).max() < 1e-6


@pytest.mark.parametrize(("kind", "text", "phrase", "count"), [
    ("knock", "At gate 6, the clerk knocked once on the window.", "knocked", 1),
    ("knock", "Three quick knocks came from the door.", "knocks", 3),
    ("knock", "清洁工敲了四下门。", "敲了四下", 4),
    ("bell", "A single bell rang three times.", "rang", 3),
    ("bell", "钟响了两声。", "响了两声", 2),
])
def test_impulses_follow_the_strikes_the_model_counted(kind, text, phrase, count):
    line = Line("x", "N", text, 0, 5, inferred_sound=heard(text, phrase, kind, count=count))
    event, = plan([line], 6, "discovery", "room").effects
    assert event.effect == kind
    audio, times = effect(event, line, seed=17)
    assert len(times) == count
    assert all(np.max(abs(audio[frames(t):frames(t + .05)])) > .001 for t in times)
    # A manual cue strikes once; a count read for another sound does not carry over.
    for other in (replace(line, cue=kind, inferred_sound=None),
                  replace(line, cue=kind, inferred_sound=heard(text, phrase, "door", count=count))):
        assert len(effect(event, other, seed=17)[1]) == 1


@pytest.mark.parametrize(("text", "phrase", "seed", "hits"), [
    ("The harbor bell rang once.", "rang", 224, [0.]),
    ("塔楼里的铜钟响了两声。", "响了两声", 4021, [0., .9]),
    ("The bell rang three times.", "rang", 130, [0., .62, 1.24]),
])
def test_bell_keeps_a_metallic_ring_between_distinct_strikes(text, phrase, seed, hits):
    line = Line("x", "N", text, 0, 5, inferred_sound=heard(text, phrase, "bell", count=len(hits)))
    spot = Spot("bell", 0, "x", "aligned")
    speech = np.full((frames(1.4), 2), .1, np.float32)
    speech[frames(.9):] = 0
    audio, times = effect(spot, line, seed=seed, dialogue=speech)
    assert times == hits and audio.shape == (frames(2.65 + hits[-1]), 2)
    assert np.max(abs(audio)) <= 10 ** (-12.4 / 20) + 1e-6
    np.testing.assert_array_equal(audio, effect(spot, line, seed=seed, dialogue=speech)[0])
    # A pluck loses nearly all of its upper partials before the next strike.
    ring = audio[frames(.33):frames(.58)]
    power = abs(np.fft.rfft(ring * np.hanning(len(ring))[:, None], axis=0)) ** 2
    hz = np.fft.rfftfreq(len(ring), 1 / RATE)
    assert power[(hz >= 1250) & (hz <= 7000)].sum() > .05 * power.sum()
    for at in hits[1:]:
        attack = audio[frames(at):frames(at + .02)]
        before = audio[frames(at - .05):frames(at)]
        assert np.mean(attack ** 2) > 4 * np.mean(before ** 2)


@pytest.mark.parametrize("setting", ["station", "bridge", "room", "outdoors"])
def test_one_exposed_sound_does_not_change_the_rest_of_the_scene(setting):
    def bed(text, phrase=None, action=None, role="N"):
        sound = heard(text, phrase, action, isolated=True) if phrase else None
        event = plan([Line("x", role, text, 2, 4, inferred_sound=sound)], 6, "revelation", setting)
        return ambience(event, frames(6), seed=42)

    base = bed("It was nearly noon.")
    rain = bed("They heard only the rain.", "the rain", "rain")
    water = bed("现在只能听到溪水。", "溪水", "water")
    for wet in (rain, water):
        np.testing.assert_array_equal(base[:RATE], wet[:RATE])
        np.testing.assert_array_equal(base[-RATE:], wet[-RATE:])
        assert not np.array_equal(base[2*RATE:4*RATE], wet[2*RATE:4*RATE])
    assert not np.array_equal(rain[2*RATE:4*RATE], water[2*RATE:4*RATE])
    np.testing.assert_array_equal(bed("They heard only the rain.", "the rain", "rain", role="B"), base)


def test_distinct_cues_render_at_variable_speech_lengths():
    colors = set()
    for mood in ARCS:
        data = play(Passage(mood, .123, 3.003, "a", 1), 1)
        assert data.shape == (frames(3.003) - frames(.123), 2)
        assert np.isfinite(data).all() and np.max(abs(data)) > .005
        colors.add(audio_digest(data))
    assert len(colors) == len(ARCS)


@pytest.mark.parametrize("patch", [
    {"pan": math.inf}, {"pan": True}, {"pause_s": math.nan}, {"role": "somebody"}, {"id": "line5"},
    {"sha256": "a" * 64}, {"cue": "../door"}, {"cue": ["bell"] * 5}, {"ref_sha256": "missing"},
])
def test_rejects_stale_or_invalid_inputs_without_partial_exports(tmp_path, patch):
    sample = dialogue(tmp_path)
    sample[1].update(patch)
    folder = tmp_path / "scene"
    with pytest.raises(ProjectError):
        score_scene(sample, folder, title="Invalid")
    assert not folder.exists()
    folder.mkdir()
    (folder / "existing").write_text("saved")
    with pytest.raises(FileExistsError):
        score_scene(sample, folder, title="Invalid")
    assert (folder / "existing").read_text() == "saved"


def test_isolated_gesture_keeps_its_own_sound_but_loses_the_previous_tail(tmp_path, monkeypatch):
    from scripts.director.scene_score_check import verify

    takes = dialogue(tmp_path)
    takes[1].update(cue="thunder")
    takes[2].update(text="Only a ticking clock could be heard.", timings=[dict(text="ticking", start=.52)])
    takes[4].update(muted=["effects"])
    read_by_model(monkeypatch, takes, {2: ("ticking", "clock", True)})
    out = tmp_path / "isolated"
    report = score_scene(takes, out, title="Second count", mood="tension")
    solo, quiet = report["breaks"]
    assert solo["effect"] == "clock" and quiet["muted"] == ["effects"]
    assert len(report["review"]["evidence"]["breaks"]) == 1
    clock, = [e for e in report["effects"] if e["effect"] == "clock"]
    assert clock["source"] == "aligned"
    start = frames(report["timeline"][2]["start_s"])
    end = frames(report["timeline"][2]["end_s"])
    at = frames(clock["start_s"])
    music, effects, ambience, dry = (sf.read(out / f"stems/{k}.wav", dtype="float32")[0]
                                     for k in ("music", "effects", "ambience", "dialogue"))
    assert np.any(effects[start - RATE:start]) and not np.any(effects[start:at]) and np.any(effects[at:end])
    assert np.any(dry[start:end]) and not np.any(music[start:end]) and not np.any(ambience[start:end])
    later = slice(frames(quiet["start_s"]), frames(quiet["end_s"]))
    assert np.any(music[later]) and np.any(ambience[later]) and not np.any(effects[later])
    # The Scene panel's preview reads no model, so check the rendered files without one.
    verify(out, report)
    effects[start + 1] = .05
    sf.write(out / "stems/effects.wav", effects, RATE, subtype="PCM_24")
    with pytest.raises(ValueError, match="crossed an isolated effect"):
        verify(out, report)
