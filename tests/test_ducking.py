"""Dialogue-driven score envelopes on generated, independently measurable stems."""

import io
from copy import deepcopy
from dataclasses import replace

import numpy as np
import pytest
import soundfile as sf

from kakapo.project.store import ProjectStore
from kakapo.reviewer import Review, ducking, masking, mix_stream

RATE = 16000
WINDOW = round(RATE * 0.4)


def _audio(assets, data, subtype):
    buffer = io.BytesIO()
    sf.write(buffer, data, RATE, format="WAV", subtype=subtype)
    return assets.put_bytes(buffer.getvalue(), "wav")


def _scene(tmp_path, margins, subtype="PCM_24"):
    """Score starts 0.8 s before speech, trimmed by a further 0.25 s on the left."""
    store = ProjectStore(tmp_path)
    project = store.create("Test", sample_rate=RATE, channels=2)
    _, speech = store.add_track(project.id, "Dialogue")
    _, bed = store.add_track(project.id, "Music", "music")
    x = np.arange(len(margins) * WINDOW) / RATE
    levels = 0.12 * 10 ** (np.repeat(np.asarray(margins, dtype=float), WINDOW) / 20)
    spoken = _audio(store.artifacts, levels * np.sin(x * 2 * np.pi * 500), subtype)
    _, voice = store.add_clip(project.id, speech.id, [spoken], start_s=1.6)
    x = np.arange(len(x) + RATE * 3) / RATE
    music = np.stack([0.12 * np.sin(x * 2 * np.pi * 800), 0.06 * np.sin(x * 2 * np.pi * 700)], axis=1)
    instrumental = _audio(store.artifacts, music, subtype)
    project, score = store.add_clip(project.id, bed.id, [instrumental])
    score.placement = dict(anchor=voice.id, offset_s=-0.8)
    score.trim = dict(start_s=0.25, end_s=len(x) / RATE - 0.2)
    return project, store.artifacts, score


def _plan(project, assets):
    before = deepcopy(project)
    report = Review("mastering", {})
    masking.inspect(report, project, assets)
    assert report.findings and report.findings[0]["code"] == "masked_dialogue"
    edit, reason = ducking.plan(project, assets, mix_stream.placements(project, assets), report)
    assert project == before
    return edit, reason, report


@pytest.mark.parametrize("subtype", ["PCM_16", "PCM_24", "PCM_32"])
def test_stereo_trim_anchor_and_quieter_turn_drive_a_smooth_bounded_fade(tmp_path, subtype):
    # 3 out of 30 windows form a critical quiet turn, too short to affect the 20th percentile.
    project, assets, score = _scene(tmp_path, [1] * 12 + [-10] * 3 + [1] * 15, subtype)
    edit, reason, report = _plan(project, assets)
    assert reason is None and edit.reduction_db == 17
    assert edit.at == round(1.6 * RATE) and edit.start == round(1.05 * RATE)
    assert report.findings[0]["evidence"]["p20_margin_db"] == pytest.approx(1, abs=0.01)
    path = tmp_path / "preview.wav"
    source = assets.path(score.take)
    edit.write(source, path)
    assert ducking.verified(report, project, assets, replacement=(score.id, path))
    assert not ducking.verified(report, project, assets, replacement=(score.id, source))
    x, y = (sf.read(f)[0] for f in (source, path))
    assert np.array_equal(x[:edit.start - edit.fade], y[:edit.start - edit.fade])
    assert np.array_equal(x[edit.end + edit.fade:], y[edit.end + edit.fade:])
    # Both channels receive the same half-cosine ramp in dB. Include both transitions.
    fade = 0.5 - 0.5 * np.cos(np.arange(edit.fade) * np.pi / edit.fade)
    envelope = np.r_[fade, np.ones(edit.end - edit.start), fade[::-1]]
    begin = edit.start - edit.fade
    segment = slice(begin, begin + len(envelope))
    expected = x[segment] * 10 ** (-17 / 20 * envelope[:, None])
    np.testing.assert_allclose(y[segment], expected, atol=2 ** (1 - int(subtype[4:])), rtol=0)


@pytest.mark.parametrize("margins,reason", [
    ([1] * 51, "shorter_duck_needed"),
    ([-19] * 4, "manual_mix_needed"),
    ([1] * 4 + [8] * 4 + [2] * 4, "manual_mix_needed"),
])
def test_excessive_duration_gain_or_two_separate_events_keep_the_finding(tmp_path, margins, reason):
    project, assets, _ = _scene(tmp_path, margins)
    edit, why, _ = _plan(project, assets)
    assert edit is None and why == reason


@pytest.mark.parametrize("kind", ["music", "effects"])
def test_layered_backgrounds_do_not_authorize_a_music_only_repair(tmp_path, kind):
    project, assets, score = _scene(tmp_path, [1] * 8)
    track = replace(project.track(score.track), id="extra", kind=kind, clips=["other"])
    project.tracks.append(track)
    project.clips["other"] = replace(score, id="other", track=track.id)
    edit, reason, _ = _plan(project, assets)
    assert edit is None and reason == "isolated_music_needed"
    track.mute = True
    assert _plan(project, assets)[0].clip == score.id


def test_short_breaths_can_link_weak_words_but_a_single_dip_cannot_drive_gain():
    values = np.array([-9.0, np.inf, np.inf, -11, 2, -10, -17, 2, 2])
    assert masking._sustained_margin(values) == -10
    values[6] = 2
    assert masking._sustained_margin(values) == -9
    values[0] = 2
    assert masking._sustained_margin(values) == 2
