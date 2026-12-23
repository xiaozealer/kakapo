"""services/steps.py: the studio's own steps made by a bundled plugin's worker, with a stand-in plugin (no model)."""
import os
import shutil
import sys
import wave
from pathlib import Path
from unittest import mock

from kakapo import config
from kakapo.runtime import protocol
from kakapo.runtime import registry as rg
from kakapo.runtime.pool import Pool
from kakapo.services import steps
from tests.helpers import WorkspaceCase

PLUGINS = Path(__file__).resolve().parent / "plugins"


def tone(path, secs=3.0, sr=16000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"\0\0" * int(secs * sr))
    return str(path)


class StepsCase(WorkspaceCase):
    """A "bundled" folder holding the stand-in recogniser as the model of the Models sheet's "asr" row."""

    def setUp(self):
        super().setUp()
        self.root = Path(self.ws) / "bundled"
        shutil.copytree(PLUGINS / "test.transcribe", self.root / "test.transcribe")
        toml = self.root / "test.transcribe" / "plugin.toml"
        toml.write_text(toml.read_text().replace("[[variant]]", '[catalogue]\nid = "asr"\n\n[[variant]]', 1))
        self.env = mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "mlx"})
        self.env.start()
        self.reg = rg.Registry(backend="mlx", bundled=self.root, installed=False)
        self.assertEqual(self.reg.problems, [])
        self.pool = Pool(lambda plugin: sys.executable, workspace=self.ws, env=lambda: dict(os.environ))
        steps.refresh()
        steps.use(registry=self.reg, pool=self.pool)
        self.there = mock.patch.object(steps, "installed", return_value=True)
        self.there.start()
        self.wav = tone(Path(self.ws) / "a.wav")

    def tearDown(self):
        self.there.stop()
        self.pool.stop_all()
        steps.use(pool=self.pool)
        steps._state.update(registry=None, pool=None, own_pool=False, unavailable={})
        self.env.stop()
        super().tearDown()


class Which(StepsCase):
    def test_the_step_is_answered_by_the_bundled_plugin_of_its_row(self):
        p = steps.plugin("asr")
        self.assertEqual((p.id, p.source, steps.why_not("asr")), ("test.transcribe", "bundled", ""))
        self.assertIsNone(steps.plugin("emotion"))  # no plugin serves emotion/1 here
        self.assertEqual(steps.why_not("emotion"), "no plugin answers it here")

    def test_a_model_that_is_not_installed_is_the_users_sentence_and_starts_nothing(self):
        self.there.stop()
        try:
            self.assertIsNone(steps.plugin("asr"))  # the stand-in's environment was never made
            self.assertEqual(steps.why_not("asr"), "Test Transcribe is not installed")
            said = ("Recognising speech needs Test Transcribe, which is not set up here: set it up under Models, "
                    "or choose another plugin for it with `python -m kakapo.services.steps --set asr=<plugin id>`.")
            self.assertEqual(steps.sentence("asr"), said)
            with self.assertRaises(steps.Unavailable) as cm:
                steps.run("asr", [{"key": "a", "audio": self.wav}])
            self.assertEqual(str(cm.exception), said)
        finally:
            self.there.start()
        self.assertEqual(self.pool.clients, {})  # nothing was started
        self.assertEqual(steps.sentence("asr"), "")  # a step a plugin makes has nothing to say

    def test_a_step_no_plugin_serves_says_so(self):
        self.assertEqual(steps.sentence("emotion"), "Scoring the moods of clips needs a model that is set up here, and none is: set one up "
                                                    "under Models, or choose a plugin for it with `python -m kakapo.services.steps --set emotion=<plugin id>`.")
        with self.assertRaises(steps.Unavailable):
            steps.run("emotion", [{"key": "a", "audio": self.wav}])

    def test_the_listing_says_which_steps_are_not_made_here(self):
        import contextlib
        import io

        out = io.StringIO()
        with mock.patch.object(config, "enter_workspace"), contextlib.redirect_stdout(out):
            steps.main([])
        lines = {ln.split()[0]: ln for ln in out.getvalue().splitlines()}
        self.assertIn("test.transcribe", lines["asr"])
        self.assertIn("not made here", lines["emotion"])
        self.assertNotIn("direct", out.getvalue())

    def test_an_added_plugin_answers_a_step_no_bundled_plugin_answers(self):
        added = Path(self.ws) / "work/plugins"
        shutil.copytree(self.root / "test.transcribe", added / "test.transcribe")
        steps.use(registry=rg.Registry(backend="mlx", bundled=None, installed=added))
        self.assertEqual(steps.candidate("asr").source, "installed")  # tests/test_steps_any_plugin.py has the rest

    def test_the_chat_step_is_the_plugin_of_the_chat_model_in_use(self):
        from kakapo.runtime import setup as su

        folder = Path(self.ws) / "work/models/chat/kakapo-director-2b"
        folder.mkdir(parents=True)
        real = rg.Registry(backend="mlx", installed=False)
        steps.use(registry=real)
        with mock.patch.object(config, "llm_path", return_value=folder):
            self.assertEqual(steps.candidate("chat").id, "kakapo.director-2b")
            self.assertEqual(su.kept_paths(real.get("kakapo.director-2b")), [str(folder)])
        with mock.patch.object(config, "llm_path", return_value=Path(self.ws) / "work/models/chat/my-own-model"):
            self.assertIsNone(steps.candidate("chat"))  # a folder of the user's own: asked directly
        with mock.patch.object(config, "llm_path", return_value=None):
            self.assertIsNone(steps.candidate("chat"))


