"""POST /api/direct follows what the speech model in use declares, and still answers a page that knows only words and clips."""

from unittest import mock

import pytest

from kakapo.services import speak
from tests.helpers import WorkspaceCase, clip, speech_engine

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

LINES = [{"label": "Ann", "voice": "Ann", "text": "Who is there?"}]


class DirectApiTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.server = server
        self.write_json("clone/bank/bank.json", {"Ann": [clip("a1")]})  # no measured delivery: no clip to copy
        self.engine = speech_engine(self)
        self.client = TestClient(server.create_app(self.engine))
        self.addCleanup(self.engine.close)
        self.addCleanup(self.client.close)
        self.asked = []
        self.start(mock.patch.object(server.llm, "ready", lambda: True))
        self.start(mock.patch.object(server.director.llm, "ask", self.ask))

    def start(self, patch):
        patch.start()
        self.addCleanup(patch.stop)

    def ask(self, prompt, schema, max_tokens=0):
        fields = schema["properties"]
        self.asked.append(fields)
        if "summary" in fields:
            return {"summary": "A visitor at night.", "tone": "tense", "characters": []}
        return {n: {"mood": "fearful", "strength": "strong", "words": "afraid", "sound": "sigh"} if n.isdigit() else "a knock" for n in fields}

    def direct(self, facts, **request):
        with mock.patch.object(self.engine.speech, "facts", lambda *a: {**speak.no_facts("x"), **facts}):
            return self.client.post("/api/direct", json={"lines": LINES, "nums": [1], **request})

    def test_the_mode_is_the_speech_models(self):
        for facts, key in ((dict(direct="words", words=True), "words"), (dict(direct="mood", mood=True), "mood"),
                           (dict(direct="clips", delivery=True, mood=True), "mood")):  # clips: a voice without one takes the mood
            answer = self.direct(facts).json()
            self.assertEqual(answer["mode"], facts["direct"])
            self.assertIn(answer["sheets"]["1"][key], ("afraid", "fearful"))
            self.assertEqual(answer["story"]["tone"], "tense")

    def test_an_older_page_says_clips_for_every_model_not_directed_in_words(self):
        answer = self.direct(dict(direct="mood", mood=True, strength=True), mode="clips").json()
        self.assertEqual((answer["mode"], answer["sheets"]["1"]["mood"], answer["sheets"]["1"]["mood_strength"]), ("mood", "fearful", 0.9))

    def test_a_model_without_controls_needs_no_chat_model(self):
        with mock.patch.object(self.server.llm, "ready", side_effect=AssertionError("chat model asked for")):
            for request in ({}, {"mode": "clips"}):
                answer = self.direct({}, **request)
                self.assertEqual((answer.status_code, answer.json()["sheets"], answer.json()["mode"]), (200, {}, ""))
        self.assertEqual(self.asked, [])

    def test_words_and_other_modes_are_not_mixed_up(self):
        words, moods = dict(direct="words", words=True), dict(direct="mood", mood=True)
        for facts, mode in ((words, "clips"), (words, "mood"), (moods, "words"), ({}, "words"), (moods, "loud"), ({}, "loud"), (moods, "")):
            self.assertEqual(self.direct(facts, mode=mode).status_code, 400, (facts, mode))
        self.assertEqual(self.asked, [])

    def test_only_the_sounds_the_model_makes_are_offered(self):
        for sounds in ([], ["sigh"]):
            answer = self.direct(dict(direct="words", words=True, sounds=sounds), mode="words").json()
            self.assertEqual(answer["sheets"]["1"]["sound"], "sigh" if sounds else "none")
            self.assertEqual("sound" in self.asked[-1]["1"]["properties"], bool(sounds))
