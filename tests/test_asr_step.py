"""kakapo.asr's sentences made only by the "asr" step's plugin worker (services/steps.py; by default the bundled
Qwen3-ASR plugin): the worker's answer gives the lines the plugin's own clauses give, a worker that cannot start or a
call no plugin can answer is the user's sentence (speech_models.Unready), and untimed text is asked only of a plugin
that promises it (tests/test_recognition_steps.py). No models: steps.plugin/steps.run are stood in for, or a stand-in
plugin answers (tests/plugins)."""
import importlib.util
import sys
import unittest
from pathlib import Path
from unittest import mock

from kakapo import asr
from kakapo.runtime import manifest as mf
from kakapo.runtime import protocol
from kakapo.services import steps
from kakapo.speech_models import Unready
from tests.test_steps import StepsCase

PLUGIN = Path(asr.__file__).resolve().parent / "plugins" / "qwen.qwen3-asr"


def plugin_module(name):
    """A module of the bundled plugin's folder (which holds its own _vs_worker and qwen_asr), loaded by path."""
    sys.path.insert(0, str(PLUGIN))
    try:
        spec = importlib.util.spec_from_file_location("qwen3_asr_" + name, PLUGIN / f"{name}.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(PLUGIN))


qa = plugin_module("qwen_asr")


def worker_assign():
    """The bundled worker's assign()."""
    return plugin_module("worker").assign


def timed(text, step=0.5, drop=""):
    units = [m.group() for m in qa.UNIT.finditer(text)]
    return [(u, k * step, k * step + 0.4) for k, u in enumerate(units) if u not in drop]


def worker_result(pieces, lang, assign):
    """What the bundled worker answers for pieces [(text, units, offset)] (its run_item, without the model)."""
    segs = []
    for text, units, offset in pieces:
        cl = qa.clauses(text, units, offset=offset)
        words = assign([(u, float(s) + offset, float(e) + offset) for u, s, e in units], cl)
        for c, w in zip(cl, words):
            segs.append({"id": f"s{len(segs) + 1}", "start": c["start"], "end": c["end"], "text": c["text"], "speaker": None, "words": w})
    return {"ok": True, "key": "k", "lang": lang, "segments": segs, "flags": []}


def direct_sentences(pieces):
    """The plugin's clauses for the same pieces (what the studio's own recogniser gave before it moved there)."""
    out = []
    for text, units, offset in pieces:
        out += qa.clauses(text, units, offset=offset)
    return out


class Mapping(unittest.TestCase):
    """from_result() gives, for the worker's answer, the lines of the plugin's own clauses for the same recognition."""

    @classmethod
    def setUpClass(cls):
        cls.assign = staticmethod(worker_assign())

    def check(self, pieces, lang, text):
        got = asr.from_result("/a.wav", worker_result(pieces, lang, self.assign), 1.234)
        self.assertEqual(got["sentences"], direct_sentences(pieces))  # start, end, text and every character's time
        self.assertEqual((got["path"], got["lang"], got["secs"], got["text"]), ("/a.wav", lang, 1.2, text))

    def test_chinese_with_quotes_a_dropped_unit_and_an_untimed_clause(self):
        text = "我们停下，他说：“走吧！”好。一二，三。"
        self.check([(text, timed(text, drop="停三"), 0.0)], "zh", text)

    def test_english_and_a_chinese_sentence_inside_it(self):
        text = "Good evening, and welcome back. 欢迎回到节目。今天我们来聊一聊。 Welcome back to the show, don't go."
        self.check([(text, timed(text), 0.0)], "en", text)

    def test_two_pieces_take_their_offsets(self):
        a, b = "第一段，有两句。", "第二段。"
        self.check([(a, timed(a), 0.0), (b, timed(b), 120.0)], "zh", a + b)

    def test_a_mark_inside_a_word_cannot_give_qwens_own_text(self):
        """Why the answer carries Qwen's own text (own_text): the segments cannot give it back."""
        text = "It rose 3.5 percent in the U.S. last year."
        got = asr.from_result("/a.wav", worker_result([(text, timed(text), 0.0)], "en", self.assign), 0.0)
        self.assertEqual(got["sentences"], direct_sentences([(text, timed(text), 0.0)]))
        self.assertNotEqual(got["text"], text)

    def test_a_failed_item_is_an_error_line(self):
        got = asr.from_result("/a.wav", {"ok": False, "key": None, "error": {"code": "invalid", "message": "The input audio could not be read."}}, 0.0)
        self.assertEqual(got, {"path": "/a.wav", "error": "invalid: The input audio could not be read."})

    def test_no_speech(self):
        got = asr.from_result("/a.wav", {"ok": True, "key": "k", "lang": None, "segments": [], "flags": ["no_speech"]}, 0.0)
        self.assertEqual({k: got[k] for k in ("text", "lang", "sentences")}, {"text": "", "lang": None, "sentences": []})


def answer(path, text="一句。"):
    return {"ok": True, "key": path, "lang": "zh", "segments": [{"id": "s1", "start": 0.5, "end": 1.0, "text": text, "speaker": None,
                                                                 "words": [{"start": 0.5, "end": 0.7, "text": text[0]}, {"start": 0.7, "end": 1.0, "text": text[1]}]}], "flags": []}


class Seam(unittest.TestCase):
    """transcribe()/sentences() ask only the plugin; nothing runs in a process of the studio's own."""

    def setUp(self):
        self.paths = ["/tmp/aaaa.wav", "/tmp/bbbb.wav", "/tmp/broken.wav"]

    def worker(self, p="the plugin"):
        runs = []

        def run(step, items, options=None, should_stop=None, expected=None, job=None, plugin_=None):
            runs.append((step, items, plugin_))
            path = items[0]["audio"]
            if "broken" in path:
                return [{"ok": False, "key": None, "error": {"code": "invalid", "message": "The input audio could not be read."}}]
            return [answer(path)]

        return runs, mock.patch.multiple(steps, plugin=mock.Mock(return_value=p), run=run)

    def test_timed_sentences_come_from_the_worker_one_file_per_run_in_order(self):
        runs, patches = self.worker()
        seen = []
        with patches:
            res = asr.transcribe(self.paths, timed=True, on_result=lambda n, x: seen.append((n, x["path"])))
        self.assertEqual([r[0] for r in runs], ["asr"] * 3)
        self.assertEqual([r[1] for r in runs], [[{"key": p, "audio": p, "words": True}] for p in self.paths])
        self.assertEqual({r[2] for r in runs}, {"the plugin"})
        self.assertEqual(list(res), self.paths)
        self.assertEqual(seen, [(1, self.paths[0]), (2, self.paths[1]), (3, self.paths[2])])
        self.assertEqual(res[self.paths[0]]["sentences"], [{"start": 0.5, "end": 1.0, "text": "一句。", "ts": [[0.5, 0.7], [0.7, 1.0]]}])
        self.assertEqual((res[self.paths[0]]["text"], res[self.paths[0]]["lang"]), ("一句。", "zh"))
        self.assertEqual(res[self.paths[2]], {"path": self.paths[2], "error": "invalid: The input audio could not be read."})

    def test_a_failed_file_is_an_error_naming_it_as_before(self):
        _, patches = self.worker()
        with patches:
            self.assertEqual(asr.sentences(self.paths[:2]), [[{"start": 0.5, "end": 1.0, "text": "一句。", "ts": [[0.5, 0.7], [0.7, 1.0]]}]] * 2)
            with self.assertRaisesRegex(RuntimeError, "broken.wav"):
                asr.sentences(self.paths)

    def test_a_worker_that_cannot_start_is_the_users_sentence(self):
        seen = []
        said = "Recognising speech needs Qwen3-ASR, whose worker could not start here (no env): ..."
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value="p"), run=mock.Mock(side_effect=steps.Unavailable(said))):
            with self.assertRaises(Unready) as cm:
                asr.transcribe(self.paths, timed=True, on_result=lambda n, x: seen.append(n))
        self.assertEqual(str(cm.exception), said)  # steps.Unavailable's sentence, as it is
        self.assertEqual(seen, [])

    def test_files_the_worker_made_are_given_before_it_stops(self):
        calls = []

        def run(step, items, **kw):
            calls.append(items[0]["audio"])
            if len(calls) > 1:
                raise steps.Unavailable("gone")
            return [answer(items[0]["audio"])]

        seen = []
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value="p"), run=run):
            with self.assertRaises(Unready):
                asr.transcribe(self.paths, timed=True, on_result=lambda n, x: seen.append((n, x["path"])))
        self.assertEqual(seen, [(1, self.paths[0])])
        self.assertEqual(calls, self.paths[:2])

    def test_a_worker_failure_on_one_file_costs_only_that_file(self):
        def run(step, items, **kw):
            if "bbbb" in items[0]["audio"]:
                raise protocol.WorkerError("the worker stopped")
            return [answer(items[0]["audio"])]

        with mock.patch.multiple(steps, plugin=mock.Mock(return_value="p"), run=run):
            res = asr.transcribe(self.paths[:2], timed=True)
        self.assertIn("sentences", res[self.paths[0]])
        self.assertIn("the worker stopped", res[self.paths[1]]["error"])

    def test_untimed_text_without_a_plugin_that_promises_it_is_the_users_sentence(self):
        never = mock.Mock(side_effect=AssertionError("ran"))
        timed_only = mock.Mock()
        timed_only.manifest.op.return_value = mf.Op(contract="transcribe/1")  # promises neither untimed nor own_text
        # steps gives no plugin when the call needs untimed and own_text and the step's promises neither
        timed_step = mock.Mock(side_effect=lambda step, needs=(): None if needs else timed_only)
        said = mock.Mock(return_value="Recognising speech needs a model that is set up here, and none is: ...")
        with mock.patch.multiple(steps, plugin=timed_step, run=never, why_not=mock.Mock(return_value="it does not promise untimed text"), sentence=said):
            with self.assertRaises(Unready) as cm:
                asr.transcribe(self.paths)
        self.assertEqual(str(cm.exception), said.return_value)
        self.assertEqual(said.call_args.args, ("asr", asr.needs(False)))  # the sentence for this call's needs


class StandIn(StepsCase):
    """The whole way through the pool, with the stand-in recogniser as the "asr" row's plugin."""

    def test_timed_sentences_from_a_running_worker(self):
        self.assertIsNotNone(steps.plugin("asr", needs=asr.needs(True)))
        seen = []
        res = asr.transcribe([self.wav, self.wav + ".missing"], timed=True, on_result=lambda n, x: seen.append(n))
        got = res[self.wav]
        self.assertEqual([(s["start"], s["end"], s["text"]) for s in got["sentences"]], [(0.0, 2.0, "part 1"), (2.0, 3.0, "part 2")])
        self.assertEqual(got["sentences"][0]["ts"], [[0.0, 1.0]] * 4 + [[1.0, 2.0]])  # "part" then "1"
        self.assertEqual((got["text"], got["lang"]), ("part 1 part 2", "en"))
        self.assertGreaterEqual(got["secs"], 0.0)
        self.assertIn("error", res[self.wav + ".missing"])
        self.assertEqual(seen, [1, 2])
        self.assertTrue(steps.loaded("asr"))  # it stays loaded for the next call
        self.assertEqual(asr.sentences([self.wav])[0], got["sentences"])


if __name__ == "__main__":
    unittest.main()
