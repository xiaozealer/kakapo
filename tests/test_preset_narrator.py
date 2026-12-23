"""A model that speaks in voices of its own (Kokoro) narrates a chapter: each voice of the bank is given one of them.

The manifest lists them ([op.voice] presets, with each one's gender and language); a voice of the bank is given the
model's default (the narrator) or the next of its gender (from its card) that no other voice has, and can be given
another under its clips (/api/voice/preset, kept with the bank per model). The line goes to the worker as
voice.preset and no clip. A made-up plugin with the template's worker (it writes a tone): no model runs.
"""
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from kakapo import hub
from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg
from kakapo.services import speak
from kakapo.studio.page import read_page
from tests.helpers import WorkspaceCase, clip
from tests.test_any_narrator import HAVE_WEB, HEAD, add_plugin

PID, NAME = "acme.voices", "Acme Voices"
OWN = HEAD + """
[[op]]
contract = "speak/1"
languages = ["en"]
sample_rate = 16000
batch = 1
[op.voice]
modes = ["preset"]
default_preset = "af_heart"
presets = [
  {id = "af_heart", label = "Heart (American)", gender = "female", lang = "en"},
  {id = "af_bella", label = "Bella (American)", gender = "female", lang = "en"},
  {id = "am_adam", label = "Adam (American)", gender = "male", lang = "en"},
  {id = "bm_george", label = "George (British)", gender = "male", lang = "en"},
  {id = "zf_xiaoyi", label = "Xiaoyi", gender = "female", lang = "zh"},
]
[op.direction]
takes = "native"
"""
CARD = lambda g: {"profile": {"gender": g, "age": "青年"}}  # noqa: E731


class Manifest(unittest.TestCase):
    def parse(self, text):
        from kakapo.runtime.manifest import tomllib

        return mf.parse(tomllib.loads(text.replace("{pid}", PID).replace("{name}", NAME)), "plugin.toml")

    def test_its_voices_are_read_and_checked(self):
        v = self.parse(OWN).op("speak/1").voice
        self.assertEqual((v.default_preset, [x.id for x in v.presets], v.presets[2].gender), ("af_heart", ["af_heart", "af_bella", "am_adam", "bm_george", "zf_xiaoyi"], "male"))
        with self.assertRaises(mf.ManifestError):
            self.parse(OWN.replace('default_preset = "af_heart"', 'default_preset = "nobody"'))
        with self.assertRaises(mf.ManifestError):
            self.parse(OWN.replace('gender = "male", lang = "en"},\n  {id = "bm_george"', 'gender = "man", lang = "en"},\n  {id = "bm_george"'))


