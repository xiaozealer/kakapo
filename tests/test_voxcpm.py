"""VoxCPM2 as a speech model: what its plugin's worker is given, the director's word as words, the controls it has no
input for, the studio's model switch, and joining lines of two sample rates (against the plugin with a model-free
stand-in)."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import unittest
import wave
from pathlib import Path
from unittest import mock

from kakapo import director
from kakapo.tts import joining
from tests.helpers import WorkspaceCase, clip, speech_engine
from tests.test_studio_server import HAVE_WEB

LOWERING = Path(__file__).resolve().parents[1] / "src" / "kakapo" / "plugins" / "openbmb.voxcpm2" / "lowering.py"


def lowering():
    """The VoxCPM2 plugin's lowering.py."""
    if str(LOWERING.parent) not in sys.path:  # its voxcpm_text.py beside it, as in the worker
        sys.path.insert(0, str(LOWERING.parent))
    spec = importlib.util.spec_from_file_location("voxcpm2_lowering", LOWERING)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def voxcpm_text():
    """The VoxCPM2 plugin's voxcpm_text.py (its text and length rules), as its lowering imports it."""
    lowering()
    return sys.modules["voxcpm_text"]


class VoxWordsTest(unittest.TestCase):
    def test_a_mood_becomes_words(self):
        words = lowering().mood_words
        self.assertEqual([words("sad"), words("sad", 0.3), words("angry", 0.9, "fearful", 0.3)], ["sad", "slightly sad", "very angry, a little afraid"])
        self.assertEqual((words("neutral"), words("sad", 0)), (None, None))
        self.assertEqual(words("sad", 0.7, "fearful", 0.5), "sad and afraid")  # about equal parts


class VoxTextTest(unittest.TestCase):
    def test_long_lines_are_cut_at_sentence_ends_and_runaways_are_seen(self):
        V = voxcpm_text()
        zh = "老师听了非常高兴，看了看校长，两个人都认为小明这孩子挺不简单的，全都笑了。" * 5
        ps = V.pieces(zh)
        self.assertTrue(all(len(p) <= V.PIECE_ZH for p in ps) and "".join(ps) == zh and all(p.endswith("。") for p in ps))
        self.assertEqual(V.pieces("短句。"), ["短句。"])
        self.assertTrue(all(len(p) <= V.PIECE_ZH for p in V.pieces("他" * 300)))
        en = "I owe my family and all of you an apology. " * 10
        self.assertTrue(all(len(p) <= V.PIECE_EN and p.endswith(".") for p in V.pieces(en)))
        self.assertEqual((V.runaway(3.0, "I owe my family and all of you an apology."), V.runaway(40, "Yes."), V.runaway(30, "老王哥。")), (False, True, True))
        import numpy as np
        y = np.concatenate([np.zeros(48000), 0.3 * np.sin(np.arange(24000) / 10), np.zeros(48000)]).astype(np.float32)
        self.assertAlmostEqual(len(V.trim_silence(y, 48000)) / 48000, 0.6, delta=0.05)


