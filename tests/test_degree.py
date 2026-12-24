"""The studio's direction strength: one setting for every line (tts/degree.py, the engine's `direction`)."""
import importlib.util
import json
import os
import sys
import unittest
from unittest import mock

from kakapo import config
from kakapo.tts import degree
from tests.helpers import WorkspaceCase, clip, speech_engine

# The words the bundled Drama 3 manifest declares; the same words the studio used before they moved there.
DRAMA3 = degree.declared(os.path.join(os.path.dirname(degree.__file__), "..", "plugins", "fishaudio.drama3"))

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))


class WordsTest(unittest.TestCase):
    def test_a_strength_is_a_step_for_words(self):
        self.assertEqual([degree.level(s) for s in (0, 0.05, 0.45, 0.5, 0.8, 0.85, 0.9, 1)],
                         ["none", "light", "light", "less", "less", "less", "written", "written"])
        self.assertEqual(degree.level(config.DIRECTION), "less")  # the usual strength turns the words down one step

    def test_at_full_strength_the_words_stay_and_at_none_there_are_none(self):
        for w in ("非常愤怒，大声", "very angry, loud", "紧张，压低声音，语速稍快"):
            self.assertEqual((degree.soften(w, 1.0, DRAMA3), degree.soften(w, 0.9, DRAMA3), degree.soften(w, 0, DRAMA3)), (w, w, ""))
        self.assertEqual((degree.soften("", 0.8), degree.soften(None, 0.8)), ("", ""))

    def test_less_drops_very_and_makes_the_feeling_slight(self):
        s = lambda w: degree.soften(w, 0.8, DRAMA3)
        self.assertEqual(s("紧张，压低声音，语速稍快"), "稍微紧张，压低声音，语速稍快")  # the feeling comes first
        self.assertEqual(s("非常愤怒，大声"), "愤怒，大声")  # one step down: very -> plain
        self.assertEqual(s("愤怒，非常大声"), "稍微愤怒，大声")
        self.assertEqual(s("带着歉意，声音低沉"), "略带歉意，声音低沉")
        self.assertEqual(s("语速很快，积极"), "语速快，积极")  # 很 after 语速 is a degree; the 极 of 积极 is not
        self.assertEqual(s("略带调侃，语速稍慢"), "略带调侃，语速稍慢")  # already slight
        self.assertEqual(s("平静叙述，低沉"), "平静叙述，稍微低沉")  # calm has nothing to turn down: the next phrase is the feeling
        self.assertEqual(s("very angry, loud, slightly faster"), "angry, loud, slightly faster")
        self.assertEqual(s("remorseful, soft voice"), "slightly remorseful, soft voice")
        self.assertEqual(s("calm, steady pace"), "calm, steady pace")
        self.assertEqual(s("sad, a little afraid"), "slightly sad, a little afraid")  # a mood in words (the lowering's mood_words)

    def test_light_makes_every_phrase_slight(self):
        s = lambda w: degree.soften(w, 0.3, DRAMA3)
        self.assertEqual(s("非常愤怒，大声，语速缓慢"), "稍微愤怒，稍微大声，语速稍缓慢")
        self.assertEqual(s("very angry, loud, slightly faster"), "slightly angry, slightly loud, slightly faster")
        self.assertEqual(s("平静，客观陈述"), "平静，客观陈述")

    def test_the_degree_words_are_the_models_own(self):
        """A model that declares no degree words gets its words as written; another language's words are its own."""
        for w in ("非常愤怒，大声", "very angry, loud"):
            self.assertEqual((degree.soften(w, 0.3), degree.soften(w, 0.3, {})), (w, w))
            self.assertEqual(degree.soften(w, 0, {}), "")
        french = {"degree": {"en": dict(slight=["un peu"], very=["très"], calm=["calme"], slight_prefix="un peu ")}}
        self.assertEqual(degree.soften("très fâché, calme", 0.8, french), "fâché, calme")
        self.assertEqual(degree.soften("fâché, fort", 0.3, french), "un peu fâché, un peu fort")
        self.assertEqual(degree.soften("非常愤怒", 0.3, french), "非常愤怒")  # no Chinese words declared

    def test_every_bundled_word_directed_model_declares_its_degree_words(self):
        root = os.path.join(os.path.dirname(degree.__file__), "..", "plugins")
        for plugin in ("fishaudio.drama3", "openbmb.voxcpm2", "funaudiollm.cosyvoice3"):
            self.assertEqual(degree.declared(os.path.join(root, plugin)), DRAMA3, plugin)