class Narrating(WorkspaceCase):
    def setUp(self):
        super().setUp()
        add_plugin(self.ws, OWN, pid=PID, name=NAME)
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "Emma": [clip("e1")], "Maya": [clip("m1")], "James": [clip("j1")], "Leo": [clip("l1")]})
        self.write_json("studio/custom/voice_cards.json", {"NARRATOR": CARD("男"), "Emma": CARD("女"), "Maya": CARD("女"), "James": CARD("男"), "Leo": CARD("男")})

    def test_it_narrates_and_its_facts_list_its_voices(self):
        p = speak.find(rg.load(workspace=self.ws), PID)
        self.assertTrue(speak.narrates(p))
        f = speak.facts(p)
        self.assertEqual([x["id"] for x in f["presets"]][:2], ["af_heart", "af_bella"])
        # one that lists none of its voices is still no narrator
        add_plugin(self.ws, HEAD + '\n[[op]]\ncontract = "speak/1"\nlanguages = ["en"]\nsample_rate = 16000\nbatch = 1\n[op.voice]\nmodes = ["preset"]\n',
                   pid="acme.quiet", name="Acme Quiet", env=False)
        self.assertFalse(speak.narrates(speak.find(rg.load(workspace=self.ws), "acme.quiet")))

    def test_each_voice_is_given_one_of_its_gender_and_no_two_the_same(self):
        from kakapo.tts.engine import SpeechEngine

        e = SpeechEngine(idle_unload_s=0, version=PID)
        self.addCleanup(e.close)
        p = e.speech.find()
        got = e.speech.presets(p, "en")
        # the narrator is a man: the default (a woman's voice) is not his; the women get the women's voices in turn
        # (Leo: the four English voices are taken, so he shares the first man's)
        self.assertEqual(got, {"NARRATOR": "am_adam", "Emma": "af_heart", "Maya": "af_bella", "James": "bm_george", "Leo": "am_adam"})
        self.assertNotIn("zf_xiaoyi", got.values())  # an English line: the English voices only
        e.set_preset(p.id, "Leo", "bm_george")
        self.assertEqual(e.speech.presets(p, "en")["Leo"], "bm_george")  # chosen: kept with the bank
        e.set_preset(p.id, "Leo", None)
        self.assertEqual(e.speech.presets(p, "en")["Leo"], got["Leo"])

    def test_a_model_preview_cannot_mix_a_preset_with_a_second_reference(self):
        from kakapo.tts.engine import SpeechEngine

        engine = SpeechEngine(idle_unload_s=0, version=PID)
        self.addCleanup(engine.close)
        with self.assertRaisesRegex(ValueError, "preset voice"):
            engine.speech.plan(engine.speech.find(), "Good morning.", "Emma", preset="af_heart", support_ref_id="other")

    def test_a_line_goes_as_its_voice_and_no_clip(self):
        from kakapo.tts.engine import SpeechEngine

        e = SpeechEngine(idle_unload_s=0, version=PID)
        self.addCleanup(e.close)
        r = e.synth("Good morning.", "Emma")
        record = json.loads(Path(r["path"][:-4] + ".json").read_text())
        self.assertEqual(record["item"]["voice"], {"preset": "af_heart"})
        e.set_preset(e.speech.find().id, "Emma", "af_bella")
        again = e.synth("Good morning.", "Emma")
        self.assertNotEqual(again["path"], r["path"])  # another voice is another line


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class Studio(Narrating):
    def setUp(self):
        from fastapi.testclient import TestClient

        from kakapo.studio import server
        from kakapo.tts.engine import SpeechEngine

        super().setUp()
        self.engine = SpeechEngine(idle_unload_s=0, version="2.0")
        self.addCleanup(self.engine.close)
        no_llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        no_llm.start()
        self.addCleanup(no_llm.stop)
        self.client = TestClient(server.create_app(self.engine, line_checker=None))
        self.addCleanup(self.client.close)

    def test_it_is_offered_and_each_voice_says_which_it_speaks_in(self):
        m = self.client.get("/api/models").json()
        self.assertIn({"id": PID, "label": NAME, "available": True}, m["speech"]["options"])
        self.assertEqual(self.client.post("/api/voice/preset", json={"voice": "Emma", "preset": "af_bella"}).status_code, 400)  # a cloner has none
        self.client.post("/api/model", json={"speech": PID})
        info = self.client.get("/api/info").json()
        self.assertEqual([x["id"] for x in info["facts"]["presets"]][:1], ["af_heart"])
        self.assertEqual({v["name"]: v["preset"] for v in info["voices"]}["Emma"], "af_heart")
        r = self.client.post("/api/voice/preset", json={"voice": "Emma", "preset": "af_bella"})
        self.assertEqual((r.status_code, r.json()["presets"]["Emma"]), (200, "af_bella"), r.text)
        self.assertEqual(self.client.post("/api/voice/preset", json={"voice": "Emma", "preset": "nobody"}).status_code, 400)
        line = self.client.post("/api/tts", json={"text": "Good morning.", "voice": "Emma"})
        self.assertEqual(line.status_code, 200, line.text)
        self.assertTrue(os.path.basename(line.json()["path"]).startswith("sp_"))

        self.engine.bank.clear()
        preview = {"plugin": PID, "text": "Try this voice.", "voice": "am_adam"}
        response = self.client.post("/api/model/preview", json=preview)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.get(response.json()["url"]).content[:4], b"RIFF")
        self.assertEqual(self.client.post("/api/model/preview", json={**preview, "voice": "missing"}).status_code, 400)
        self.assertEqual(self.client.post("/api/model/preview", json={**preview, "plugin": "previous"}).status_code, 409)


class Hub(unittest.TestCase):
    def test_kokoros_voices_are_read_from_their_names(self):
        from kakapo.runtime import registry as rg

        mlx = next(r for r in hub.runtimes("speech", rg.load(installed=False)) if r.id == "kakapo.mlx-audio")
        row = mlx.families("speak/1")["kokoro"]
        got = hub.presets_of(["af_heart", "bm_george", "zf_xiaoyi", "jm_kumo"], row, ["en"])
        self.assertEqual(got, [{"id": "af_heart", "label": "Heart (American)", "gender": "female", "lang": "en"},
                               {"id": "bm_george", "label": "George (British)", "gender": "male", "lang": "en"}])
        self.assertEqual([x["id"] for x in hub.presets_of(["x1", "x2"], {}, ["en"])], ["x1", "x2"])  # names that say nothing: all, as they are



class Page(unittest.TestCase):
    def test_a_voice_says_and_chooses_the_models_voice_it_speaks_in(self):
        page = read_page()
        self.assertIn('<div id="mpreset" class="sh-body" hidden></div>', page)
        self.assertIn('const ownVoices = () => (INFO.facts || {}).presets || [];', page)
        self.assertIn('api("/api/voice/preset", {voice, preset})', page)
        self.assertIn('lines().forEach(l => { if (l.voice === voice) l.res = null; });', page)  # its lines are made again
        self.assertIn('(v.preset ? " · " + t("as {voice}", {voice: presetLabel(v.preset)}) : "")', page)
        # An existing pinned pair must remain editable when switching models.
        self.assertIn('ownVoices().length && !l.support_ref_id', page)
        self.assertIn('onclick="openRefs(${q(l.voice)}, null)"', page)
        self.assertIn('presetLabel((INFO.voices.find(v => v.name === l.voice) || {}).preset', page)
        for key in ("Speaks as", "Hear It", "female", "male", "as {voice}", "{name} now speaks as {voice}", "Could not change the voice: {err}",
                    "Could not make it: {err}",
                    "{model} speaks in voices of its own: {name} speaks in the one chosen here. The clips below are kept for the models that copy a voice.",
                    "The model's own voice {name} speaks in. Click to choose another for all of {name}'s lines (C)."):
            self.assertIn(f'"{key}": "', page, key)


if __name__ == "__main__":
    unittest.main()
