"""The capability view of the model in use (CONTRACTS.md section 6) and a lowering report said in sentences."""
import unittest

import pytest

from kakapo.runtime import capabilities as cap
from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg
from kakapo.runtime.select import Choice

KEYS = {"plugin", "name", "about", "memory_gb", "languages", "voice", "direction", "events", "options", "licence", "auto", "reason"}


@unittest.skipUnless(mf.tomllib is not None, "needs tomllib (Python 3.11+) or tomli")
class View(unittest.TestCase):
    def setUp(self):
        self.reg = rg.load(backend="mlx", installed=False)

    def test_speak_view_has_the_contract_shape(self):
        v = cap.view(self.reg, {"speak": "openbmb.voxcpm2"})["speak"]
        self.assertEqual(set(v), KEYS)
        self.assertEqual((v["plugin"], v["name"], v["memory_gb"], v["languages"]), ("openbmb.voxcpm2", "VoxCPM2", 8, ["zh", "en"]))
        self.assertEqual(v["voice"], {"modes": ["clone"], "refs": {"min": 1, "max": 1}})
        self.assertEqual(v["direction"], {"style_text": "native", "mood": "emulated", "exemplar": "native", "events": "native",
                                          "strength": "emulated", "takes": "native"})
        self.assertIn("sigh", v["events"])
        self.assertEqual(v["licence"], {"commercial_use": "yes", "outputs": "unrestricted"})
        self.assertEqual(v["options"]["steps"]["default"], 10)
        self.assertEqual((v["auto"], v["reason"]), (False, None))
        self.assertTrue(v["about"]["en"] and v["about"]["zh"])

    @pytest.mark.usefixtures("optional_speech_catalogue")
    def test_indextts_has_no_words_and_no_events(self):
        v = cap.view(self.reg, {"speak": "indexteam.indextts2"})["speak"]
        self.assertEqual(v["direction"]["style_text"], "none")
        self.assertEqual(v["direction"]["mood"], "native")
        self.assertEqual(v["events"], [])

    def test_a_choice_carries_auto_and_its_reason(self):
        p = self.reg.get("fishaudio.drama3")
        reason = {"en": "Using Fish Audio Drama 3.", "zh": "使用 Fish Audio Drama 3。"}
        v = cap.view(self.reg, {"speak": Choice(p, p.variant, reason), "edit_speech": p})
        self.assertEqual((v["speak"]["auto"], v["speak"]["reason"]), (True, reason))
        self.assertEqual(v["speak"]["memory_gb"], 27)
        self.assertIsNone(v["edit_speech"])  # Drama 3 does not edit

    def test_unknown_or_nothing_chosen(self):
        v = cap.view(self.reg, {"speak": "nobody.here", "separate": None, "edit_speech": "dots.tts-edit"})
        self.assertIsNone(v["speak"])
        self.assertIsNone(v["separate"])
        self.assertEqual(v["edit_speech"]["plugin"], "dots.tts-edit")
        self.assertNotIn("voice", v["edit_speech"])

    def test_a_plugin_that_does_not_run_here(self):
        cuda = rg.load(backend="cuda", installed=False)
        self.assertIsNone(cap.view(cuda, {"speak": "funaudiollm.cosyvoice3"})["speak"]["memory_gb"])


class Sentence(unittest.TestCase):
    def test_the_example(self):
        rep = {"applied": ["style_text", "strength"], "approximated": {"events": "sigh spoken as a pause"}, "dropped": ["mood.secondary"]}
        self.assertEqual(cap.sentence(rep, "en"), "Applied the style words and the strength. Spoke the sigh as a pause. Left out the second mood.")
        self.assertEqual(cap.sentence(rep, "zh"), "用上了风格描述和强度。把叹气说成了停顿。没有用上第二种情绪。")

    def test_lists_and_parts(self):
        self.assertEqual(cap.sentence({"applied": ["style_text", "mood", "takes"]}), "Applied the style words, the mood and the takes.")
        self.assertEqual(cap.sentence({"applied": ["style_text", "mood", "takes"]}, "zh"), "用上了风格描述、情绪和多次生成。")
        self.assertEqual(cap.sentence({"dropped": ["pitch"]}), "Left out the pitch.")
        self.assertEqual(cap.sentence({"approximated": ["mood"]}), "Came close to the mood.")
        self.assertEqual(cap.sentence({"approximated": {"mood": "as words"}}), "Came close to the mood: as words.")
        self.assertEqual(cap.sentence({"approximated": {"mood": "as words"}}, "zh"), "情绪只做到了近似（as words）。")
        self.assertEqual(cap.sentence({"dropped": ["x.acme.speaker"]}), "Left out the model's own settings.")
        self.assertEqual(cap.sentence({"dropped": ["breath_noise"]}), "Left out breath noise.")

    def test_empty(self):
        self.assertEqual(cap.sentence(None), "")
        self.assertEqual(cap.sentence({"applied": [], "approximated": {}, "dropped": [], "native": {"instruct": "x"}}), "")


if __name__ == "__main__":
    unittest.main()
