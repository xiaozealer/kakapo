"""llm.py's requests on the chat plugin's worker (services/steps.py "chat"); the user's sentence when that worker cannot
answer here; a chat model in a folder of the user's own asked in this process. The worker is the shipped Director worker over the real llm_builtin with stand-ins for loading and generating
(tests/plugins_audio/director_standin.py); no model is loaded."""
import json
import os
import shutil
import sys
import threading
from pathlib import Path
from unittest import mock

from kakapo import config, llm, llm_builtin, memory
from kakapo.runtime import registry as rg
from kakapo.runtime.pool import Pool
from kakapo.services import steps
from tests.helpers import WorkspaceCase

ROOT = Path(__file__).resolve().parent.parent
STANDIN = ROOT / "tests" / "plugins_audio" / "director_standin.py"
PLUGIN = "kakapo.director-2b"
ANSWER = llm.obj({"prompt": {"type": "string"}, "max_tokens": {"type": "integer"}, "path": {"type": "string"}})


class ChatCase(WorkspaceCase):
    """A "bundled" copy of the Director 2B plugin whose worker is the stand-in, and its weights folder as the chat model in use."""

    def setUp(self):
        super().setUp()
        self.root = Path(self.ws) / "bundled"
        shutil.copytree(ROOT / "src/kakapo/plugins" / PLUGIN, self.root / PLUGIN)
        (self.root / PLUGIN / "worker.py").write_text(
            f"import os, runpy\nos.environ['VS_STANDIN_PLUGIN'] = {PLUGIN!r}\nrunpy.run_path({str(STANDIN)!r}, run_name='__main__')\n")
        self.env = mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "mlx", "KAKAPO_MODELS": str(Path(self.ws) / "work/models")})
        self.env.start()
        os.environ.pop("KAKAPO_LLM_PATH", None)
        self.folder = config.llm_download_dir("director-2b")
        self.folder.mkdir(parents=True)
        for f in ("config.json", "tokenizer.json", "model.safetensors"):
            (self.folder / f).write_text("{}")
        self.assertEqual(config.llm_path(), self.folder)
        self.reg = rg.Registry(backend="mlx", bundled=self.root, installed=False)
        self.pool = Pool(lambda plugin: sys.executable, workspace=self.ws, env=lambda: dict(os.environ))
        steps.refresh()
        steps.use(registry=self.reg, pool=self.pool)
        self.patches = [mock.patch.object(steps, "installed", return_value=True), mock.patch.dict(llm_builtin.PACKAGES, {"mlx": (), "torch": ()})]
        for p in self.patches:
            p.start()
        llm._WORKERS.clear()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.pool.stop_all()
        llm._WORKERS.clear()
        steps._state.update(registry=None, pool=None, own_pool=False, unavailable={})
        self.env.stop()
        super().tearDown()

    def no_direct_call(self):
        return mock.patch.object(llm_builtin, "complete", side_effect=AssertionError("asked in this process"))


