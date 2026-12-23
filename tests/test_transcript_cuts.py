"""Transcript edits should be reversible even after saving, switching takes and reopening the project."""

import io
from copy import deepcopy
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from kakapo.project import archive
from kakapo.project.model import Clip
from kakapo.project.store import LOCKED, ProjectStore
from kakapo.runtime import policy
from kakapo.studio import transcript_edit as edit
from kakapo.studio import transcript_session as session

RATE = 24000


def recording():
    return [
        dict(id="a", text="You said.", start=0.1, end=1.0, speaker="host"),
        dict(id="b", text="Um.", start=1.4, end=1.7, speaker="guest"),
        dict(id="c", text="No, it was fifteen.", start=2, end=3, speaker="guest"),
        dict(id="d", text="I heard you.", start=3.4, end=4.2, speaker="host"),
        dict(id="e", text="I heard you.", start=4.6, end=5.4, speaker="host"),
        dict(
            id="f",
            text="Do you, do you agree?",
            start=5.8,
            end=7.5,
            speaker="host",
            words=[dict(text=w, start=a, end=b) for w, a, b in [("Do", 5.8, 6.0), ("you", 6.0, 6.3), ("do", 6.6, 6.8), ("you", 6.8, 7), ("agree", 7.0, 7.5)]],
        ),
        dict(id="g", text="Not really.", start=9.3, end=10.2, speaker="guest"),
    ]


def example():
    return Clip("c", "t", takes=["source"], checks=dict(transcript=dict(take="source", segments=recording())))


def test_candidates_are_advisory_and_remap_retained_dialogue():
    clip = example()
    original = deepcopy(clip)
    hints = edit.suggestions(clip)
    assert [(h["segment"], h["kind"]) for h in hints] == [("b", "filler"), ("d", "duplicate"), ("f", "restart"), ("g", "pause")]
    plan = edit.plan(clip, remove=["b", "d"], restarts=["f"], pauses=["g"])
    assert [c["text"] for c in plan["cuts"]] == ["Um.", "I heard you.", "Do you", ""]
    mapping = edit.source_map(plan, RATE, 11 * RATE)
    after = edit.remap(plan, mapping, RATE)
    assert [r["text"] for r in after] == ["You said.", "No, it was fifteen.", "I heard you.", "do you agree?", "Not really."]
    assert after[3]["words"][0]["text"] == "do"
    assert after[3]["start"] == after[3]["words"][0]["start"]
    assert after[4]["start"] - after[3]["end"] == pytest.approx(0.52)
    assert after[-1]["speaker"] == "guest"
    assert original == clip
    clip.checks["transcript"]["segments"][4]["speaker"] = "guest"
    assert not any(h["kind"] == "duplicate" for h in edit.suggestions(clip))


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"remove": ["missing"]},
        {"remove": ["b", "b"]},
        {"remove": ["a"]},
        {"remove": ["g"]},
        {"remove": ["g"], "pauses": ["g"]},
        {"pauses": ["d"]},
        {"restarts": ["d"]},
        {"remove": ["e"], "restarts": ["f"]},
        {"remove": "b"},
    ],
)
def test_reject_ambiguous_cuts(bad):
    with pytest.raises(ValueError):
        edit.plan(example(), **bad)


def test_stale_malformed_or_overlapping_transcript():
    for attr in ("start_s", "end_s", "fade_out_s"):
        c = example()
        c.trim[attr] = 1
        with pytest.raises(ValueError, match="untrimmed"):
            edit.plan(c, remove=["b"])
    for change in [dict(id="a"), dict(id=None), dict(start=float("nan")), dict(start=True), dict(end="bad"), dict(end=2.1), dict(start=1.03)]:
        c = example()
        c.checks["transcript"]["segments"][1].update(change)
        with pytest.raises(ValueError):
            edit.plan(c, remove=["b"])
    c = example()
    c.checks["transcript"]["segments"][5]["words"][2]["text"] = "Don't"
    with pytest.raises(ValueError):
        edit.plan(c, restarts=["f"])
    with pytest.raises(ValueError):
        edit.source_map(edit.plan(example(), remove=["b"]), RATE, RATE)


def test_short_words_can_share_a_frame_but_cannot_justify_a_restart():
    c = example()
    rows = c.checks["transcript"]["segments"]
    rows[0]["words"] = [dict(start=0.4, end=0.4, text="You")]
    rows[5]["words"][0]["end"] = rows[5]["words"][0]["start"]
    assert not any(h["kind"] == "restart" for h in edit.suggestions(c))
    with pytest.raises(ValueError):
        edit.plan(c, restarts=["f"])
    view = edit.plan(c, remove=["b"])
    assert edit.remap(view, edit.source_map(view, RATE, RATE * 11), RATE)[0] == rows[0]