class EngineTest(WorkspaceCase):
    """The strength reaches each speech plugin with the line (direction.strength); its lowering applies it. Read from
    the native requests the plugins' stand-in models were given."""

    def engine(self, version):
        self.write_json("clone/bank/bank.json", {"W": [clip("n"), clip("h", emotion="happy")]})
        self.log = os.path.join(self.ws, "asked.jsonl")
        return speech_engine(self, version, log=self.log)

    def asked(self):
        """The native request of the last line a model was given."""
        with open(self.log, encoding="utf-8") as f:
            return [json.loads(x)["req"] for x in f if '"req"' in x][-1]

    def test_the_usual_strength_is_80_percent_and_the_environment_sets_another(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("KAKAPO_DIRECTION", None)
            self.assertEqual((config.direction(), self.engine("2.0").direction), (0.8, 0.8))
            for value, want in (("0.5", 0.5), ("0", 0.0), ("7", 1.0), ("loud", 0.8)):
                os.environ["KAKAPO_DIRECTION"] = value
                self.assertEqual(config.direction(), want)

    def test_indextts_applies_that_share_of_the_mood_and_of_the_delivery_clip(self):
        from kakapo import models

        if not models.package_available("speech"):
            self.skipTest("requires the optional IndexTTS integration package")
        sys.path.insert(0, str(models.package_folder("kakapo-indextts") / "src"))
        self.addCleanup(sys.path.pop, 0)
        from vs_indextts import speak_lowering as L

        eng = self.engine("2.0")

        def line(**kw):
            return eng.synth("今天真好。", "W", **kw)["path"], self.asked() if os.path.exists(self.log) else None

        eng.direction = 1.0
        full, full_clip, plain = line(emotion="happy")[0], line(delivery_id="h")[0], line()[0]
        eng.direction = 0.8
        self.assertEqual(line(emotion="happy")[1]["emo_vector"], L.mood_vector("happy", round(L.MOOD_STRENGTH * 0.8, 3)))
        self.assertEqual(line(emotion="happy", mood_strength=0.5)[1]["emo_vector"], L.mood_vector("happy", 0.4))  # a line's own strength too
        self.assertEqual(line(delivery_id="h")[1]["emo_alpha"], round(L.DELIVERY_ALPHA * 0.8, 3))
        self.assertEqual(line(delivery_id="h", delivery_alpha=1.0)[1]["emo_alpha"], 0.8)
        self.assertNotEqual((line(emotion="happy")[0], line(delivery_id="h")[0]), (full, full_clip))  # cached apart
        self.assertEqual(line()[0], plain)  # a line without direction is the same line
        eng.direction = 0.0  # no direction: the plain line
        self.assertEqual({line(emotion="happy")[0], line(delivery_id="h")[0]}, {plain})

    def test_drama3_and_voxcpm2_get_the_words_at_that_degree(self):
        if config.backend() != "mlx":
            self.skipTest("This exercises the MLX worker for Drama 3")
        d = self.engine("drama3")

        def text(**kw):
            d.synth("Go away.", "W", ref_id="n", use_cache=False, **kw)
            return self.asked()["text"]

        self.assertEqual(d.direction, 0.8)
        self.assertEqual(text(instruct="very angry, loud", sound="sigh"), "[angry, loud] [sighs] Go away.")
        self.assertEqual(text(instruct="angry, loud"), "[slightly angry, loud] Go away.")
        self.assertEqual(text(emotion="sad"), "[slightly sad] Go away.")  # a mood is words here too
        self.assertEqual(text(), "Go away.")
        d.direction = 1.0
        self.assertEqual(text(instruct="very angry, loud"), "[very angry, loud] Go away.")
        d.direction = 0.0
        self.assertEqual((text(instruct="angry, loud", sound="sigh"), text(emotion="sad")), ("[sighs] Go away.", "Go away."))  # the sound is not a strength
        self.assertEqual(d.synth("Go away.", "W", ref_id="n", instruct="angry")["mood_by_model"], None)  # none told at strength 0
        d.set_version("voxcpm2")
        d.direction = 0.8
        d.synth("今天真好。", "W", instruct="紧张，压低声音")
        self.assertEqual(self.asked()["instruct"], "稍微紧张，压低声音")


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class StudioTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")]})
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("KAKAPO_DIRECTION", None)
        os.environ.pop("KAKAPO_REF_CLIPS", None)
        os.environ.pop("KAKAPO_BATCH", None)
        os.environ.pop("KAKAPO_IDLE_UNLOAD_S", None)
        self.engine = speech_engine(self, "drama3" if config.backend() == "mlx" else "voxcpm2")  # a model directed in words
        no_llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        no_llm.start()
        self.addCleanup(no_llm.stop)
        self.client = TestClient(server.create_app(self.engine))
        self.addCleanup(self.client.close)

    def test_the_studio_shows_sets_and_remembers_the_strength(self):
        info = self.client.get("/api/info").json()
        self.assertEqual((info["direction"], info["direction_level"], info["direction_default"]), (0.8, "less", 0.8))
        said = lambda: self.client.post("/api/tts", json={"text": "走开。", "voice": "NARRATOR", "words": "非常愤怒，大声"}).json()["composed"]["words"]
        self.assertEqual(said(), "愤怒，大声")  # the page shows the words as the model was told them
        self.assertEqual(self.client.post("/api/direction", json={"strength": 1}).json(), {"direction": 1.0, "direction_level": "written"})
        self.assertEqual((self.engine.direction, said()), (1.0, "非常愤怒，大声"))
        for bad in (-0.1, 1.5):
            self.assertEqual(self.client.post("/api/direction", json={"strength": bad}).status_code, 400)
        self.assertEqual(self.client.post("/api/direction", json={"strength": 0.3}).json()["direction_level"], "light")
        with open(os.path.join(self.ws, "studio/custom/settings.json")) as f:
            self.assertEqual(json.load(f)["direction"], 0.3)  # where `kakapo studio` reads it when it starts
        self.assertEqual(self.client.get("/api/info").json()["direction"], 0.3)

    def test_the_studio_shows_sets_and_remembers_the_voice_clips(self):
        info = self.client.get("/api/info").json()
        self.assertEqual((info["ref_clips"], info["ref_clips_default"], info["ref_clips_max"]), (3, 3, 5))
        self.assertEqual(self.client.post("/api/ref_clips", json={"n": 1}).json(), {"ref_clips": 1})
        self.assertEqual((self.engine.ref_clips, os.environ["KAKAPO_REF_CLIPS"]), (1, "1"))
        for bad in (0, 6):
            self.assertEqual(self.client.post("/api/ref_clips", json={"n": bad}).status_code, 400)
        with open(os.path.join(self.ws, "studio/custom/settings.json")) as f:
            self.assertEqual(json.load(f)["ref_clips"], 1)  # where `kakapo studio` reads it when it starts
        self.assertEqual(self.client.get("/api/info").json()["ref_clips"], 1)
        os.environ["KAKAPO_REF_CLIPS"] = "9"
        self.assertEqual(config.ref_clips(), 5)  # kept within 1-5

    def test_the_studio_shows_sets_and_remembers_the_batch(self):
        info = self.client.get("/api/info").json()
        if config.backend() != "mlx":
            self.skipTest("The batch option belongs to the MLX build of Drama 3")
        info = self.client.get("/api/info").json()
        self.assertEqual((info["batch"], info["batch_default"], info["batches"]), (8, 8, [1, 2, 4, 8]))  # its manifest's batch option
        self.assertEqual(self.client.post("/api/batch", json={"n": 2}).json(), {"batch": 2})
        self.assertEqual((self.engine.batch, os.environ["KAKAPO_BATCH"]), (2, "2"))
        for bad in (0, 3, 16):
            self.assertEqual(self.client.post("/api/batch", json={"n": bad}).status_code, 400)
        with open(os.path.join(self.ws, "studio/custom/settings.json")) as f:
            self.assertEqual(json.load(f)["batch"], 2)  # where `kakapo studio` reads it when it starts
        self.assertEqual(self.client.get("/api/info").json()["batch"], 2)
        self.engine.set_version("2.0")
        self.assertIsNone(self.client.get("/api/info").json()["batch"])  # a model with no batch option: none to set

    def test_the_studio_shows_sets_and_remembers_when_the_model_is_unloaded(self):
        self.assertEqual(self.client.get("/api/info").json()["idle_unload_default"], 1800)
        self.assertEqual(self.client.post("/api/idle_unload", json={"seconds": 300}).json(), {"idle_unload_s": 300.0})
        self.assertEqual(self.engine.idle_unload_s, 300.0)
        self.assertEqual(self.client.post("/api/idle_unload", json={"seconds": 0}).json()["idle_unload_s"], 0.0)  # never
        for bad in (-1, 10, 10**6):
            self.assertEqual(self.client.post("/api/idle_unload", json={"seconds": bad}).status_code, 400)
        with open(os.path.join(self.ws, "studio/custom/settings.json")) as f:
            self.assertEqual(json.load(f)["idle_unload_s"], 0.0)


if __name__ == "__main__":
    unittest.main()
