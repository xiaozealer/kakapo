"""Splitting a text into lines never casts by itself: voices are given by hand, or by /api/cast when the user asks."""
import importlib.util
import os
import unittest
from unittest import mock

from tests.helpers import WorkspaceCase, clip, speech_engine

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class SplitDoesNotCastTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": [clip("m1")]})
        self.write_json("clone/bank/voice_cards.json", {"阿明": {"profile": {}, "sound": {}}})
        self.server = server
        self.engine = speech_engine(self, start=True)
        self.client = TestClient(server.create_app(self.engine))
        self.write_json(os.path.relpath(self.engine.cast_map, self.ws), {"老周": {"voice": "阿明", "reason": "cast in an earlier chapter", "note": ""}})

    def tearDown(self):
        self.client.close()
        self.engine.close()
        super().tearDown()

    def test_a_split_leaves_new_characters_to_the_narrator(self):
        lines = [{"label": "NARRATOR", "voice": "NARRATOR", "text": "老周说："}, {"label": "老周", "voice": "NARRATOR", "text": "走吧。"}, {"label": "阿明", "voice": "阿明", "text": "好。"}]
        with mock.patch.object(self.server.llm, "ready", lambda: True), mock.patch.object(self.server.script, "split_text", return_value=(lines, "llm")), \
                mock.patch.object(self.server.script.casting, "cast") as cast:
            r = self.client.post("/api/parse", json={"text": "老周说：“走吧。”“好。”", "voices": ["阿明"]}).json()
            self.assertFalse(cast.called)  # the LLM is not asked to cast
            self.assertEqual(([l["voice"] for l in r["lines"]], r["unknown"], r["cast"]), (["NARRATOR", "NARRATOR", "阿明"], ["老周"], {}))  # nor is an earlier chapter's choice applied
            cast.return_value = {"老周": {"voice": "阿明", "reason": "fits", "note": ""}}
            again = self.client.post("/api/cast", json={"lines": r["lines"]}).json()  # casting when the user asks for it
            self.assertEqual((again["voices"], cast.called), (["NARRATOR", "阿明", "阿明"], True))


if __name__ == "__main__":
    unittest.main()
