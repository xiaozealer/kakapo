"""Checks against disposable WAVs. No external model, recording or network."""

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from kakapo.runtime import protocol
from kakapo.studio import chapter_review, listening, server
from tests.helpers import WorkspaceCase, clip, speech_engine


def audio(path, value=0.1):
    sf.write(path, np.full(16_000, value, dtype=np.float32), 16_000)


def fixture(folder):
    for name in ("host", "guest", "one", "two", "three"):
        audio(folder / (name + ".wav"))
    roles = ("host", "guest")
    bank = {name: [dict(id=name, audio=name + ".wav", text="I am in the studio.")] for name in roles}
    lines = [
        dict(id=str(i), key=name, voice=role, text="Hello.", res=dict(path=name + ".wav", ref_id=role))
        for i, (name, role) in enumerate(zip(("one", "two", "three"), ("host", "guest", "host"), strict=True))
    ]
    calls = []

    def run(plugin, op, items):
        names = [Path(x["audio"]).stem for x in items]
        calls.append((op, names))
        if op == "transcribe/1":
            return dict(items=[dict(ok=True, segments=[dict(text="Hello." if n != "two" else "I am in the studio.")]) for n in names])
        if op == "embed_speaker/1":
            return dict(items=[dict(ok=True, vector=[0, 1] if n in {"guest", "two", "three"} else [1, 0]) for n in names])
        raise AssertionError(op)

    installed = []
    plugin = SimpleNamespace(id="local")
    engine = SimpleNamespace(root=folder, bank=bank)
    project = object()

    def choose(op, needs, ready, p):
        assert p is project and ready == {"local"}
        return SimpleNamespace(plugin=SimpleNamespace(using=lambda _: plugin), variant="test")

    ex = SimpleNamespace(
        refresh=lambda: installed.append("refresh"), ready=lambda: {"local"}, local_choice=choose, pool=SimpleNamespace(run=run)
    )
    return ex, engine, lines, project, calls, installed


def test_same_decisions_one_embedding_per_reference_and_one_refresh(tmp_path):
    ex, e, lines, p, calls, refresh = fixture(tmp_path)
    old = deepcopy(lines)
    separate = [listening.inspect_line(ex, e, l, p, chapter=lines, include_emotion=False) for l in lines]
    calls.clear()
    refresh.clear()
    batch = list(chapter_review.inspect_chapter(ex, e, lines, p))
    assert [r["review"] for r in batch] == separate
    assert [r["state"] for r in batch] == ["checked"] * 3
    assert refresh == ["refresh"]
    assert [names for op, names in calls if op == "embed_speaker/1"] == [["one", "host", "guest"], ["two"], ["three"]]
    assert [i["code"] for r in batch for i in r["review"]["issues"]] == ["reference_audio", "cast"]
    assert old == lines
    assert not any(op == "emotion/1" for op, _ in calls)
    assert all(chapter_review.line_event(r)["complete"] for r in batch)


def test_replaced_reference_cache_does_not_outlive_a_file_or_pass(tmp_path):
    ex, e, lines, p, calls, _ = fixture(tmp_path)
    events = chapter_review.inspect_chapter(ex, e, lines, p)
    next(events)
    audio(tmp_path / "changed.wav", 0.3)
    (tmp_path / "changed.wav").replace(tmp_path / "guest.wav")
    next(events)
    assert calls[-1][1] == ["two", "guest"]
    next(events)
    assert calls[-1][1] == ["three"]
    next(chapter_review.inspect_chapter(ex, e, lines, p))
    assert calls[-1][1] == ["one", "host", "guest"]


def test_partial_checks_bad_audio_and_missing_takes_stay_separate(tmp_path):
    ex, e, lines, p, _, _ = fixture(tmp_path)
    ex.local_choice = lambda *_: None
    lines[1]["res"] = None
    (tmp_path / "three.wav").write_text("invalid audio")
    lines.append(dict(lines[0], res=dict(path="../other.wav")))
    results = [chapter_review.line_event(x) for x in chapter_review.inspect_chapter(ex, e, lines, p)]
    assert [r["state"] for r in results] == ["checked", "missing", "unavailable", "unavailable"]
    assert not results[0]["complete"]
    assert results[0]["missing"] == ["transcribe/1", "embed_speaker/1"]
    assert results[0]["coverage"] == ["signal", "artifacts"]


