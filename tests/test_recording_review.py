"""Keep a speaker-level correction local, reversible and limited to the approved speech."""

import io
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
import soundfile as sf

from kakapo import recording_review as review
from kakapo.project import archive, mixdown
from kakapo.project.artifacts import sha256_file
from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED, ProjectStore
from kakapo.runtime import policy
from kakapo.studio.recording_session import RecordingReview

RATE = 24000


def wav(data, subtype="PCM_24"):
    out = io.BytesIO()
    sf.write(out, data, RATE, format="WAV", subtype=subtype)
    return out.getvalue()


def interview():
    """Two channel synthetic fixture, one host interruption and two quiet guest passages."""
    turns = [
        dict(id="1", speaker="Host", start=0.2, end=2.6, text="What do you think?"),
        dict(id="2", speaker="Guest", start=2.4, end=4.7, text="No. I think that happened yesterday."),
        dict(id="3", speaker="Host", start=4.9, end=6.0, text="In the morning?"),
        dict(id="4", speaker="Guest", start=6.1, end=9.0, text="Just before the evening edition."),
    ]
    t = np.arange(RATE * 10) / RATE
    x = np.random.default_rng(23).normal(0, 0.0008, (len(t), 2))
    for r in turns:
        amplitude, pitch = (0.35, 237) if r["speaker"] == "Host" else (0.115, 394)
        region = (t >= r["start"]) & (t < r["end"])
        a = np.sin(2 * np.pi * pitch * t[region]) * amplitude
        x[region] += np.stack([a, a * 0.58], axis=1)
    return x, turns


def recording_review_fixture(store, *, labels=True):
    x, turns = interview()
    project = store.create("Radio rehearsal", sample_rate=RATE)
    _, interview_track = store.add_track(project.id, "Conversation", layout="flow")
    take = store.artifacts.put_bytes(wav(x), "wav")
    _, clip = store.add_clip(project.id, interview_track.id, [take], name="Radio interview", gap_s=0.5)
    if labels:
        store.save_transcript(project.id, clip.id, take, dict(lang="en", segments=turns))
    _, station = store.add_track(project.id, "Station ID")
    key = store.artifacts.put_bytes(wav(x[:RATE] * 0.4), "wav")
    project, _ = store.add_clip(project.id, station.id, [key], name="Credits", start_s=11)
    project.track(station.id).extra[LOCKED] = "Do not alter the credits."
    store.save(project)
    return project.id, clip.id


def audio(data):
    return sf.read(io.BytesIO(data), always_2d=True)[0]


@pytest.mark.parametrize("subtype", ["PCM_16", "PCM_24", "PCM_32", "FLOAT", "DOUBLE"])
def test_exclusive_turns_across_blocks_and_preview_are_exact(subtype):
    x, turns = interview()
    raw = wav(x, subtype)
    original = audio(raw)
    with sf.SoundFile(io.BytesIO(raw)) as source:
        window = review.Window.trimmed(source, dict(start_s=1.0, end_s=8.2))
        report, findings = review.inspect(source, window, list(reversed(turns)), -3)
        assert report["speakers"] == "checked"
        assert report["overlap_s"] == pytest.approx(0.2)
        issue, = findings
        assert issue.speaker == "Guest" and 9.5 < issue.gain_db < 10
        assert issue.regions == ((62400, 112800), (146400, 196800))
        rendered = io.BytesIO()
        review.write(source, rendered, review.Window(0, source.frames), issue)
        changed = audio(rendered.getvalue())
        untouched = np.ones(len(original), bool)
        for a, b in issue.regions:
            untouched[a + 1 : b - 1] = False
        np.testing.assert_array_equal(changed[untouched], original[untouched])
        assert (changed != original).sum() > RATE * 5
        for bounds in [review.Window(65523, 65554), review.Window(109989, 147002), review.Window(190000, 210000)]:
            buf = io.BytesIO()
            review.write(source, buf, bounds, issue)
            np.testing.assert_array_equal(audio(buf.getvalue()), changed[bounds.start : bounds.end])