class DirectorWordsTest(unittest.TestCase):
    L = [{"label": "NARRATOR", "voice": "NARRATOR", "text": "他低下头。"}, {"label": "阿明", "voice": "阿明", "text": "对不起，是我错了。"},
         {"label": "NARRATOR", "voice": "NARRATOR", "text": "阿明小声地说。"}]

    def test_the_director_writes_words_in_the_models_form(self):
        asked = []

        def ask(prompt, schema, max_tokens=0):
            asked.append(prompt)
            return {"situation": "a quiet apology", "1": {"words": "none", "sound": "sigh"}, "2": {"words": "(带着歉意，声音低沉)", "sound": "sigh"}, "3": {"words": "None", "sound": "breath"}}
        with mock.patch.object(director.llm, "ask", ask):
            out = director.direct(self.L, [[1, 2, 3]], bank={}, mode="words", log=lambda m: None)
        self.assertEqual(len(asked), 1)  # one request for the passage
        self.assertEqual([out[str(n)]["words"] for n in (1, 2, 3)], ["", "带着歉意，声音低沉", ""])
        self.assertEqual([out[str(n)]["sound"] for n in (1, 2, 3)], ["none", "sigh", "none"])  # never for narration; only the model's own markers
        self.assertEqual((out["2"]["sheet"]["words"], out["2"]["sheet"]["why"], out["2"]["reason"]), ("带着歉意，声音低沉", "a quiet apology", "words"))
        self.assertIn("[2] 阿明 (Chinese): 对不起，是我错了。", asked[0])  # each line is shown with its language
        self.assertIn("Never the voice itself", asked[0])
        self.assertEqual((director.lang_of("I am sorry."), director.lang_of("对不起 OK")), ("English", "Chinese"))
        self.assertEqual([director.tidy_words(x) for x in ("none", "（slightly slower, soft voice）", "x" * 300)], ["", "slightly slower, soft voice", "x" * director.WORDS_MAX])
        self.assertEqual([director.tidy_words(x) for x in ("slowly, stressing 'love'", "重音在“伴儿”", '"fast, loud"')], ["slowly, stressing 'love'", "重音在“伴儿”", "fast, loud"])


    def test_words_in_another_language_than_the_line_are_not_used(self):
        def ask(prompt, schema, max_tokens=0):
            return {"situation": "x", "1": {"words": "sad, soft voice", "sound": "none"}, "2": {"words": "带着歉意", "sound": "none"}}
        L = [{"label": "阿明", "voice": "阿明", "text": "对不起。"}, {"label": "Tom", "voice": "Tom", "text": "I am sorry."}]
        with mock.patch.object(director.llm, "ask", ask):
            out = director.direct(L, [[1, 2]], bank={}, mode="words", log=lambda m: None)
        self.assertEqual([out["1"]["words"], out["2"]["words"]], ["", ""])  # English words for a Chinese line, and Chinese for an English one, twice
        self.assertTrue(director.same_language("带着歉意，声音低沉", "对不起。") and director.same_language("slightly faster", "I am sorry."))

    def test_lines_described_in_another_language_are_asked_again(self):
        asked = []

        def ask(prompt, schema, max_tokens=0):  # seen live: the 27B wrote a Chinese passage's directions in English
            asked.append(prompt)
            if len(asked) == 1:
                return {"situation": "x", "1": {"words": "loud, excited", "sound": "none"}, "2": {"words": "none", "sound": "none"}}
            return {"situation": "x", "1": {"words": "得意，大声", "sound": "none"}}
        L = [{"label": "康大叔", "voice": "康大叔", "text": "包好！"}, {"label": "NARRATOR", "voice": "NARRATOR", "text": "他嚷道。"}]
        with mock.patch.object(director.llm, "ask", ask):
            out = director.direct(L, [[1, 2]], bank={}, mode="words", log=lambda m: None)
        self.assertEqual(out["1"]["words"], "得意，大声")
        self.assertEqual(len(asked), 2)
        self.assertIn("line 1 in Chinese", asked[1])


