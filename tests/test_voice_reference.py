"""voice_reference: declared reference limits, the best stretch of a recording, and ranking a bank's clips."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from kakapo.runtime import manifest, registry, runtime_settings
from kakapo.runtime import voice_reference as vr

SR = 16000
PLUGINS = Path(__file__).resolve().parents[1] / "src/kakapo/plugins"


# ------------------------------------------------------------------------------------------------ constraints
def plugin(ops=("convert_voice/1",), voice=None):
    op = SimpleNamespace(voice=voice)
    return SimpleNamespace(ops=list(ops), op=lambda name: op)


def voice(refs_max=1, seconds=()):
    return SimpleNamespace(refs_min=1, refs_max=refs_max, seconds=tuple(seconds))


def spec(task, caps, trim=None):
    request = [{"name": "seed", "type": "int"}, {"name": "target_voice", "type": "audio_path"}]
    if trim is not None:
        request.append({"name": "reference_duration_sec", "type": "float", **trim})
    return {"capabilities": {task: caps, "music": ["lyrics"]}, "options": {"request": request}}


@pytest.fixture
def runtime(monkeypatch):
    found = {}
    monkeypatch.setattr(runtime_settings, "spec_for", lambda p, op, workspace=None: found.get(op, (None, None)))
    return found


def test_bundled_manifest_refs_are_read():
    m = manifest.load(PLUGINS / "openbmb.voxcpm2/plugin.toml")
    p = registry.Plugin(manifest=m, variant=None, source="bundled", folder=str(PLUGINS / "openbmb.voxcpm2"))
    assert vr.constraints(p, "speak/1") == {"max_refs": 1, "min_s": 3.0, "max_s": 15.0, "source": "manifest"}
    assert vr.constraints(p, "convert_voice/1") == {}  # not one of its operations


def test_nothing_declared_gives_nothing(runtime):
    assert vr.constraints(plugin(voice=None), "convert_voice/1") == {}
    assert vr.constraints(plugin(voice=voice(refs_max=0)), "convert_voice/1") == {}


def test_two_svc_specs_and_a_future_one(runtime):
    # SoulX-Singer: a speaker reference, no trim option
    runtime["convert_voice/1"] = (spec("svc", ["speaker_reference"]), {"task": "svc"})
    assert vr.constraints(plugin(voice=voice()), "convert_voice/1") == {
        "max_refs": 1, "kinds": ["singing", "speaker_reference"], "source": "manifest+runtime"}
    # Vevo2: singing too, and the runtime trims the reference itself (no default length)
    runtime["convert_voice/1"] = (spec("svc", ["speaker_reference", "singing"], {"min": 0, "max": None, "default": None}),
                                  {"task": "svc"})
    assert vr.constraints(plugin(voice=None), "convert_voice/1") == {
        "kinds": ["singing", "speaker_reference"], "trim_supported": True, "source": "runtime"}
    # a family no code knows: its trim option's default and maximum become the recommended and longest lengths
    runtime["convert_voice/1"] = (spec("future_task", ["speaker_reference"], {"min": 0, "max": 30, "default": 12}),
                                  {"task": "future_task", "family": "future_vc"})
    assert vr.constraints(plugin(voice=voice(seconds=(2, 40))), "convert_voice/1") == {
        "max_refs": 1, "min_s": 2.0, "max_s": 30.0, "recommended_s": 12.0, "trim_supported": True,
        "kinds": ["speaker_reference"], "source": "manifest+runtime"}


def test_reviewed_ranges_respect_both_sources(runtime):
    op = "convert_voice/1"
    model = plugin(voice=voice(refs_max=2, seconds=(3, 20)))
    runtime[op] = (spec("svc", ["speaker_reference"], {"max": 12}), {"task": "svc"})
    vr.validate_ranges(model, op, [3, 12])
    for invalid in ([], [3, 3, 3], [3, 12.01], [2.9]):
        with pytest.raises(ValueError):
            vr.validate_ranges(model, op, invalid)
    runtime[op] = (spec("svc", ["speaker_reference"], {"max": 2}), {"task": "svc"})
    with pytest.raises(ValueError, match="incompatible"):
        vr.validate_ranges(model, op, [5])


def test_other_tasks_and_bad_values_are_not_taken(runtime):
    runtime["convert_voice/1"] = (spec("tts", ["clone"], {"default": "ten", "max": -1}), {"task": "svc"})
    assert vr.constraints(plugin(voice=None), "convert_voice/1") == {"trim_supported": True, "source": "runtime"}
    # a recommended length outside the declared range is dropped, never moved into it
    runtime["convert_voice/1"] = (spec("svc", [], {"default": 20}), {"task": "svc"})
    assert vr.constraints(plugin(voice=voice(seconds=(3, 15))), "convert_voice/1") == {
        "max_refs": 1, "min_s": 3.0, "max_s": 15.0, "trim_supported": True, "source": "manifest+runtime"}


def test_a_spec_that_cannot_be_read_says_nothing(monkeypatch):
    def broken(*a, **k):
        raise OSError("gone")

    monkeypatch.setattr(runtime_settings, "spec_for", broken)
    assert vr.constraints(plugin(voice=voice(seconds=(3, 15))), "convert_voice/1")["source"] == "manifest"


# ------------------------------------------------------------------------------------------------ analyze
def tone(seconds, hz=180.0, level=0.3, vibrato=0.0, sr=SR):
    """A voice-like stand-in: a buzz in syllables of 240 ms with 60 ms soft gaps; vibrato swings it in semitones."""
    t = np.arange(int(seconds * sr)) / sr
    f = hz * 2 ** (vibrato * np.sin(2 * np.pi * 0.25 * t) / 12)
    phase = 2 * np.pi * np.cumsum(f) / sr
    voiced = sum(np.sin(k * phase) / k for k in range(1, 6))
    syllables = np.where((t % 0.3) < 0.24, 1.0, 0.01)
    return (level * syllables * voiced / np.abs(voiced).max()).astype(np.float32)


def quiet(seconds, level=0.0005, seed=0, sr=SR):
    return (np.random.default_rng(seed).standard_normal(int(seconds * sr)) * level).astype(np.float32)


def write(tmp_path, *parts, name="ref.wav", sr=SR, channels=1):
    x = np.concatenate(parts)
    if channels > 1:
        x = np.stack([x] * channels, axis=1)
    path = tmp_path / name
    sf.write(path, x, sr, subtype="FLOAT")
    return path


def test_finds_the_voice_between_silences(tmp_path):
    path = write(tmp_path, quiet(20), tone(8), quiet(20))
    got = vr.analyze(path, "convert_voice/1", {"min_s": 3, "max_s": 15})
    assert 19.6 <= got["start_s"] <= 20.2 and 27.8 <= got["end_s"] <= 28.4
    assert got["reason"] == "best_section" and got["warnings"] == []


def test_keeps_within_the_longest_and_avoids_clipping(tmp_path):
    loud = np.clip(tone(12, level=1.6), -1, 1)  # clipped throughout
    path = write(tmp_path, loud, quiet(1), tone(12, hz=220), name="mix.wav")
    got = vr.analyze(path, "convert_voice/1", {"max_s": 8, "recommended_s": 6})
    assert got["start_s"] >= 12.0 and got["end_s"] - got["start_s"] <= 8.0
    assert "clipping" not in got["warnings"]
    only = vr.analyze(write(tmp_path, loud, name="clipped.wav"), "convert_voice/1", {"max_s": 8})
    assert "clipping" in only["warnings"]


def test_prefers_clean_over_noisy(tmp_path):
    noisy = tone(10) + quiet(10, level=0.08, seed=1)
    path = write(tmp_path, noisy, quiet(1, level=0.08, seed=2), tone(10, hz=200), quiet(1), name="noise.wav")
    got = vr.analyze(path, "convert_voice/1", {"recommended_s": 6})
    assert got["start_s"] >= 10.0
    hiss = quiet(10, level=0.03, seed=3)
    only = vr.analyze(write(tmp_path, hiss[:SR], tone(8) + hiss[: 8 * SR], hiss[:SR], name="hiss.wav"), "convert_voice/1", {})
    assert "noisy" in only["warnings"]
    assert "quiet" in vr.analyze(write(tmp_path, tone(8, level=0.01), name="soft.wav"), "convert_voice/1", {})["warnings"]


def test_singing_prefers_a_wider_pitch_range(tmp_path):
    path = write(tmp_path, tone(10, hz=220), quiet(1), tone(10, hz=220, vibrato=5), name="sing.wav")
    flat = vr.analyze(path, "convert_voice/1", {"recommended_s": 8})
    sung = vr.analyze(path, "convert_voice/1", {"recommended_s": 8, "kinds": ["singing", "speaker_reference"]})
    assert sung["start_s"] >= 10.5 and "narrow_pitch" not in sung["warnings"]
    assert flat["start_s"] < 10.5  # without singing, pitch plays no part (the first stretch is as good)
    only_flat = vr.analyze(write(tmp_path, tone(9, hz=220), name="flat.wav"), "convert_voice/1", {"kinds": ["singing"]})
    assert "narrow_pitch" in only_flat["warnings"]


def test_short_silent_and_stereo_files(tmp_path):
    short = vr.analyze(write(tmp_path, quiet(0.3), tone(1.5), quiet(0.3), name="short.wav"), "convert_voice/1", {"min_s": 3})
    assert "too_short" in short["warnings"] and short["end_s"] - short["start_s"] <= 2.2
    silent = vr.analyze(write(tmp_path, np.zeros(SR * 3, np.float32), name="silent.wav"), "convert_voice/1", {})
    assert silent["reason"] == "no_voice" and silent["warnings"] == ["no_voice"]
    parts = quiet(2, sr=44100), tone(5, sr=44100), quiet(2, sr=44100)
    stereo = vr.analyze(write(tmp_path, *parts, name="st.wav", sr=44100, channels=2), "x/1", {})
    assert 1.6 <= stereo["start_s"] <= 2.2 and 6.8 <= stereo["end_s"] <= 7.4


def test_whole_file_and_unreadable(tmp_path):
    got = vr.analyze(write(tmp_path, tone(6), name="whole.wav"), "convert_voice/1", {"max_s": 15})
    assert got["reason"] == "whole_file" and got["start_s"] == 0.0
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"not audio")
    with pytest.raises(ValueError):
        vr.analyze(bad, "convert_voice/1", {})


def test_guidance_separates_declared_range_from_audition_threshold():
    op = "convert_voice/1"
    assert vr.guidance({}, op) == {"target_s": 10, "preview_above_s": 10}
    assert vr.guidance({"max_s": 6}, op) == {"target_s": 6, "preview_above_s": None, "max_s": 6}
    assert vr.guidance({"recommended_s": 8}, op)["preview_above_s"] == 8
    assert vr.guidance({"min_s": 15}, op)["preview_above_s"] == 15
    assert vr.guidance({}, "speak/1")["preview_above_s"] is None


def test_preview_rejects_nearly_silent_results(tmp_path):
    src = write(tmp_path, tone(4))
    with pytest.raises(ValueError, match="nearly silent"):
        vr.check_preview(src, write(tmp_path, tone(4, level=.001), name="silence.wav"))
    vr.check_preview(src, write(tmp_path, tone(4, level=.15), name="converted.wav"))


def test_long_file_is_read_in_blocks(tmp_path, monkeypatch):
    path = write(tmp_path, *[np.concatenate([quiet(25, seed=i), tone(5, hz=150 + i)]) for i in range(12)],
                 quiet(3), tone(9, hz=240), name="long.wav")  # 6.15 minutes
    reads = []
    real = sf.blocks

    def counted(*a, **k):
        for b in real(*a, **k):
            reads.append(len(b))
            yield b

    monkeypatch.setattr(sf, "blocks", counted)
    got = vr.analyze(path, "convert_voice/1", {"recommended_s": 8})
    assert len(reads) > 10 and max(reads) <= int(SR * vr.HOP_S) * vr.BLOCK_HOPS
    assert got["start_s"] >= 363.0 - 0.5  # the one stretch long enough for 8 s


# ------------------------------------------------------------------------------------------------ rank_clips
def test_rank_clips_by_fit_quality_and_findings():
    clips = [
        {"id": "short", "audio": "a.wav", "dur": 1.5, "quality": 4.5},
        {"id": "good", "audio": "b.wav", "dur": 8.0, "quality": 4.2, "own_sim": 0.9},
        {"id": "noisy", "audio": "c.wav", "dur": 8.0, "quality": 4.2, "own_sim": 0.9, "warnings": ["noisy"]},
        {"id": "long", "audio": "d.wav", "dur": 40.0, "quality": 4.2},
        {"id": "none"},
        {"id": "unknown", "audio": "e.wav"},
    ]
    limits = {"min_s": 3, "max_s": 15, "recommended_s": 8}
    order = [c["id"] for c in vr.rank_clips(clips, "convert_voice/1", limits)]
    assert order[0] == "good" and order[1] == "noisy" and order[-1] == "none"
    assert order.index("short") > order.index("unknown")
    assert vr.rank_clips(clips, "convert_voice/1", limits)[0] is clips[1]  # the clips themselves, unchanged


def test_rank_clips_uses_trim_kinds_text_and_ties():
    long = {"id": "long", "audio": "a.wav", "dur": 30.0}
    fit = {"id": "fit", "audio": "b.wav", "dur": 14.0}
    assert vr.rank_clips([long, fit], "convert_voice/1", {"max_s": 15})[0] is fit
    sung = {"id": "sung", "audio": "c.wav", "dur": 8.0, "kind": "singing"}
    said = {"id": "said", "audio": "d.wav", "dur": 8.0}
    assert vr.rank_clips([said, sung], "convert_voice/1", {"kinds": ["singing"]})[0] is sung
    words = {"id": "words", "audio": "e.wav", "dur": 8.0, "text": "hello"}
    assert vr.rank_clips([said, words], "speak/1", {"needs_text": True})[0] is words
    assert vr.rank_clips([said, words], "speak/1", {}) == [said, words]  # ties keep the bank's order
    assert vr.rank_clips([], "convert_voice/1", None) == []


def test_pitch_is_one_transposition_for_the_whole_song(tmp_path):
    key = write(tmp_path, tone(10, 220), quiet(2), tone(5, 330), name="song.wav")
    reference = write(tmp_path, tone(2, 220 * 2 ** (3 / 12)), name="voice.wav", channels=2)
    assert vr.reference_shift(key, reference) == 3
    shifted = write(tmp_path, tone(10, 220 * 2 ** (3 / 12)), quiet(2), tone(5, 330 * 2 ** (3 / 12)), name="shift.wav")
    assert vr.conversion_warning(key, shifted, 3) is None
    wrong = write(tmp_path, tone(10, 220), quiet(2), tone(5, 330 * 2 ** (-4 / 12)), name="wrong.wav")
    warning = vr.conversion_warning(key, wrong, 0)
    assert warning["start_s"] == 10
    assert warning["semitones"] == pytest.approx(-4, abs=.35)
    silence = write(tmp_path, np.zeros(SR), name="rest.wav")
    assert vr.conversion_warning(key, silence, 0) is None
    lost = write(tmp_path, tone(10, 220), quiet(2), tone(5, 330) * .01, name="lost.wav")
    warning = vr.conversion_warning(key, lost, 0)
    assert warning["kind"] == "quiet" and warning["start_s"] == pytest.approx(12, abs=.1)
    with pytest.raises(ValueError, match="reference"):
        vr.reference_shift(key, silence)
    with pytest.raises(ValueError, match="source vocal"):
        vr.reference_shift(silence, reference)