def test_invalid_cast_vector_is_incomplete_and_not_cached(tmp_path):
    ex, engine, lines, project, calls, _ = fixture(tmp_path)
    run = ex.pool.run

    def zero_once(plugin, op, items):
        reply = run(plugin, op, items)
        if op == "embed_speaker/1" and len(items) == 3:
            reply["items"][-1]["vector"] = [0, 0]
        return reply

    ex.pool.run = zero_once
    scan = chapter_review.inspect_chapter(ex, engine, lines, project)
    first = chapter_review.line_event(next(scan))
    assert not first["complete"] and first["missing"] == ["cast"]
    assert chapter_review.line_event(next(scan))["complete"]
    assert calls[-1][1] == ["two", "guest"]


def test_truncated_cast_anchor_is_never_cached_and_the_direct_comparison_survives(tmp_path):
    ex, engine, lines, project, calls, _ = fixture(tmp_path)
    run = ex.pool.run

    def partial(plugin, op, items):
        reply = run(plugin, op, items)
        if op == "embed_speaker/1" and len(items) == 3:
            reply["items"][-1]["flags"] = ["truncated"]
        return reply

    ex.pool.run = partial
    scan = chapter_review.inspect_chapter(ex, engine, lines, project)
    first = next(scan)["review"]
    assert first["missing"] == {"cast": "shorter_clip_needed"}
    assert "speaker" in first["checked"] and "cast" not in first["checked"]
    assert first["status"] == "partial"
    assert chapter_review.line_event(next(scan))["complete"]
    assert [names for op, names in calls if op == "embed_speaker/1"] == [
        ["one", "host", "guest"], ["one", "host"], ["two", "guest"]
    ]


def test_one_good_alternate_cannot_clear_the_other_missing_comparison(tmp_path):
    ex, engine, lines, project, _, _ = fixture(tmp_path)
    audio(tmp_path / "third.wav")
    engine.bank["third"] = [dict(id="third", audio="third.wav", text="A third speaker.")]
    lines[2]["voice"] = "third"
    lines[2]["res"]["ref_id"] = "third"
    run = ex.pool.run

    def incomplete(plugin, op, items):
        reply = run(plugin, op, items)
        if op == "embed_speaker/1":
            reply["items"][-1]["vector"] = [0, 0]
        return reply

    ex.pool.run = incomplete
    first = next(chapter_review.inspect_chapter(ex, engine, lines, project))["review"]
    assert first["status"] == "partial" and first["review"]["recommendation"] == "ask"
    for report in (first, first["review"]):
        assert report["missing"]["cast"] == "incomplete"
        assert "speaker" in report["checked"] and "cast" not in report["checked"]


def test_abstaining_acoustic_checks_cannot_clear_a_take(tmp_path):
    ex, e, lines, p, _, _ = fixture(tmp_path)
    line = lines[0]
    line["words"] = "whisper throughout"
    sf.write(tmp_path / "one.wav", np.full((16_000, 2), 0.1), 16_000)
    event = next(chapter_review.inspect_chapter(ex, e, lines, p))
    report = event["review"]
    assert set(report["checked"]) >= {"transcript", "speaker", "artifacts"}
    assert report["status"] == "partial" and report["review"]["recommendation"] == "ask"
    row = chapter_review.line_event(event)
    assert not row["complete"] and row["missing"] == ["whisper"]
    line["words"] = "whispering, soft and close"
    assert chapter_review.line_event(next(chapter_review.inspect_chapter(ex, e, lines, p)))["missing"] == ["whisper"]
    line["words"] = "begins in a whisper, then calls out"
    assert chapter_review.line_event(next(chapter_review.inspect_chapter(ex, e, lines, p)))["complete"]
    sf.write(tmp_path / "one.wav", np.full(900, 0.1), 16_000)
    event = next(chapter_review.inspect_chapter(ex, e, lines, p))
    assert event["review"]["status"] == "partial"
    assert chapter_review.line_event(event)["missing"] == ["artifacts"]


