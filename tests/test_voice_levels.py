"""Voice processing is shared by worker contract and leaves takes and mix decisions intact."""
import copy
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from kakapo.runtime import voice_levels as levels


def tone(db, seconds=1, sr=16000):
    return np.sin(2 * np.pi * 200 * np.arange(round(seconds * sr)) / sr) * np.sqrt(2) * 10 ** (db / 20)


def write(path, x, rate=16000):
    sf.write(path, x, rate, subtype="FLOAT")
    return str(path)


def db(x):
    return 10 * np.log10(np.mean(x ** 2))


@pytest.mark.parametrize("op", ["speak/1", "convert_voice/1"])
def test_active_reference_gain_private_and_reused(tmp_path, op):
    speech = np.r_[np.zeros(32000), tone(-40), tone(-40)]
    ref = write(tmp_path / "ref.wav", np.stack((speech, speech), axis=1))
    src = write(tmp_path / "src.wav", tone(-18))
    request = {"voice": {"refs": [{"audio": "file://" + ref, "text": "same words"}]}, "audio": src}
    original = copy.deepcopy(request)
    with levels.inputs(op, [request, request]) as items:
        r = items[0]["voice"]["refs"][0]
        assert r == items[1]["voice"]["refs"][0] and r["text"] == "same words"
        temp = Path(r["audio"])
        assert temp != Path(ref)
        x, sr = sf.read(temp)
        assert sr == 16000 and x.shape == (64000, 2)
        assert not np.any(x[:32000])
        assert db(x[32000:]) == pytest.approx(-20, abs=.01)
        assert items[0]["audio"] == src
    assert not temp.exists() and original == request
    assert db(sf.read(ref)[0][32000:]) == pytest.approx(-40, abs=.01)


def test_quiet_source_gets_one_bounded_gain_and_does_not_raise_silence(tmp_path):
    src = write(tmp_path / "soft.wav", np.r_[tone(-44), tone(-50), np.zeros(16000)])
    ref = write(tmp_path / "silent.wav", np.zeros(16000))
    with levels.inputs("convert_voice/1", [{"audio": src, "voice": {"refs": [{"audio": ref}]}}]) as batch:
        assert batch[0]["voice"]["refs"][0]["audio"] == ref
        x, sr = sf.read(batch[0]["audio"])
        assert db(x[:sr]) - db(x[sr:2*sr]) == pytest.approx(6, abs=.01)
        assert db(x[:2*sr]) == pytest.approx(-26, abs=.01)
        assert not np.any(x[2*sr:])
    assert levels._gain(np.array([1e-5]), np.array([.01]), True) == 24
    assert levels._gain(np.array([.0001]), np.array([1.0]), True) == pytest.approx(-1)


def test_conversion_follows_source_across_rate_changes_and_rests(tmp_path):
    src = write(tmp_path / "src.wav", np.r_[tone(-18, 4), tone(-24, 4), np.zeros(32000), tone(-16, 4)])
    sr = 44100
    raw = np.r_[tone(-26, 4, sr), tone(-19, 4, sr), np.zeros(2 * sr), tone(-23, 4, sr)]
    raw[12 * sr] = 1.15  # transient after a block boundary
    out = write(tmp_path / "out.wav", np.stack([raw, raw * .5], axis=1), sr)
    levels.match_outputs([{"audio": src, "out": out}], [{"ok": True, "audio": {"uri": "file://" + out}}])
    y, rate = sf.read(out)
    assert len(y) == len(raw) and rate == sr
    assert abs(y).max() <= 10 ** (-1 / 20) + 1e-6
    assert not np.any(y[8*sr:10*sr])
    np.testing.assert_allclose(y[:, 0], 2*y[:, 1], atol=1e-6)
    for second, target in [(2, -18), (6, -24), (11, -16)]:
        assert db(y[second*rate:(second+1)*rate - rate//5]) == pytest.approx(target, abs=.25)


def test_nearly_silent_output_never_boosted_and_different_paths_untouched(tmp_path):
    src = write(tmp_path / "src.wav", tone(-16))
    other = write(tmp_path / "other.wav", tone(-58))
    before = Path(other).read_bytes()
    result = {"ok": True, "audio": {"uri": other}}
    levels.match_outputs([{"audio": src, "out": str(tmp_path / "out.wav")}], [result])
    assert Path(other).read_bytes() == before
    levels.match_outputs([{"audio": src, "out": other}], [result])
    assert db(sf.read(other)[0]) == pytest.approx(-58, abs=.01)


def test_unrelated_work_and_presets_are_passed_through():
    for op, item in [("speak/1", {"voice": {"preset": "v"}}), ("enhance/1", {"audio": "original"})]:
        items = [item]
        with levels.inputs(op, items) as batch:
            assert batch is items