def test_signal_issues_are_advisory_and_timestamped():
    x, _ = interview()
    t = np.arange(len(x)) / RATE
    x[:, 0] += 0.01 * np.sin(2 * np.pi * 60 * t)
    x[79000:79015, 1] = 1
    with sf.SoundFile(io.BytesIO(wav(x))) as source:
        signal, issues = review.inspect(source, review.Window.trimmed(source, {}), [], 0)
    assert signal["signal"]["rails"] == 15
    assert [(f.code, f.first, f.hz, f.gain_db) for f in issues] == [("saturation", 79000, 0, 0), ("hum", 0, 60, 0)]


def test_unknown_labels_are_excluded_and_large_peak_prevents_lift():
    x, turns = interview()
    turns.append(dict(start=3.1, end=3.3, speaker=None))
    x[3 * RATE, 1] = 0.96
    with sf.SoundFile(io.BytesIO(wav(x))) as source:
        window = review.Window.trimmed(source, {})
        result, findings = review.inspect(source, window, turns, -6)
        assert result["overlap_s"] == pytest.approx(0.4)
        assert findings[0].gain_db == 0
        assert all(b <= 3.1 * RATE or a >= 3.3 * RATE for a, b in findings[0].regions)
        for bad in [float("nan"), -1, True, "3.5"]:
            turns[-1]["start"] = bad
            result, findings = review.inspect(source, window, turns, 0)
            assert not findings and result["speakers"] == "invalid"


def test_blank_and_invalid_audio_get_no_correction():
    silent = np.zeros((RATE * 2, 2))
    with sf.SoundFile(io.BytesIO(wav(silent))) as source:
        _, findings = review.inspect(source, review.Window.trimmed(source, {}), [], 0)
        assert [f.code for f in findings] == ["silent"]
    silent[0, 1] = np.nan
    with sf.SoundFile(io.BytesIO(wav(silent, "FLOAT"))) as source:
        with pytest.raises(ValueError):
            review.inspect(source, review.Window.trimmed(source, {}), [], 0)


@pytest.fixture
def workspace(tmp_path):
    store = ProjectStore(tmp_path)
    pid, cid = recording_review_fixture(store)
    return store, pid, cid


def test_reversible_level_change_matches_audition_and_preserves_all_other_audio(workspace):
    store, pid, cid = workspace
    before = store.load(pid)
    prior = before.clip(cid)
    mix = mixdown.mix(before, store.artifacts).audio
    scanner = RecordingReview(store)
    state = dict(take=prior.take)

    def call(action, **values):
        return scanner.request(pid, cid, action, state | values)

    report = call("inspect")
    assert report["issues"][0]["examples"] == [2.6, 6.1]
    state.update(ticket=report["ticket"], index=0)
    with pytest.raises(ProjectError, match="Preview"):
        call("apply")
    a = audio(call("listen", example=0))
    with pytest.raises(ProjectError, match="Preview"):
        call("apply")
    b = audio(call("listen", example=0, corrected=True))
    assert before == store.load(pid)
    key = call("apply")["take"]
    with pytest.raises(ProjectError):
        call("apply")
    assert key != prior.take
    after = store.load(pid)
    current = after.clip(cid)
    assert current.take == key
    assert current.checks["transcript"] == dict(prior.checks["transcript"], take=key)
    assert after.clip("c2") == before.clip("c2")
    assert store.times(after) == store.times(before)
    assert store.artifacts.record(key)["inputs"] == [prior.take]
    assert not policy.check_project(after, store.artifacts, policy="commercial-safe")["ok"]
    offset = int(0.6 * RATE)
    for take, excerpt in [(prior.take, a), (key, b)]:
        expected = sf.read(store.artifacts.path(take), always_2d=True)[0]
        np.testing.assert_array_equal(excerpt, expected[offset : offset + len(excerpt)])
    changed = mixdown.mix(after, store.artifacts).audio
    np.testing.assert_array_equal(changed[10 * RATE :], mix[10 * RATE :])
    bundle = store.workspace / "radio.vsproj"
    archive.write(pid, store, store.artifacts, bundle)
    store = ProjectStore(store.workspace / "reopened")
    pid = archive.read(bundle, store, store.artifacts)
    scanner = RecordingReview(store)
    state = dict(take=key)
    checked = call("inspect")
    assert checked["undo"] and checked["issues"] == []
    assert call("undo", ticket=checked["ticket"])["take"] == prior.take
    restored = store.load(pid)
    assert restored.clip(cid).checks["transcript"] == prior.checks["transcript"]
    np.testing.assert_array_equal(mixdown.mix(restored, store.artifacts).audio, mix)