def test_replaced_take_during_a_scan_is_flagged(tmp_path):
    ex, e, lines, p, _, _ = fixture(tmp_path)

    def replace(*args):
        audio(tmp_path / "new.wav")
        (tmp_path / "new.wav").replace(tmp_path / "one.wav")
        return {"items": []}

    ex.pool.run = replace
    row = next(chapter_review.inspect_chapter(ex, e, lines, p))
    assert row["state"] == "changed" and "review" not in row


def test_stream_does_not_claim_completion_after_an_edit_or_cancel(tmp_path):
    ex, e, lines, p, calls, _ = fixture(tmp_path)
    newer = deepcopy(lines)
    newer[1]["key"] = "other"
    shelf = SimpleNamespace(view=lambda *_: (newer, {}))
    flow = SimpleNamespace(engine=e, plans=ex, shelf=shelf)

    def events():
        return [json.loads(line) for line in chapter_review.stream(flow, "book", 1, lines, p)]

    assert events()[-1] == dict(state="changed")

    def cancel(*_):
        raise protocol.Cancelled("stop")

    ex.pool.run = cancel
    assert events() == [dict(state="start", total=3), dict(state="stopped")]
    calls.clear()
    feed = chapter_review.stream(flow, "book", 1, lines, p)
    next(feed)
    feed.close()
    assert not calls


def test_stream_rechecks_earlier_takes_and_voice_references_before_completing(tmp_path):
    ex, engine, lines, project, _, _ = fixture(tmp_path)
    flow = SimpleNamespace(engine=engine, plans=ex, shelf=SimpleNamespace(view=lambda *_: (lines, {})))
    for name in ("one.wav", "host.wav"):
        scan = chapter_review.stream(flow, "book", 1, lines, project)
        assert json.loads(next(scan))["state"] == "start"
        assert json.loads(next(scan))["state"] == "checked"
        audio(tmp_path / "rewrite.wav", 0.4)
        (tmp_path / "rewrite.wav").replace(tmp_path / name)
        assert json.loads(list(scan)[-1]) == {"state": "changed"}


class TestChapterScan(WorkspaceCase):
    def test_standalone_chapter_is_read_only_and_unrecorded_lines_are_incomplete(self):
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")]})
        with TestClient(server.create_app(speech_engine(self), line_checker=None)) as client:
            url = "/api/books/000000000000/chapters/1"
            audio(Path(self.ws) / "room.wav", 0)
            lines = [dict(text="Hello.", voice="NARRATOR", res=dict(path="room.wav", dur=1)), dict(text="Bye.", voice="NARRATOR")]
            assert client.put(url + "/lines", json=dict(lines=lines, text="Hello. Bye.")).is_success
            before = client.get(url).json()
            rows = [json.loads(event) for event in client.post(url + "/review").iter_lines()]
            assert [r["state"] for r in rows] == ["start", "checked", "missing", "complete"]
            assert rows[1]["issues"][0]["code"] == "silent"
            after = client.get(url).json()
            assert (before["lines"], before["text"]) == (after["lines"], after["text"])

    def test_reads_current_book_without_writing_takes_or_preferences(self):
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")]})
        e = speech_engine(self)
        with TestClient(server.create_app(e, line_checker=None)) as client:
            raw = b"# Journey\n\nA story.\n"
            bid = client.post("/api/books", files={"file": ("one.md", raw, "text/markdown")}).json()["id"]
            url = f"/api/books/{bid}/chapters/1"
            audio(Path(self.ws) / "test.wav", 0)
            lines = [
                dict(text="First.", voice="NARRATOR", label="NARRATOR", res=dict(path="test.wav", dur=1)),
                dict(text="Next.", voice="NARRATOR", label="NARRATOR"),
            ]
            assert client.put(url + "/lines", json=dict(lines=lines)).is_success
            before = client.get(url).json()["lines"]
            with patch.object(e, "synth", side_effect=AssertionError("scan must never render")):
                reply = client.post(url + "/review")
            assert reply.is_success and reply.headers["cache-control"] == "no-store"
            stream = [json.loads(event) for event in reply.iter_lines()]
            assert [r["state"] for r in stream] == ["start", "checked", "missing", "complete"]
            assert stream[1]["issues"][0]["code"] == "silent"
            assert not any("ticket" in r or "repair" in r for r in stream)
            assert client.get(url).json()["lines"] == before
            assert client.post(url[:-1] + "99/review").status_code == 404
