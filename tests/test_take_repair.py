"""Exercise correction previews against a disposable chapter, with no model weights."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from kakapo import audio_review, books
from kakapo.studio import listening, server, take_repair
from tests.helpers import WorkspaceCase, clip, speech_engine


def test_legacy_soft_reading_without_a_words_field_keeps_its_review():
    facts = SimpleNamespace(facts=lambda: {"words": True})
    engine = SimpleNamespace(speech=facts, direction=1)
    repairs = take_repair.TakeRepairs(SimpleNamespace(engine=engine, shelf=None), None)
    original = SimpleNamespace(line=dict(id="a", req=dict(text="Stay.", voice="Nora")), audio=dict(ref_id="n1"))
    report = dict(status="check", checked=["whisper", "speaker", "transcript"],
                  issues=[dict(code="script_whisper")], manuscript_cue={"line": 1})
    assert repairs._proposal(("book", 1, 0), original, report, None, {}) is None


def test_incomplete_support_reference_history_does_not_offer_a_new_pair(tmp_path):
    first = tmp_path / "first.wav"
    first.write_bytes(b"test")
    engine = SimpleNamespace(ref_clips=2, root=tmp_path, speech=SimpleNamespace(facts=lambda: {"reference_pair": True}),
                             bank={"Nora": [clip("n1", audio=str(first))]})
    original = SimpleNamespace(line=dict(voice="Nora", text="Stay."), audio=dict(ref_id="n1", more_refs=[None]))
    assert take_repair.Support.available(engine, original) == ()


def test_only_concrete_failures_offer_an_action():
    text = "When did we get here?"
    actual = dict(text=text, words=text)
    facts = dict(words=True, takes=True)
    for code in ("words", "pause", "rushed", "voice", "cast", "delivery", "saturation"):
        report = dict(status="check", checked=["signal", "transcript"], issues=[dict(code=code)])
        assert take_repair.proposal(actual, report, facts) is None
    for code in ("reference_audio", "repeated_line"):
        report = dict(status="check", checked=["signal", "transcript"], issues=[dict(code=code)])
        assert take_repair.proposal(actual, report, facts) == "remove_copy"
        assert take_repair.proposal(dict(actual, words="firm"), report, facts) is None
        assert take_repair.proposal(dict(actual, mood="sad"), report, facts) is None
        assert take_repair.proposal(actual, report, {}) is None
    fault = dict(status="retry", checked=["signal"], issues=[dict(code="silent")])
    assert take_repair.proposal(actual, fault, facts) == "new_take"
    assert take_repair.proposal(dict(actual, take=99), fault, facts) is None
    assert take_repair.proposal(actual, fault, dict(takes=False)) is None
    original = dict(req=dict(actual, take=2))
    changed = take_repair.corrected(original, "new_take")
    assert changed["req"] == dict(actual, take=3) and changed["take"] == 3 and original["req"]["take"] == 2


@pytest.mark.parametrize("config", [{"text": "Hello."}, {"text": "Hello.", "words": "Hello."}, {"text": "Hello.", "mood": "auto"}])
def test_no_delivery_classifier_without_a_target(config):
    assert not listening.needs_delivery(config)
    assert listening.needs_delivery(dict(config, words="Bright and quick"))
    assert listening.needs_delivery(dict(config, sheet=dict(mood="sad")))
    assert listening.needs_delivery(dict(config, delivery_id="x"))


def test_named_mood_matches_the_actual_performance_controls():
    line = dict(text="Keep walking.", mood="auto", sheet={"mood": "sad"})
    assert listening.mood_target(line) == "sad"
    assert listening.mood_target(dict(line, req={"mood": "happy"})) == "happy"
    directions = dict(line, words="whisper throughout", sheet={"mood": "neutral", "words": "whisper throughout"})
    assert listening.needs_delivery(directions)
    assert listening.mood_target(directions) is None
    assert listening.mood_target(dict(directions, words="")) is None
    assert listening.mood_target(dict(directions, words="quiet and urgent", mood="happy")) is None


def test_an_unavailable_or_changed_reviewer_cannot_clear_a_candidate():
    before = dict(checked=["signal", "transcript", "cast"], models={"transcribe/1": "A"})
    passed = dict(before, status="pass", missing={}, checked=before["checked"] + ["speaker"])
    assert take_repair.cleared(before, passed)
    for issue in (
        dict(missing={"cast": "missing"}),
        dict(models={"transcribe/1": "B"}),
        dict(checked=["transcript", "speaker"]),
        dict(status="partial"),
        dict(status="check"),
    ):
        assert not take_repair.cleared(before, dict(passed, **issue))


class TestTakeRepair(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1"), clip("n2")]})
        self.engine = speech_engine(self, "drama3")
        self.engine.ref_clips = 1
        self.engine.direction = 1.0
        self.client = TestClient(server.create_app(self.engine, line_checker=None))
        self.addCleanup(self.client.close)
        content = b"# The light\n\nCan you see the light?\n"
        book = self.client.post("/api/books", files={"file": ("pass.md", content, "text/markdown")}).json()
        self.url = f"/api/books/{book['id']}/chapters/1"
        self.model_calls = []
        self.bad = False

        def inspect(_, engine, line, project, *, chapter, include_emotion):
            self.model_calls.append((line["text"], include_emotion))
            text = line["text"]
            signal = audio_review.measure(Path(engine.root) / line["res"]["path"])
            heard = text + text if line["req"]["words"] == text or self.bad else text
            result = audio_review.review(signal, text, heard=heard, similarity=0.91)
            models = {"transcribe/1": "local", "embed_speaker/1": "local"}
            if include_emotion:
                models["emotion/1"] = "local"
            return dict(result, missing={}, models=models, heard=heard, emotion_deferred=not include_emotion)

        mock = patch.object(listening, "inspect_line", inspect)
        mock.start()
        self.addCleanup(mock.stop)
        lines = []
        for text in ("Listen.", "Can you see the light?", "Yes."):
            words = text if text.startswith("Can") else None
            req = dict(text=text, voice="NARRATOR", mood="auto", words=words, ref_id="n1")
            response = self.client.post("/api/tts", json=req)
            assert response.is_success, response.text
            lines.append(dict(req, req=req, label="NARRATOR", sheet=dict(words=words or ""), res=response.json()))
        assert self.client.put(self.url + "/lines", json=dict(lines=lines)).is_success
        self.start = self.current()

    def current(self):
        return self.client.get(self.url).json()["lines"]

    def send(self, choice, ticket="", index=1, expected=200, **extra):
        row = self.current()[index]
        body = dict(choice=choice, ticket=ticket, index=index, key=row["key"], path=row["res"]["path"], **extra)
        response = self.client.post(self.url + "/listen", json=body)
        assert response.status_code == expected, response.text
        return response.json()

    def offer(self, **kwargs):
        review = self.send("review", **kwargs)
        assert review["repair"]["action"] == "remove_copy"
        return review["repair"]["ticket"]

    def test_standalone_chapter_repair_preserves_manuscript_and_refuses_book_feedback(self):
        self.url = f"/api/books/{books.OWN}/chapters/1"
        manuscript = "Listen. Can you see the light? Yes."
        response = self.client.put(self.url + "/lines", json=dict(lines=self.start, text=manuscript))
        assert response.is_success, response.text
        before = self.current()
        for action in ("notes", "accept", "reject", "compare", "correct", "save_pair", "withdraw_pair"):
            self.send(action, expected=400)
        proposed = self.send("preview_repair", self.offer())
        assert self.current() == before
        selected = self.send("select_repair", proposed["ticket"])
        assert [i for i, row in enumerate(self.current()) if row != before[i]] == [1]
        assert self.client.get(self.url).json()["text"] == manuscript
        self.send("select_repair", selected["ticket"])
        assert self.current() == before
        assert self.client.get(self.url).json()["text"] == manuscript

    def test_preview_selection_and_undo_only_touch_the_faulty_line(self):
        assert "repair" not in self.send("review", index=0)
        key = self.offer()
        self.send("preview_repair", key, index=2, expected=409)
        proposed = self.send("preview_repair", key)
        assert self.current() == self.start
        assert proposed["review"]["status"] == "pass"
        assert all(not scored for text, scored in self.model_calls)
        self.send("preview_repair", key, expected=409)
        selected = self.send("select_repair", proposed["ticket"])
        changed = self.current()
        assert [i for i, (a, b) in enumerate(zip(self.start, changed)) if a != b] == [1]
        old, new = self.start[1], changed[1]
        assert new["id"] == old["id"]
        assert new["words"] is None and new["sheet"]["words"] == ""
        assert new["req"] == dict(old["req"], words=None)
        assert selected["key"] == books.line_key(new["req"]) == new["key"]
        assert new["res"]["path"] != old["res"]["path"]
        assert len(self.send("compare")["alternatives"]) == 1
        self.send("select_repair", proposed["ticket"], expected=409)
        restored = self.send("select_repair", selected["ticket"])
        assert not restored["ticket"]
        assert self.current() == self.start
        self.send("select_repair", selected["ticket"], expected=409)

    def test_requesting_emotion_retains_it_in_both_checks(self):
        preview = self.send("preview_repair", self.offer(with_emotion=True))
        assert preview["ticket"]
        assert self.model_calls == [(self.start[1]["text"], True)] * 2

    def test_refuse_changed_model_settings_or_line(self):
        key = self.offer()
        self.engine.seed += 1
        self.send("preview_repair", key, expected=409)
        assert self.current() == self.start
        self.engine.seed -= 1
        approved = self.send("preview_repair", self.offer())["ticket"]
        changed = self.current()
        changed[1]["label"] = "Different role"
        assert self.client.put(self.url + "/lines", json=dict(lines=changed)).is_success
        self.send("select_repair", approved, expected=409)
        assert self.current()[1]["label"] == "Different role"

    def test_reject_if_review_still_hears_repeated_speech(self):
        key = self.offer()
        self.bad = True
        candidate = self.send("preview_repair", key)
        assert candidate["ticket"] is None and candidate["review"]["status"] == "check"
        self.send("select_repair", key, expected=409)
        assert self.current() == self.start

    def test_removed_voice_clip_invalidates_preview(self):
        key = self.send("preview_repair", self.offer())["ticket"]
        removed = self.client.post("/api/refs/remove", json=dict(voice="NARRATOR", ref_id="n1"))
        assert removed.is_success
        self.send("select_repair", key, expected=409)
        assert [x["key"] for x in self.current()] == [x["key"] for x in self.start]

    def test_undo_still_restores_the_cached_recording_after_a_bank_change(self):
        key = self.send("preview_repair", self.offer())["ticket"]
        undo = self.send("select_repair", key)["ticket"]
        self.engine.remove_clip("NARRATOR", "n1")
        self.send("select_repair", undo)
        assert self.current()[1]["res"]["path"] == self.start[1]["res"]["path"]

    def test_recast_neighbor_invalidates_preview(self):
        key = self.send("preview_repair", self.offer())["ticket"]
        chapter = self.current()
        chapter[2]["voice"] = chapter[2]["req"]["voice"] = "Someone else"
        chapter[2].pop("res")
        assert self.client.put(self.url + "/lines", json=dict(lines=chapter)).is_success
        self.send("select_repair", key, expected=409)
        assert self.current()[2]["voice"] == "Someone else"

    def test_recheck_the_preview_audio_on_selection(self):
        proposed = self.send("preview_repair", self.offer())
        before = {str((Path(self.ws) / r["res"]["path"]).resolve()) for r in self.start}
        (candidate,) = (p for p in Path(self.engine.cache).glob("sp_*.wav") if str(p.resolve()) not in before)
        candidate.write_bytes(b"changed")
        self.send("select_repair", proposed["ticket"], expected=409)
        assert self.current() == self.start