def test_small_audition_is_exact_slice_of_full_output_across_block_boundaries():
    rate = 44100
    data = np.random.default_rng(35).normal(size=(180000, 2)).astype("float32")
    spans = [dict(start=0, end=65540, dest=0), dict(start=75540, end=180000, dest=65540)]
    untouched = data.copy()
    y = edit.splice(data, spans, rate)
    assert np.array_equal(data, untouched)
    for a, b in [(0, 1), (65465, 65880), (65540, 65590), (61500, 133000)]:
        z = np.concatenate(list(edit.blocks(lambda offset, count: data[offset : offset + count].copy(), spans, rate, a, b)))
        np.testing.assert_array_equal(z, y[a:b])
    assert not y[65539:65541].any()
    n = round(rate * 0.012)
    np.testing.assert_array_equal(y[: 65540 - n], data[: 65540 - n])
    np.testing.assert_array_equal(y[65540 + n :], data[75540 + n :])


@pytest.fixture
def project(tmp_path):
    store = ProjectStore(tmp_path)
    p = store.create("Studio interview")
    _, t = store.add_track(p.id, "Conversation", layout="flow")
    samples = np.random.default_rng(83).uniform(-0.4, 0.4, size=(11 * RATE, 2)).astype("float32")
    src = tmp_path / "speech.wav"
    sf.write(src, samples, RATE, subtype="PCM_24")
    key = store.artifacts.put(src)
    _, c = store.add_clip(p.id, t.id, [key], name="Interview")
    store.add_clip(p.id, t.id, [key], name="Credits")
    store.change_clip(p.id, c.id, checks=dict(transcript=dict(take=key, segments=recording(), lang="en", by="pilot", artifact="source-text")))
    return store, p.id, c.id, key


def test_real_approval_provenance_and_undo(project, tmp_path):
    store, pid, cid, key = project

    def edit_req(action, **extra):
        return session.request(store, pid, cid, action, dict(body, **extra))

    original = store.load(pid)
    body = dict(take=key)
    info = edit_req("inspect")
    assert info["ripple"] and len(info["segments"]) == 7
    body.update(revision=info["revision"], remove=["b", "d"], restarts=["f"], pauses=["g"])
    peek = edit_req("preview")
    assert len(peek["cuts"]) == 4
    body["approval"] = peek["approval"]
    heard = edit_req("listen", index=1)
    assert store.load(pid).to_dict() == original.to_dict()
    assert len(list(store.artifacts.records())) == 1
    with pytest.raises(ValueError):
        edit_req("listen", index=-1)
    with pytest.raises(ValueError):
        edit_req("apply", remove=["b"])
    saved = edit_req("apply")
    new = store.load(pid)
    edited = new.clip(cid)
    assert edited.takes == [key, saved["take"]] and edited.chosen == 1
    tr = edited.checks["transcript"]
    assert "artifact" not in tr and tr["source_map"]["source"] == key and tr["take"] == edited.take
    assert new.clip("c2") == original.clip("c2")
    actual, rate = sf.read(store.artifacts.path(edited.take))
    excerpt, sr = sf.read(io.BytesIO(heard))
    assert sr == rate == RATE
    center = round(peek["cuts"][1]["join_s"] * rate)
    np.testing.assert_array_equal(actual[max(0, center - rate * 3) : center + rate * 3], excerpt)
    assert len(actual) == round(peek["after_s"] * rate)
    rec = store.artifacts.record(edited.take)
    assert rec["inputs"] == [key] and rec["licence"] == store.artifacts.record(key)["licence"]
    assert not policy.check_project(new, store.artifacts, policy="commercial-safe")["ok"]
    with pytest.raises(ValueError):
        edit_req("apply")
    _, restored = store.choose_take(pid, cid, saved["previous"])
    assert restored.checks["transcript"] == original.clip(cid).checks["transcript"]
    _, redone = store.choose_take(pid, cid, 1)
    assert redone.checks["transcript"] == tr
    out = tmp_path / "episode.vsproj"
    archive.write(pid, store, store.artifacts, out)
    another = ProjectStore(tmp_path / "empty")
    archive.read(out, another, another.artifacts)
    restored = another.choose_take(another.list()[0].id, cid, 0)[1]
    assert restored.checks["transcript"]["segments"] == recording()
    pid2 = another.list()[0].id
    info2 = session.request(another, pid2, cid, "inspect", {"take": key})
    assert info2["previous"] == dict(remove=["b", "d"], restarts=["f"], pauses=["g"])
    with pytest.raises(ValueError, match="Preview"):
        session.request(another, pid2, cid, "apply", dict(info2["previous"], take=key, revision=info2["revision"]))
    another.save_transcript(pid2, cid, key, dict(segments=recording(), by="new"))
    assert session.request(another, pid2, cid, "inspect", {"take": key})["previous"] is None