def _level_action(workspace, action):
    store, pid, cid = workspace
    scanner = RecordingReview(store)
    data = dict(take=store.load(pid).clip(cid).take)
    report = scanner.request(pid, cid, "inspect", data)
    data["ticket"] = report["ticket"]
    if action == "apply":
        data["index"] = 0
        scanner.request(pid, cid, "listen", dict(data, corrected=True))
    return scanner.request(pid, cid, action, data)["take"]


@pytest.mark.parametrize("during_render", [False, True])
def test_reapplying_identical_audio_restores_the_edited_take_transcript(workspace, monkeypatch, during_render):
    store, pid, cid = workspace
    source = store.load(pid).clip(cid)
    key = _level_action(workspace, "apply")
    assert key != source.take
    edited = deepcopy(store.load(pid).clip(cid).checks["transcript"])
    edited["segments"][1].update(text="No. It happened yesterday.", verified=True)
    store.save_transcript(pid, cid, key, edited)
    assert _level_action(workspace, "undo") == source.take
    assert store.load(pid).clip(cid).checks["transcript_history"][key] == edited
    if during_render:
        # A transcription may finish on an inactive take while the correction
        # is rendering. Its result must survive the final project save too.
        verify = review.verify
        edited["segments"][2].update(text="Was that in the morning?", verified=True)

        def finish_transcript(*args):
            measured = verify(*args)
            store.save_transcript(pid, cid, key, edited)
            return measured

        monkeypatch.setattr(review, "verify", finish_transcript)

    assert _level_action(workspace, "apply") == key
    corrected = store.load(pid).clip(cid)
    assert corrected.takes == [source.take, key]
    assert corrected.checks["transcript"] == edited
    assert corrected.checks["transcript_history"] == {source.take: source.checks["transcript"]}
    assert _level_action(workspace, "undo") == source.take
    restored = store.load(pid).clip(cid)
    assert restored.checks["transcript"] == source.checks["transcript"]
    assert restored.checks["transcript_history"] == {key: edited}
    for take in restored.takes:
        assert sha256_file(store.artifacts.path(take)) == take


@pytest.mark.parametrize("damage", ["source", "correction", "mismatched_transcript"])
def test_undo_and_reapply_reject_mismatched_audio_or_history(workspace, damage):
    store, pid, cid = workspace
    prior = store.load(pid).clip(cid).take
    key = _level_action(workspace, "apply")
    if damage != "source":
        _level_action(workspace, "undo")
    if damage == "mismatched_transcript":
        project = store.load(pid)
        project.clip(cid).checks["transcript_history"][key]["take"] = prior
        store.save(project)
    else:
        path = store.artifacts.path(prior if damage == "source" else key)
        path.write_bytes(wav(np.zeros((RATE * 10, 2))))
    before = store.load(pid)
    with pytest.raises(ProjectError, match="changed"):
        _level_action(workspace, "undo" if damage == "source" else "apply")
    assert store.load(pid) == before