class VoxEngineTest(WorkspaceCase):
    """What the VoxCPM2 plugin's worker is given for a line (its native request, from the stand-in model's log)."""

    def setUp(self):
        super().setUp()
        s = os.path.join(self.ws, "s.wav")  # a clip of 5 s: the plugin's worker measures it
        with wave.open(s, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\0\0" * 16000 * 5)
        self.write_json("clone/bank/bank.json", {"W": [clip("n"), clip("h", emotion="happy"), clip("q", text="")], "S": [clip("s", text="我们走吧。", audio=s)]})
        self.log = os.path.join(self.ws, "asked.jsonl")
        self.eng = speech_engine(self, "voxcpm2", log=self.log)
        self.eng.direction = 1.0  # the direction as it is asked (the studio's strength has its own tests: test_degree)

    def asked(self):
        """The native request of the last line the model was given."""
        with open(self.log, encoding="utf-8") as f:
            return [json.loads(x)["req"] for x in f if '"req"' in x][-1]

    def req(self, text="今天真好。", voice="W", **kw):
        self.eng.synth(text, voice, use_cache=False, **kw)
        return self.asked()

    def test_the_worker_is_asked_in_words_and_lines_are_cached_apart(self):
        req, path = self.req, lambda **kw: self.eng.synth("今天真好。", "W", **kw)["path"]
        self.assertEqual(req(emotion="sad")["instruct"], "sad")
        self.assertEqual(req(emotion="sad", mood_strength=0.3)["instruct"], "slightly sad")
        self.assertEqual(req(emotion="sad", instruct="(gentle, comforting)")["instruct"], "gentle, comforting")  # given words win, brackets dropped
        self.assertNotIn("instruct", req())
        self.assertEqual(path(speed=1.3, hold=2.0, energy=1.0), path())  # no input for these: the same line
        d = req(delivery_id="h")  # a delivery clip is continued from, with its words
        self.assertEqual((os.path.basename(d["prompt_wav"]), d["prompt_text"], "instruct" in d), ("h.wav", "text of h", False))
        self.assertNotIn("prompt_wav", req(delivery_id="q"))  # a clip without its words cannot be continued from
        self.assertEqual({k: req()[k] for k in ("seed", "steps", "cfg")}, {"seed": 0, "steps": 10, "cfg": 2.0})
        self.assertNotEqual((path(take=1), req(take=1)["seed"]), (path(), 0))  # another take: another seed, cached apart
        self.assertEqual(req(sound="sigh")["text"], "[sigh]今天真好。")  # the model's own marker at the start
        self.assertEqual(req(sound="breath")["text"], "今天真好。")  # not one of the official markers
        s = req("你好。", "S")  # no words, a clip whose words end a sentence: continue from it (the closest voice)
        self.assertEqual((os.path.basename(s["prompt_wav"]), s["prompt_text"], os.path.basename(s["ref"])), ("s.wav", "我们走吧。", "s.wav"))
        self.assertNotIn("prompt_wav", req("你好。", "S", instruct="slightly sad"))  # with words: plain cloning (continuing ignores words)
        self.assertNotIn("prompt_wav", req())  # "text of n" does not end a sentence: plain cloning
        self.eng.synth("今天真好。", "W", emotion="sad", take=2)
        a = self.eng.synth("今天真好。", "W", emotion="sad", take=3)
        self.assertEqual((a["cached"], a["mood_by_model"], self.eng.synth("今天真好。", "W", emotion="sad", take=3)["cached"]), (False, "sad", True))
        self.assertEqual(self.asked()["instruct"], "sad")
        with self.assertRaises(ValueError):
            self.eng.synth_target("今天真好。", "W", pitch=20)  # no pitch input

    def test_switching_models_switches_the_worker_and_the_cache(self):
        eng = speech_engine(self, "2.0")
        ix = eng.synth("今天真好。", "W")["path"]
        eng.set_version("voxcpm2")
        self.assertEqual((eng.model_name, eng.plugin().id), ("VoxCPM2", "openbmb.voxcpm2"))
        with self.assertRaises(ValueError):
            eng.set_version("9.9")
        self.assertNotEqual(eng.synth("今天真好。", "W")["path"], ix)


class JoinRatesTest(WorkspaceCase):
    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_lines_at_two_sample_rates_are_joined_at_the_first_ones(self):
        files = []
        for name, sr in (("a", 22050), ("b", 48000)):
            p = os.path.join(self.ws, f"{name}.wav")
            with wave.open(p, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(sr)
                w.writeframes(b"\0\0" * (sr // 10))
            files.append(p)
        lst = joining.write_concat_list(files, [0.3], os.path.join(self.ws, "list.txt"), self.ws)
        with open(lst) as f:
            listed = [x.split("'")[1] for x in f if x.startswith("file")]
        rates = {wave.open(x).getframerate() for x in listed}
        self.assertEqual((listed[0], rates), (files[0], {22050}))
        out = os.path.join(self.ws, "out.wav")
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, out], check=True)
        self.assertAlmostEqual(wave.open(out).getnframes() / 22050, 0.5, delta=0.02)


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class VoxStudioTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": [clip("m1")]})
        from kakapo.runtime import setup

        self.log = os.path.join(self.ws, "asked.jsonl")
        real = setup.state  # VoxCPM2 is set up here (its environment and weights)
        self.env = mock.patch.object(setup, "state", lambda p, ws=None: dict(real(p, ws), ready=True) if p.id == "openbmb.voxcpm2" else real(p, ws))
        self.env.start()
        self.server = server
        self.engine = speech_engine(self, "2.0", log=self.log)  # starts on IndexTTS 2.0, as a user who chose it
        self.no_llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        self.no_llm.start()
        self.client = TestClient(server.create_app(self.engine))

    def tearDown(self):
        self.client.close()
        self.no_llm.stop()
        self.env.stop()
        super().tearDown()

    def test_the_words_mode_needs_voxcpm2(self):
        r = self.client.post("/api/direct", json={"lines": [{"label": "阿明", "voice": "阿明", "text": "走吧。"}], "nums": [1], "mode": "words"})
        self.assertEqual((r.status_code, r.json()["detail"]), (400, "the director's words are for a speech model directed in words: choose one under Models"))

    def test_switch_to_voxcpm2_and_direct_a_line_in_words(self):
        m = self.client.get("/api/models").json()
        self.assertIn(("voxcpm2", True), [(o["id"], o["available"]) for o in m["speech"]["options"]])
        self.assertEqual(self.client.post("/api/model", json={"speech": "voxcpm2"}).json()["speech"]["current"], "voxcpm2")
        info = self.client.get("/api/info").json()
        self.assertEqual((info["engine"], info["speech"], info["controls"]), ("VoxCPM2", "voxcpm2", {"speed": False, "pitch": False, "hold": False}))
        w = self.client.post("/api/tts", json={"text": "我走了。", "voice": "阿明", "words": "(稍慢，声音低沉)"}).json()
        self.assertEqual(w["composed"]["words"], "稍慢，声音低沉")
        with open(self.log, encoding="utf-8") as f:
            self.assertEqual([json.loads(x)["req"] for x in f if '"req"' in x][-1]["instruct"], "稍慢，声音低沉")
        d = self.client.post("/api/direct", json={"lines": [{"label": "阿明", "voice": "阿明", "text": "走吧。"}], "nums": [1], "mode": "clips"})
        self.assertEqual(d.status_code, 400)  # with VoxCPM2 only the director's words
        plain = self.client.post("/api/tts", json={"text": "我走了。", "voice": "阿明", "manner": {"word": "sad", "auto": True}}).json()
        self.assertIsNone(plain["composed"])  # no words (a field of the retired Manner 2 is ignored): the line is spoken plainly
        self.assertEqual(self.client.post("/api/tts", json={"text": "我走了。", "voice": "阿明", "pitch": 20}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