class Run(StepsCase):
    def test_the_results_come_back_in_the_items_order_and_the_worker_stays(self):
        b = tone(Path(self.ws) / "b.wav", 5.0)
        got = steps.run("asr", [{"key": "b", "audio": b}, {"key": "a", "audio": self.wav}])
        self.assertEqual([(x["key"], x["ok"], len(x["segments"])) for x in got], [("b", True, 3), ("a", True, 2)])
        self.assertTrue(steps.loaded("asr"))
        steps.run("asr", [{"key": "a", "audio": self.wav}])
        self.assertEqual(self.pool.stats(steps.plugin("asr"))["loads"], 1)
        self.assertEqual(steps.run("asr", []), [])
        self.assertTrue(steps.unload("asr"))
        self.assertFalse(steps.loaded("asr"))
        self.assertFalse(steps.unload("asr"))

    def test_an_item_that_failed_is_the_callers_to_handle(self):
        got = steps.run("asr", [{"key": "a", "audio": self.wav}, {"key": "gone", "audio": str(Path(self.ws) / "nothing.wav")}])
        self.assertEqual([(x["key"], x["ok"]) for x in got], [("a", True), ("gone", False)])
        self.assertIn("could not read the recording", got[1]["error"]["message"])

    def test_a_worker_that_cannot_start_is_the_users_sentence_and_is_logged_once(self):
        steps.use(pool=Pool(workspace=self.ws))  # the studio's own way to find the environment: it is not set up
        import contextlib
        import io

        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            with self.assertRaises(steps.Unavailable) as cm:
                steps.run("asr", [{"key": "a", "audio": self.wav}])
            self.assertTrue(str(cm.exception).startswith("Recognising speech needs Test Transcribe, whose worker could not "
                                                          "start here ("), str(cm.exception))
            self.assertIn("is not set up", str(cm.exception))
            self.assertTrue(str(cm.exception).endswith("--set asr=<plugin id>`."), str(cm.exception))
            self.assertIsNone(steps.plugin("asr"))  # the next call does not try again
            with self.assertRaises(steps.Unavailable):
                steps.run("asr", [{"key": "a", "audio": self.wav}])
        self.assertEqual(said.getvalue().count("the asr step is not made here until it can"), 1)
        self.assertIn("is not set up", steps.why_not("asr"))
        steps.refresh()
        steps.use(registry=self.reg, pool=self.pool)
        self.assertTrue(steps.run("asr", [{"key": "a", "audio": self.wav}])[0]["ok"])

    def test_a_worker_whose_model_does_not_load_is_unavailable(self):
        broken = self.root / "test.transcribe" / "worker.py"
        broken.write_text("import sys\nsys.exit(3)\n")
        with self.assertRaises(steps.Unavailable):
            steps.run("asr", [{"key": "a", "audio": self.wav}])
        self.assertIsNone(steps.plugin("asr"))

    def test_a_stop_before_the_run_is_cancelled_not_unavailable(self):
        with self.assertRaises(protocol.Cancelled):
            steps.run("asr", [{"key": "a", "audio": self.wav}], should_stop=lambda: True)
        self.assertIsNotNone(steps.plugin("asr"))