class OnTheWorker(ChatCase):
    def test_ask_is_answered_by_the_worker_and_the_model_is_not_loaded_here(self):
        self.assertEqual(steps.plugin("chat").id, PLUGIN)
        before = dict(llm.STATS)
        with self.no_direct_call():
            out = llm.ask("split this", ANSWER, max_tokens=123)
        self.assertEqual(out, {"prompt": "split this", "max_tokens": 123, "path": str(self.folder)})
        self.assertEqual((llm.STATS["calls"] - before["calls"], llm.STATS["prompt_tokens"] - before["prompt_tokens"],
                          llm.STATS["completion_tokens"] - before["completion_tokens"]), (1, 2, 5))  # the worker's usage
        self.assertFalse(llm_builtin.loaded())
        self.assertTrue(llm.ready())
        self.assertEqual(llm.loaded_path(), self.folder)

    def test_the_text_and_usage_are_what_llm_builtin_complete_returns(self):
        text, usage = llm.complete("free text LONG", None, 7)
        self.assertEqual(json.loads(text)["schema"], None)
        self.assertEqual(usage, {"prompt_tokens": 3, "completion_tokens": 7})

    def test_the_worker_is_the_memory_resident_named_by_the_plugin_not_llm(self):
        self.assertEqual(llm.room(), (PLUGIN, 4.7))
        llm.ensure()
        self.assertTrue(llm.ready())
        self.assertIn(PLUGIN, memory.loaded())
        self.assertNotIn("llm", memory.loaded())
        llm.unload()  # Unload Models, or another chat model chosen: the worker is stopped
        self.assertFalse(llm.ready())
        self.assertIsNone(llm.loaded_path())
        self.assertNotIn(PLUGIN, memory.loaded())

    def test_requests_from_several_threads_queue_and_all_are_answered(self):
        os.environ["VS_STANDIN_DELAY"] = "0.2"
        got, errors = {}, []

        def one(i):
            try:
                got[i] = llm.ask(f"q{i}", ANSWER)["prompt"]
            except Exception as ex:  # noqa: BLE001
                errors.append(ex)

        with self.no_direct_call():
            ts = [threading.Thread(target=one, args=(i,)) for i in range(4)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(60)
        self.assertEqual((errors, got), ([], {i: f"q{i}" for i in range(4)}))
        self.assertEqual(self.pool.stats(steps.plugin("chat"))["loads"], 1)

    def test_a_request_still_waiting_when_its_time_is_up_is_not_sent(self):
        llm.ensure()
        with self.pool.gpu:  # another run holds the lane
            with self.assertRaises(TimeoutError):
                llm.complete("late", ANSWER, 100, timeout=0.3)

    def test_an_item_that_failed_is_raised_as_a_failed_call_is_and_retried(self):
        with self.no_direct_call(), self.assertRaises(RuntimeError) as cm:
            llm.ask("SLOW", ANSWER, retries=1)
        self.assertIn("took longer", str(cm.exception))

    def test_no_model_raises_the_same_error_without_asking(self):
        with mock.patch.object(llm_builtin, "problem", return_value="there is no chat model in X"), self.no_direct_call():
            with self.assertRaises(llm_builtin.Unavailable) as cm:
                llm.ask("x", ANSWER)
            self.assertEqual(str(cm.exception), "there is no chat model in X")
            with self.assertRaises(llm_builtin.Unavailable):
                llm.ensure()
        self.assertNotIn(PLUGIN, memory.loaded())


class NotHere(ChatCase):
    SENTENCE = ("Reading the text with the chat model needs Kakapo Director 2B, which is not set up here: set it up "
                "under Models, or choose another plugin for it with `python -m kakapo.services.steps --set chat=<plugin id>`.")

    def test_a_director_not_set_up_is_the_users_sentence_and_nothing_loads_here(self):
        with mock.patch.object(steps, "installed", return_value=False), self.no_direct_call(), \
                mock.patch.object(llm_builtin, "load", side_effect=AssertionError("loaded in this process")):
            with self.assertRaises(llm_builtin.Unavailable) as cm:
                llm.ask("p", ANSWER)
            self.assertEqual(str(cm.exception), self.SENTENCE)
            with self.assertRaises(llm_builtin.Unavailable):
                llm.ensure()
            self.assertEqual(llm.why_not(), self.SENTENCE)
            self.assertFalse(llm.ready())
            self.assertIsNone(llm.loaded_path())
            self.assertEqual(llm.room()[0], PLUGIN)  # the worker it would be, not this process
        self.assertEqual(self.pool.clients, {})

    def test_a_worker_that_cannot_start_is_the_users_sentence_and_stays_so(self):
        steps.use(pool=Pool(lambda plugin: str(Path(self.ws) / "no-python"), workspace=self.ws))
        with self.no_direct_call(), mock.patch.object(llm_builtin, "load", side_effect=AssertionError("loaded in this process")):
            for _ in range(2):  # the second is refused at once
                with self.assertRaises(llm_builtin.Unavailable) as cm:
                    llm.ask("p", ANSWER)
                self.assertTrue(str(cm.exception).startswith("Reading the text with the chat model needs Kakapo Director 2B, "
                                                             "whose worker could not start here ("), str(cm.exception))
            with self.assertRaises(llm_builtin.Unavailable):
                llm.ensure()
        self.assertIsNone(steps.plugin("chat"))

    def test_ensure_says_the_sentence_when_the_worker_cannot_start(self):
        with mock.patch.object(steps, "run", side_effect=steps.Unavailable("the sentence")), \
                mock.patch.object(llm_builtin, "load", side_effect=AssertionError("loaded in this process")), \
                self.assertRaisesRegex(llm_builtin.Unavailable, "^the sentence$"):
            llm.ensure()

    def test_a_cut_off_answer_is_asked_again_with_twice_the_tokens(self):
        sent = []
        answers = [{"ok": True, "key": "q", "text": '{"prompt": "cut', "usage": {"prompt_tokens": 3, "completion_tokens": 10}, "flags": ["cut_off"]},
                   {"ok": True, "key": "q", "text": '{"prompt": "whole", "max_tokens": 20, "path": "w"}', "usage": {"prompt_tokens": 3, "completion_tokens": 12}, "flags": []}]

        def run(step, items, **kw):
            sent.append(items[0]["max_tokens"])
            return [answers.pop(0)]

        with mock.patch.object(steps, "run", run), self.no_direct_call():
            self.assertEqual(llm.ask("p", ANSWER, max_tokens=10)["prompt"], "whole")
        self.assertEqual(sent, [10, 20])

    def test_a_chat_model_of_the_users_own_is_asked_here(self):
        own = Path(self.ws) / "my-model"
        shutil.copytree(self.folder, own)
        os.environ["KAKAPO_LLM_PATH"] = str(own)
        self.assertIsNone(steps.plugin("chat"))
        with mock.patch.object(steps, "run", side_effect=AssertionError("sent to the worker")), \
                mock.patch.object(llm_builtin, "complete", return_value=('{"prompt": "p", "max_tokens": 1, "path": "own"}', {})):
            self.assertEqual(llm.ask("p", ANSWER)["path"], "own")
