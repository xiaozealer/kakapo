"""Exercise paired signal checks on synthetic, time-aligned tracks."""

from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from kakapo.reviewer import dropouts
from kakapo.reviewer.report import Review


def _wav(tmp, role, rate, *, holes=(), noise=0., seconds=3, gain=1., stereo=False):
    times = np.arange(round(rate * seconds)) / rate
    tone = .2 * np.sin(2 * np.pi * 245 * times) * (1.2 + .5 * np.sin(times * 10))
    tone[(times >= .26) & (times <= .75)] = 0
    signal = tone + noise * np.sin(2 * np.pi * 60 * times)
    for start, end in holes:
        signal[(times >= start) & (times < end)] = 0
    if stereo:
        signal = np.column_stack((signal, -signal))
    path = tmp / f"{role}.wav"
    sf.write(path, signal * gain, rate, subtype="FLOAT")
    return path


@pytest.mark.parametrize("source_rate, rate", [(44100, 24000), (11025, 44100), (96000, 96000)])
def test_restoration_ignores_gain_and_hum_removal_and_respects_channel_energy(tmp_path, source_rate, rate):
    source = _wav(tmp_path, "from", source_rate, noise=.025, stereo=True)
    output = _wav(tmp_path, "to", rate, gain=.43)
    assert dropouts.losses(source, output) == []
    output = _wav(tmp_path, "to", rate, holes=[(.88, 1.04), (2.44, 2.47)], gain=.43, stereo=True)
    spans = dropouts.losses(source, output)
    assert len(spans) == 1 and spans[0] == pytest.approx((.88, 1.04), abs=.012)


def test_only_related_sources_and_bounded_issue_list(tmp_path):
    gaps = [(1 + i / 5, 1.1 + i / 5) for i in range(10)]
    report = Review("voice_conversion", {})
    source = SimpleNamespace(path=_wav(tmp_path, "from", 22050), aligned=False)
    audio = SimpleNamespace(path=_wav(tmp_path, "to", 22050, holes=gaps))
    dropouts.inspect(report, audio, source)
    assert not report.evidence and not report.findings
    source.aligned = True
    dropouts.inspect(report, audio, source)
    assert len(report.findings) == 8
    assert report.evidence["dropouts"]["count"] == 10
    assert all(f["at_s"] == f["evidence"]["source_at_s"] < f["end_s"] for f in report.findings)


def test_unusable_signals_do_not_look_like_a_pass(tmp_path):
    source = _wav(tmp_path, "from", 24000)
    for output in (_wav(tmp_path, "short", 24000, seconds=.1), _wav(tmp_path, "other", 24000, seconds=1),
                   _wav(tmp_path, "invalid", 24000, gain=np.nan), _wav(tmp_path, "inactive", 24000, gain=0)):
        assert dropouts.losses(source, output) is None