def page_ts():
    """The studio page's ts() in Python (index.html): a server's message word for word in SERVER_TEXT, else the first
    srv() pattern it matches, each part translated the same way; what neither knows is left as it is."""
    import re

    from tests.test_studio_i18n import LIT, js_string, page, table

    src = page()
    zh = table(src)["zh"]
    script = src[src.index("const SRV = ["):]
    srvs = [(js_string(m.group(1)), js_string(m.group(2))) for m in re.finditer(r"(?<![\w.$])srv\(" + LIT + r",\s*" + LIT + r"\)", script)]
    server = {js_string(x) for x in re.findall(LIT, re.search(r"const SERVER_TEXT = new Set\(\[(.*?)\]\);", script, re.S).group(1))}

    def ts(m):
        if m in server:
            return zh[m]
        for pattern, key in srvs:
            g = re.fullmatch(pattern, m, re.S)
            if g:
                out = zh[key]
                for k, part in enumerate(g.groups(), 1):
                    out = out.replace(f"{{{k}}}", ts(part or ""))
                return out
        return m
    return ts


class Sentences(StepsCase):
    """Every sentence a step's job can end with (sentence(), and run()'s two rarer ones) is shown in Chinese on the
    page, alone and inside a bank build's failed step (pipeline/buildbank.py)."""

    def said(self, step):
        from types import SimpleNamespace

        p = SimpleNamespace(id="acme.model", name="Acme Model", manifest=SimpleNamespace(serves=lambda op: False))
        out = []
        with mock.patch.object(steps, "_pick", return_value=(None, "Acme Model is not installed", p)):
            out.append(steps.sentence(step))
            with mock.patch.dict(steps._state["unavailable"], {"acme.model": "its environment is not set up"}):
                out.append(steps.sentence(step))
        with mock.patch.object(steps, "_pick", return_value=(None, "no plugin answers it here", None)):
            out.append(steps.sentence(step))
        for plugin_, sentence in ((p, "x"), (None, "")):  # a plugin that does not serve the op; none and nothing to say
            with mock.patch.object(steps, "plugin", return_value=None), mock.patch.object(steps, "sentence", return_value=sentence):
                with self.assertRaises(steps.Unavailable) as cm:
                    steps.run(step, [{"key": "a", "audio": self.wav}], plugin_=plugin_)
            out.append(str(cm.exception))
        return out

    def test_every_sentence_is_shown_in_chinese(self):
        ts = page_ts()
        zh_job = {step: ts(job) for step, job in steps.JOBS.items()}
        self.assertTrue(all(zh_job[s] != steps.JOBS[s] for s in steps.JOBS), zh_job)
        for step, job in steps.JOBS.items():
            texts = self.said(step)
            self.assertEqual(len(set(texts)), 5, texts)
            for text in texts:
                for shown in (text, f"speech recognition: ingest stopped with exit code 1: {text}"):
                    got = ts(shown)
                    self.assertIn(zh_job[step], got, shown)
                    self.assertNotIn(job, got, shown)