def test_late_transcript_belongs_to_the_take_heard_and_does_not_break_undo(project):
    store, pid, cid, key = project
    revision = session.request(store, pid, cid, "inspect", {"take": key})["revision"]
    args = dict(take=key, revision=revision, remove=["b"])
    args["approval"] = session.request(store, pid, cid, "preview", args)["approval"]
    edited = session.request(store, pid, cid, "apply", args)["take"]
    store.save_transcript(pid, cid, key, dict(segments=recording(), by="late"))
    p = store.load(pid)
    c = p.clip(cid)
    assert c.checks["transcript"]["take"] == edited
    assert c.checks["transcript"]["by"] != "late"
    assert "transcript_history" not in store.view(p)["clips"][cid]["checks"]
    assert c.checks["transcript_history"][key]["by"] == "late"
    store.save_transcript(pid, cid, edited, dict(segments=c.checks["transcript"]["segments"], by="revised"))
    undo = dict(take=edited, source=key)
    with pytest.raises(ValueError, match="changed"):
        session.request(store, pid, cid, "undo", dict(undo, source="unrelated"))
    assert session.request(store, pid, cid, "undo", undo)["take"] == key
    assert store.load(pid).clip(cid).checks["transcript"]["by"] == "late"
    with pytest.raises(ValueError, match="changed"):
        session.request(store, pid, cid, "undo", undo)
    assert store.choose_take(pid, cid, 1)[1].checks["transcript"]["by"] == "revised"
    with pytest.raises(ValueError, match="no longer available"):
        store.save_transcript(pid, cid, "gone", dict(segments=recording()))


def test_a_removed_passage_asks_for_a_check_unless_it_is_redundant_by_structure():
    """No word list decides what matters: any language's removed passage is checked; pauses, restarts,
    fillers and repeats of the next segment are not."""
    rows = [dict(id="a", start=0., end=1., text="Bonjour.", speaker="A"), dict(id="b", start=1.2, end=1.5, text="Um.", speaker="A"),
            dict(id="c", start=1.7, end=3., text="On se voit demain.", speaker="A"), dict(id="d", start=3.2, end=4.5, text="On se voit demain.", speaker="A"),
            dict(id="e", start=4.7, end=6., text="À plus.", speaker="A"), dict(id="f", start=6.2, end=7., text="Salut.", speaker="A")]
    clip = SimpleNamespace(id="x", take="t", trim={}, checks={"transcript": dict(take="t", segments=rows)})
    for remove, expected in ((["b"], False), (["c"], False), (["e"], True), (["d"], True)):
        cut, = edit.plan(clip, remove=remove)["cuts"]
        assert cut["attention"] is expected, remove


def test_http_stale_take_transcript_and_locked_track(project):
    app = pytest.importorskip("fastapi").FastAPI()
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from kakapo.studio.projects_api import make_router

    store, pid, cid, key = project
    app.include_router(make_router(store.workspace))
    base = f"/api/projects/{pid}/clips/{cid}/transcript/"
    with TestClient(app) as client:

        def send(action, code=200, **extra):
            r = client.post(base + action, json=dict(body, **extra))
            assert r.status_code == code
            return r

        body = dict(take=key)
        body.update(revision=send("inspect").json()["revision"], remove=["c"])
        send("apply", 400)
        peek = send("preview").json()
        cut = peek["cuts"][0]
        assert cut["attention"] and cut["segments"] == ["c"]
        assert cut["text"] and cut["marks"] == []  # no keyword highlights: the whole passage is shown
        body["approval"] = peek["approval"]
        assert send("listen", index=0).headers["content-type"] == "audio/wav"
        send("apply", 400)
        send("apply", 400, confirm=1)
        send("preview", 400, take="wrong")
        p = store.load(pid)
        p.clip(cid).checks["transcript"]["segments"][2]["text"] = "Fifty."
        store.save(p)
        send("apply", 400, confirm=True)
        p.track(p.clip(cid).track).extra[LOCKED] = "Narration is locked."
        store.save(p)
        assert "locked" in send("inspect", 400).json()["detail"]
        assert len(store.load(pid).clip(cid).takes) == 1