@pytest.mark.parametrize("change", ["locked", "muted", "take", "gain", "trim", "transcript", "file"])
def test_stale_sources_never_commit(workspace, change):
    store, pid, cid = workspace
    inspector = RecordingReview(store)
    project = store.load(pid)
    clip = project.clip(cid)
    data = dict(take=clip.take, index=0)
    data["ticket"] = inspector.request(pid, cid, "inspect", data)["ticket"]
    assert inspector.request(pid, cid, "listen", dict(data, corrected=True))
    if change == "locked":
        project.track(clip.track).extra[LOCKED] = "Keep this one."
    elif change == "muted":
        project.track(clip.track).mute = True
    elif change == "take":
        clip.takes = [project.clip("c2").take]
    elif change == "gain":
        clip.gain_db = 5
    elif change == "trim":
        clip.trim["start_s"] = 1
    elif change == "transcript":
        clip.checks["transcript"]["segments"][0]["speaker"] = "Guest"
    else:
        store.artifacts.path(clip.take).write_bytes(wav(np.zeros(24000)))
    store.save(project)
    for action in ("listen", "apply"):
        with pytest.raises(ProjectError):
            inspector.request(pid, cid, action, data)
        assert store.load(pid) == project
        assert len(store.artifacts.keys()) == 2


def test_diarization_only_by_explicit_request_on_eligible_local_source(tmp_path):
    store = ProjectStore(tmp_path)
    pid, cid = recording_review_fixture(store, labels=False)
    _, clip = store.trim_clip(pid, cid, start_s=1, end_s=9)
    _, turns = interview()
    plugin = SimpleNamespace(id="test.local")

    def run(p, op, items):
        assert p is plugin and op == "diarize/1"
        assert sf.info(items[0]["audio"]).duration == 8
        return {"items": [dict(ok=True, turns=[dict(t, start=max(0, t["start"] - 1), end=t["end"] - 1) for t in turns])]}

    executor = Mock()
    executor.ready.return_value = {plugin.id}
    executor.local_choice.return_value.plugin.using.return_value = plugin
    executor.pool.run.side_effect = run
    scanner = RecordingReview(store, executor)
    body = {"take": clip.take}
    assert scanner.request(pid, cid, "inspect", body)["speakers"] == "absent"
    executor.local_choice.assert_not_called()
    result = scanner.request(pid, cid, "inspect", dict(body, identify=True))
    assert result["model"] == plugin.id and result["issues"][0]["at_s"] == 2.95
    assert executor.local_choice.call_args.args == ("diarize/1", (), {plugin.id}, store.load(pid))
    assert store.load(pid).clip(cid) == clip
    assert scanner.request(pid, cid, "inspect", body)["issues"] == result["issues"]
    args = dict(body, ticket=result["ticket"], index=0)
    scanner.request(pid, cid, "listen", dict(args, corrected=True))
    changed = scanner.request(pid, cid, "apply", args)
    check = scanner.request(pid, cid, "inspect", {"take": changed["take"]})
    assert check["model"] == plugin.id and not check["issues"] and check["undo"]
    scanner.request(pid, cid, "undo", {"take": changed["take"], "ticket": check["ticket"]})
    assert scanner.request(pid, cid, "inspect", body)["issues"] == result["issues"]
    executor.pool.run.assert_called_once()
    store.trim_clip(pid, cid, start_s=1.5, end_s=8.5)
    assert scanner.request(pid, cid, "inspect", body)["speakers"] == "absent"
    assert RecordingReview(store).request(pid, cid, "inspect", dict(body, identify=True))["speakers"] == "unavailable"


def test_api_rejects_foreign_ticket_and_ambiguous_passage(workspace):
    fastapi = pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from kakapo.studio.projects_api import make_router

    store, pid, cid = workspace
    clip = store.load(pid).clip(cid)
    _, other = store.add_clip(pid, clip.track, [clip.take], name="Another cut")
    app = fastapi.FastAPI()
    app.include_router(make_router(store.workspace))
    path = f"/api/projects/{pid}/clips/{cid}/review/"
    with TestClient(app) as client:
        before = deepcopy(store.load(pid))
        state = dict(take=clip.take, index=0)
        state["ticket"] = client.post(path + "inspect", json=state).json()["ticket"]
        for invalid in [dict(index=False), dict(index=-1), dict(example="1"), dict(example=99), dict(take="not-an-artifact")]:
            assert client.post(path + "listen", json=state | invalid).status_code == 400
        assert client.post(path.replace(f"/{cid}/", f"/{other.id}/") + "listen", json=state).status_code == 400
        sample = client.post(path + "listen", json=dict(state, corrected=True))
        assert sample.headers["cache-control"] == "no-store"
        assert sample.headers["content-type"] == "audio/wav"
        assert len(audio(sample.content)) == 8 * RATE
        assert store.load(pid) == before


