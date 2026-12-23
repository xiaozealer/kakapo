"""VoxCPM2 rarely follows a line's mood (docs/VERIFIED.md, 2026-12-07): the studio says so at the mood control, and the
plugin's manifest says so. Reads index.html and the manifest only (no browser, no model)."""

import json
import re
import tomllib
import unittest
from pathlib import Path

from kakapo.runtime import manifest
from tests.test_studio_timeline import TABLE, page

NOTE = "VoxCPM2 rarely follows a mood: in our test a mood was heard no more often than in plain lines. IndexTTS 2.0 follows moods more closely."
VOX = Path(__file__).resolve().parents[1] / "src/kakapo/plugins/openbmb.voxcpm2/plugin.toml"


class MoodNote(unittest.TestCase):
    def setUp(self):
        self.src = page()

    def test_the_note_is_shown_at_the_mood_for_voxcpm2_only(self):
        m = re.search(r"const moodHint = l => (.*?);\n", self.src, re.S)
        self.assertIsNotNone(m)
        body = m.group(1)
        self.assertIn('modelNote("mood")', body)  # the sentence the model's manifest gives for its mood ([op.notes] mood), not its name
        self.assertIn("hasMood(l)", body)  # a line with a mood asked of the model, not auto or neutral
        self.assertIn("!l.delivery_id", body)  # a delivery clip sets the mood by itself
        self.assertNotIn("INFO.speech", body)
        self.assertIn("${moodHint(l)}${speakerHint(l)}", self.src)  # under the Mood menu in the inspector
        notes = [manifest.load(VOX.parent.parent / x).ops[0].notes for x in ("openbmb.voxcpm2", "fishaudio.drama3", "indexteam.indextts2")]
        self.assertEqual([("mood" in n) for n in notes], [True, False, False])  # VoxCPM2's only
        self.assertEqual(notes[0]["mood"]["en"], NOTE)

    def test_the_note_has_both_languages(self):
        zh = manifest.load(VOX).ops[0].notes["mood"]["zh"]  # the manifest gives both: the page shows the one of its language
        self.assertNotIn(NOTE, json.loads(TABLE.search(self.src).group(1))["zh"])
        self.assertIn("VoxCPM2", zh)
        self.assertRegex(zh, r"[一-鿿]")

    def test_the_manifest_says_what_the_model_does_not_follow(self):
        m = manifest.parse(tomllib.loads(VOX.read_text(encoding="utf-8")), str(VOX))
        self.assertEqual(m.ops[0].direction["mood"], "emulated")  # still asked in words
        self.assertTrue(any("mood" in x and "VERIFIED" in x for x in m.about.not_for))


if __name__ == "__main__":
    unittest.main()
