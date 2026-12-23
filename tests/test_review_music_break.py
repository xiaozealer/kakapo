"""An optional music break concerns the playing score in one exact dialogue clip."""

import io
import json

import numpy as np
import pytest
import soundfile as sf

from kakapo.project.model import ProjectError
from kakapo.project.store import ProjectStore
from kakapo.studio import review_media
from kakapo.studio.review_session import Reviewer

RATE = 24000


class Programme:
    def __init__(self, root):
        self.store = ProjectStore(root)
        self.reviewer = Reviewer(self.store)
        self.pid = self.store.create("Curtain call", sample_rate=RATE).id
        self.line = self.add("dialogue", 0.1, start=1.25, rate=16000, name="One last thing.")
        self.store.trim_clip(self.pid, self.line.id, 0.5, 2.5)
        self.effect = self.add("effects", 0.03)

    def add(self, kind, level, start=0, rate=RATE, name=""):
        _, track = self.store.add_track(self.pid, kind, kind)
        buf = io.BytesIO()
        sound = level * np.sin(2 * np.pi * 500 * np.arange(4 * rate) / rate)
        sf.write(buf, sound, rate, format="WAV", subtype="FLOAT")
        key = self.store.artifacts.put_bytes(buf.getvalue(), "wav")
        return self.store.add_clip(self.pid, track.id, [key], name=name, start_s=start)[1]

    def request(self, workflow="drama", line=None):
        choices = self.reviewer.choices(self.pid)
        return dict(contract="review/1", revision=choices["revision"], workflow=workflow,
                    target=dict(mix=True), intent=dict(music_break_clip=line or self.line.id))

    def check(self, workflow="drama", line=None):
        before = self.store.load(self.pid).to_dict()
        keys = set(self.store.artifacts.keys())
        report = self.reviewer.request(self.pid, self.request(workflow, line))
        json.dumps(report, allow_nan=False)
        assert self.store.load(self.pid).to_dict() == before and set(self.store.artifacts.keys()) == keys
        return report


@pytest.fixture
def show(tmp_path):
    return Programme(tmp_path)


@pytest.mark.parametrize("workflow", ["drama", "mastering"])
def test_silent_passage_in_a_playing_score_is_clear_even_with_effects(show, workflow):
    t = np.arange(4 * RATE) / RATE
    show.add("music", np.where((t >= 1.25) & (t < 3.25), 0, 0.2))
    result = show.check(workflow)
    evidence = result["evidence"]["music_break"]
    assert evidence == dict(clip=show.line.id, name="One last thing.", start_s=1.25, end_s=3.25, clear=True,
                            window_s=0.1, threshold_dbfs=-48, max_rms_dbfs=None, music_tracks=1,
                            affected_s=0, scope="music_tracks_only")
    assert not any(i["code"] == "music_over_line" for i in result["findings"])
    body = show.request(workflow)
    body.pop("intent")
    ordinary = show.reviewer.request(show.pid, body)
    assert "music_break" not in ordinary["checked"] and "music_break" not in ordinary["missing"]
    assert ordinary["findings"] == result["findings"]


def test_score_follows_trim_gain_pan_and_project_clock_including_streamed_review(show, monkeypatch):
    score = show.add("music", 0.1, start=1.65)
    show.store.trim_clip(show.pid, score.id, 1, 1.8)
    show.store.change_track(show.pid, score.track, gain_db=-15)
    show.store.change_clip(show.pid, score.id, pan=1, gain_db=-10)
    result = show.check()
    evidence = result["evidence"]["music_break"]
    assert evidence["clear"] is False
    # A hard pan raises a duplicated tone by 3 dB on the louder side.
    assert evidence["max_rms_dbfs"] == pytest.approx(-45, abs=0.001)
    finding, = [i for i in result["findings"] if i["code"] == "music_over_line"]
    assert finding["action"] == "ask" and finding["check"] == "music_break"
    assert (finding["at_s"], finding["end_s"], finding["evidence"]["affected_s"]) == (1.65, 2.45, 0.8)
    monkeypatch.setattr(review_media, "MAX_FRAMES", 12000)
    assert show.check() == result
    show.store.change_clip(show.pid, score.id, gain_db=-18)
    quiet = show.check()["evidence"]["music_break"]
    assert quiet["clear"] and quiet["max_rms_dbfs"] == pytest.approx(-53, abs=0.001)


def test_opposite_music_stems_are_summed_before_measuring(show):
    show.add("music", 0.06)
    show.add("music", -0.06)
    data = show.check()["evidence"]["music_break"]
    assert data["music_tracks"] == 2 and data["clear"] and data["max_rms_dbfs"] is None


def test_missing_score_and_unavailable_dialogue_do_not_pass(show):
    assert show.check()["missing"]["music_break"] == "playing_music_needed"
    score = show.add("music", 0.15)
    show.store.change_track(show.pid, score.track, mute=True)
    assert show.check()["missing"]["music_break"] == "playing_music_needed"
    show.store.change_track(show.pid, score.track, mute=False)
    for cid in (score.id, show.effect.id, "missing"):
        assert show.check(line=cid)["missing"]["music_break"] == "playing_line_needed"
    silent = show.add("dialogue", 0)
    assert show.check(line=silent.id)["missing"]["music_break"] == "insufficient_dialogue"
    show.store.change_track(show.pid, score.track, solo=True)
    assert show.check()["missing"]["music_break"] == "playing_line_needed"


def test_only_supported_mix_profiles_and_the_current_snapshot_can_check_a_break(show):
    show.add("music", 0.1)
    body = show.request()
    with pytest.raises(ProjectError, match="full mix"):
        show.reviewer.request(show.pid, dict(body, target=dict(clip=show.line.id, take=show.line.take)))
    with pytest.raises(ProjectError, match="cannot check"):
        show.reviewer.request(show.pid, dict(body, workflow="podcast"))
    show.store.change_clip(show.pid, show.line.id, start_s=1.5)
    with pytest.raises(review_media.StaleReview):
        show.reviewer.request(show.pid, body)
    with pytest.raises(review_media.StaleReview):
        show.reviewer.request(show.pid, dict(body, at_s=1.25), audition=True)
    latest = show.request()
    show.store.artifacts.path(show.line.take).write_bytes(b"changed outside the editor")
    with pytest.raises(review_media.StaleReview):
        show.reviewer.request(show.pid, latest)