def test_approve_one_passage_only_and_keep_other_guest_speech_bit_exact(workspace):
    store, pid, cid = workspace
    inspector = RecordingReview(store)
    original = store.load(pid).clip(cid)
    before = sf.read(store.artifacts.path(original.take))[0]
    inspection = inspector.request(pid, cid, "inspect", {"take": original.take})
    data = dict(take=original.take, ticket=inspection["ticket"], index=0, scope="passage", example=0)
    preview = audio(inspector.request(pid, cid, "listen", dict(data, corrected=True)))
    for changed in [dict(example=1), dict(scope="speaker"), dict(scope="all"), dict(example=False)]:
        with pytest.raises(ProjectError):
            inspector.request(pid, cid, "apply", data | changed)
    key = inspector.request(pid, cid, "apply", data)["take"]
    after = sf.read(store.artifacts.path(key))[0]
    np.testing.assert_array_equal(after[:round(2.6 * RATE)], before[:round(2.6 * RATE)])
    np.testing.assert_array_equal(after[round(4.7 * RATE):], before[round(4.7 * RATE):])
    offset = round(0.6 * RATE)
    np.testing.assert_array_equal(after[offset:offset + len(preview)], preview)
    assert np.abs(after - before).max() > 0.15


def test_a_concurrent_edit_during_measurement_cannot_publish_the_new_take(workspace, monkeypatch):
    store, pid, cid = workspace
    inspector = RecordingReview(store)
    original = store.load(pid).clip(cid)
    inspection = inspector.request(pid, cid, "inspect", {"take": original.take})
    data = dict(take=original.take, ticket=inspection["ticket"], index=0)
    inspector.request(pid, cid, "listen", dict(data, corrected=True))
    real = review.verify

    def meanwhile(*args):
        result = real(*args)
        store.change_clip(pid, cid, pan=0.5)
        return result

    monkeypatch.setattr(review, "verify", meanwhile)
    with pytest.raises(ProjectError, match="changed"):
        inspector.request(pid, cid, "apply", data)
    latest = store.load(pid).clip(cid)
    assert latest.pan == 0.5 and latest.takes == original.takes
    assert len(store.artifacts.keys()) == 2


@pytest.mark.parametrize("delta", [-0.20, 0, 0.02])
def test_uncertain_diarizer_transitions_leave_a_margin_on_both_sides(delta):
    x, turns = interview()
    turns[1]["start"] = 2.6 + delta
    with sf.SoundFile(io.BytesIO(wav(x))) as source:
        report, findings = review.inspect(source, review.Window.trimmed(source, {}), turns, 0, estimated=True)
        issue, = findings
        assert issue.examples()[0] >= round((2.6 + review.GUARD_S) * RATE)
        assert report["levels"]["Host"]["seconds"] <= 3.15 + 0.0001
        assert issue.examples()[1] > round(6.1 * RATE)  # The second handoff also lasts just 100 ms.


def test_saved_machine_transcript_keeps_the_handoff_guard_and_invalid_labels_leave_signal_visible(workspace):
    store, pid, cid = workspace
    clip = store.load(pid).clip(cid)
    scanner = RecordingReview(store)
    data = dict(take=clip.take)
    generated = dict(clip.checks["transcript"], by="local.asr")
    store.save_transcript(pid, cid, clip.take, generated)
    report = scanner.request(pid, cid, "inspect", data)
    assert report["issues"][0]["at_s"] == 2.95
    store.save_transcript(pid, cid, clip.take, dict(segments="missing"))
    report = scanner.request(pid, cid, "inspect", data)
    assert report["speakers"] == "invalid" and report["signal"]["seconds"] == 10
