"""kakapo.asr (Qwen3-ASR for uploads and bank texts) through a stand-in "asr" step, the Qwen plugin's own text and
time handling (plugins/qwen.qwen3-asr/qwen_asr.py, loaded by path), and the bank's agreement check. No models."""
import importlib.util
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from unittest import mock

from kakapo import asr
from kakapo.services import steps
from kakapo.speech_models import Unready

QWEN = Path(__file__).resolve().parent.parent / "src" / "kakapo" / "plugins" / "qwen.qwen3-asr"


def plugin_module(name):
    """A module of the Qwen plugin's folder, loaded by path (its folder first on sys.path, as the worker runs)."""
    sys.path.insert(0, str(QWEN))
    try:
        spec = importlib.util.spec_from_file_location("vs_test_asr_" + name, QWEN / f"{name}.py")
        mod = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(QWEN))


qa = plugin_module("qwen_asr")


class Plugin:
    id, name = "qwen.qwen3-asr", "Qwen3-ASR"


def answer(step, items, **kw):
    """The stand-in worker: "words of <file name>" for each file, two timed sentences when times are asked; a path
    containing "broken" is a failed item."""
    i = items[0]
    if "broken" in i["audio"]:
        return [{"ok": False, "key": i["key"], "error": {"code": "invalid", "message": "cannot read"}}]
    r = {"ok": True, "key": i["key"], "lang": "en", "text": f"words of {os.path.basename(i['audio'])[:4]}", "segments": []}
    if i.get("times", True):
        r["segments"] = [{"id": "s1", "start": 0.5, "end": 1.5, "text": "第一句，", "speaker": None, "words": []},
                         {"id": "s2", "start": 2.0, "end": 3.0, "text": "第二句。", "speaker": None, "words": []}]
    return [r]


def stand_in(run=answer):
    return mock.patch.multiple(steps, plugin=mock.Mock(return_value=Plugin()), run=run)


class LangCode(unittest.TestCase):
    def test_model_names_become_iso_codes(self):
        self.assertEqual(qa.lang_code("Chinese"), "zh")
        self.assertEqual(qa.lang_code("English"), "en")
        self.assertEqual(qa.lang_code(["Chinese"]), "zh")
        self.assertIsNone(qa.lang_code(None))
        self.assertIsNone(qa.lang_code([]))
        self.assertIsNone(qa.lang_code("None"))  # what the model reports for audio without speech

    def test_an_unknown_language_is_kept(self):
        self.assertEqual(qa.lang_code("Thai"), "Thai")
        self.assertEqual(qa.lang_code("vi"), "vi")


class Transcribe(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.paths = [os.path.join(self.dir, n) for n in ("aaaa.wav", "bbbb.wav", "broken.wav")]

    def test_every_file_gets_its_words_or_its_error_by_absolute_path(self):
        seen = []
        with stand_in():
            res = asr.transcribe(self.paths, on_result=lambda n, x: seen.append(n))
        self.assertEqual(res[self.paths[0]]["text"], "words of aaaa")
        self.assertEqual(res[self.paths[1]]["lang"], "en")
        self.assertEqual(res[self.paths[2]]["error"], "invalid: cannot read")
        self.assertEqual(seen, [1, 2, 3])  # progress as each file is done

    def test_no_files_runs_nothing(self):
        never = mock.Mock(side_effect=AssertionError("asked"))
        with mock.patch.multiple(steps, plugin=never, run=never):
            self.assertEqual(asr.transcribe([]), {})

    def test_a_worker_that_fails_on_a_file_is_that_files_error(self):
        with stand_in(mock.Mock(side_effect=RuntimeError("answered 0 of 1 items"))):
            res = asr.transcribe(self.paths[:1])
        self.assertIn("answered 0 of 1 items", res[self.paths[0]]["error"])

    def test_no_plugin_is_the_users_sentence(self):
        said = mock.Mock(return_value="Recognising speech needs Qwen3-ASR, which is not set up here: ...")
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=None), why_not=mock.Mock(return_value="not installed"), sentence=said):
            with self.assertRaises(Unready) as cm:
                asr.transcribe(self.paths)
        self.assertEqual(str(cm.exception), said.return_value)  # steps.sentence's, for the plugin chosen for the step
        self.assertEqual(said.call_args.args[0], "asr")


class Models(unittest.TestCase):
    def test_the_models_page_downloads_what_each_build_loads(self):
        from kakapo import models

        for b in ("mlx", "cuda"):
            entry = next(m for m in models.CATALOGUE if m["id"] == "asr" and m["backend"] == b)
            self.assertEqual((entry["env"], tuple(entry["weights"][1])), ("voxcpm", qa.MODELS[b]))
        self.assertNotIn("whisper", [m["id"] for m in models.CATALOGUE])

    def test_music_removal_loads_the_file_the_models_page_downloads(self):
        from pathlib import Path

        from kakapo import models

        plugin = Path(models.__file__).parent / "plugins" / "kimberleyjensen.mel-band-roformer" / "roformer_model.py"
        spec = importlib.util.spec_from_file_location("roformer_model_file", plugin)  # the plugin's own model code
        rm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rm)
        self.assertEqual(rm.MODEL, models.SEPARATOR_MODEL)
        self.assertEqual(models.SEPARATOR_MODEL, "vocals_mel_band_roformer.ckpt")


class LazyAligner(unittest.TestCase):
    """Exercise the bundled worker and recogniser with only the backend libraries stood in for."""

    @contextmanager
    def worker(self, backend, fail_first=False):
        import numpy as np

        speech, aligner = mock.MagicMock(), mock.MagicMock()
        speech.generate.return_value = SimpleNamespace(text="Hello.", language="English")
        word = dict(text="Hello", start_time=0.1, end_time=0.6)
        aligner.generate.return_value = SimpleNamespace(items=[SimpleNamespace(**word)])
        results = [speech, OSError("missing aligner"), aligner] if fail_first else [speech, aligner]
        loads = mock.Mock(side_effect=results)

        torch, transformers = mock.MagicMock(), mock.Mock()
        torch.cuda.is_available.return_value = True
        transformers.AutoModelForMultimodalLM.from_pretrained = loads
        transformers.AutoModelForTokenClassification.from_pretrained = loads
        speech.to.return_value.eval.return_value = speech
        aligner.to.return_value.eval.return_value = aligner
        processor, align_processor = mock.Mock(), mock.Mock()
        processors = transformers.AutoProcessor.from_pretrained
        processors.side_effect = [processor, align_processor, align_processor]
        processor.apply_transcription_request.return_value.to.return_value = {"input_ids": mock.Mock(shape=(1, 2))}
        processor.decode.return_value = [{"transcription": "Hello.", "language": "English"}]
        inputs = mock.Mock()
        inputs.to.return_value = {"input_ids": [1]}
        align_processor.prepare_forced_aligner_inputs.return_value = (inputs, [["Hello"]])
        align_processor.decode_forced_alignment.return_value = [[word]]
        if backend == "cuda":
            speech.generate.return_value = mock.MagicMock()

        modules = {"qwen_asr": qa, "mlx_audio.stt": SimpleNamespace(load=loads), "torch": torch, "transformers": transformers}
        with mock.patch.dict(sys.modules, modules):
            worker = plugin_module("worker").Qwen3ASR()
            worker.variant = backend
            worker.read_audio = mock.Mock(return_value=(np.zeros(qa.SR), qa.SR))
            worker.load({}, "", "", {}, mock.Mock())
            yield worker, loads, processors

    def test_same_worker_loads_only_the_models_needed_by_each_item(self):
        for backend, (asr_id, align_id) in qa.MODELS.items():
            with self.subTest(backend=backend), self.worker(backend) as (worker, loads, processors):
                self.assertEqual(worker.run_item("transcribe/1", {"times": False}, {}, mock.Mock()),
                                 {"text": "Hello.", "lang": "en", "segments": [], "flags": ["untimed"]})
                with mock.patch.object(worker.rec, "transcribe", return_value=("", None)):
                    self.assertEqual(worker.run_item("transcribe/1", {}, {}, mock.Mock())["flags"], ["no_speech"])
                self.assertEqual([c.args[0] for c in loads.call_args_list], [asr_id])
                self.assertEqual(processors.call_args_list, [mock.call(asr_id)] if backend == "cuda" else [])
                first = worker.run_item("transcribe/1", {"words": False}, {}, mock.Mock())
                self.assertEqual(first["segments"][0]["end"], 0.6)
                second = worker.run_item("transcribe/1", {"times": True}, {}, mock.Mock())
                self.assertEqual(second["segments"][0]["words"], [{"text": "Hello", "start": 0.1, "end": 0.6}])
                self.assertEqual([c.args[0] for c in loads.call_args_list], [asr_id, align_id])
                if backend == "cuda":
                    self.assertEqual(processors.call_args_list, [mock.call(asr_id), mock.call(align_id)])

    def test_failed_alignment_load_does_not_break_transcription_or_prevent_retry(self):
        for backend, (asr_id, align_id) in qa.MODELS.items():
            with self.subTest(backend=backend), self.worker(backend, fail_first=True) as (worker, loads, _):
                with self.assertRaisesRegex(OSError, "missing aligner"):
                    worker.run_item("transcribe/1", {}, {}, mock.Mock())
                self.assertEqual(worker.run_item("transcribe/1", {"times": False}, {}, mock.Mock())["text"], "Hello.")
                self.assertEqual(worker.run_item("transcribe/1", {}, {}, mock.Mock())["segments"][0]["end"], 0.6)
                self.assertEqual([c.args[0] for c in loads.call_args_list], [asr_id, align_id, align_id])

    def test_concurrent_first_alignment_loads_once(self):
        ready = Barrier(4, timeout=5)

        def align(rec):
            ready.wait()
            return rec.align([], "Hello.", "English")

        with self.worker("mlx") as (worker, loads, _), ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(align, worker.rec) for _ in range(4)]
            for result in futures:
                self.assertEqual(result.result(), [("Hello", 0.1, 0.6)])
            self.assertEqual(loads.call_count, 2)

    def test_cancel_between_recognition_and_timing_skips_the_load(self):
        with self.worker("mlx") as (worker, loads, _):
            progress = mock.Mock(side_effect=[None, InterruptedError("cancelled")])
            with self.assertRaisesRegex(InterruptedError, "cancelled"):
                worker.run_item("transcribe/1", {}, {}, progress)
            loads.assert_called_once_with(qa.MODELS["mlx"][0])

    def test_alignment_disabled_does_not_look_up_a_second_model(self):
        load = mock.Mock()
        with mock.patch.dict(sys.modules, {"mlx_audio.stt": SimpleNamespace(load=load)}):
            recogniser = qa.Recogniser(timed=False, backend="mlx")
            with self.assertRaisesRegex(RuntimeError, "timed=True"):
                recogniser.align([], "Hello.", "English")
        load.assert_called_once_with(qa.MODELS["mlx"][0])


class Clauses(unittest.TestCase):
    """qwen_asr.clauses: Qwen's text and the aligner's timed units -> clauses with times."""

    @staticmethod
    def timed(text, step=0.5):
        units = [m.group() for m in qa.UNIT.finditer(text)]
        return [(u, k * step, k * step + 0.4) for k, u in enumerate(units)]

    def test_a_clause_ends_after_each_mark_and_takes_its_units_times(self):
        text = "我们停下，他说：“走吧！”好。"
        out = qa.clauses(text, self.timed(text), offset=10.0)
        self.assertEqual([c["text"] for c in out], ["我们停下，", "他说：", "“走吧！”", "好。"])  # the closing quote stays
        self.assertEqual((out[0]["start"], out[0]["end"]), (10.0, 11.9))  # 4 units: 10.0 .. 10.0 + 1.5 + 0.4
        self.assertEqual(out[2]["start"], 13.0)  # 走 is the 7th unit

    def test_a_latin_name_is_one_unit_and_does_not_swallow_the_chinese_after_it(self):
        self.assertEqual([m.group() for m in qa.UNIT.finditer("下。Sherry杨说don't")], ["下", "Sherry", "杨", "说", "don't"])
        text = "而下。Sherry杨对他说："
        out = qa.clauses(text, self.timed(text))
        self.assertEqual([c["text"] for c in out], ["而下。", "Sherry杨对他说："])
        self.assertEqual(out[1]["start"], 1.0)

    def test_a_unit_the_aligner_dropped_costs_only_its_own_time(self):
        text = "一二三，四五六。"
        items = [u for u in self.timed(text) if u[0] != "四"]
        out = qa.clauses(text, items)
        self.assertEqual([c["text"] for c in out], ["一二三，", "四五六。"])
        self.assertEqual(out[1]["start"], 2.0)  # from 五

    def test_a_clause_without_times_joins_its_neighbour(self):
        text = "一二，三。四五。"
        items = [u for u in self.timed(text) if u[0] != "三"]
        self.assertEqual([c["text"] for c in qa.clauses(text, items)], ["一二，三。", "四五。"])
        items = [u for u in self.timed(text) if u[0] not in "一二"]
        self.assertEqual([c["text"] for c in qa.clauses(text, items)], ["一二，三。", "四五。"])

    def test_no_text(self):
        self.assertEqual(qa.clauses("", []), [])


class Pieces(unittest.TestCase):
    def test_split_search_matches_the_full_envelope_and_skips_short_clips(self):
        import numpy as np

        with mock.patch.object(np, "convolve", side_effect=AssertionError("no cuts to find")):
            self.assertEqual(qa.recording_spans(np.zeros(0)), [])
            self.assertEqual(qa.recording_spans(np.ones(16000)), [(0, 16000)])
        n = int(qa.PIECE_S + 1) * qa.SR
        y = np.random.default_rng(7).standard_normal(n, dtype="float32")
        hop = int(0.05 * qa.SR)
        for i in (None, -3 * qa.SR, 0, 3 * qa.SR - 1):
            signal = y.copy()
            if i is not None:
                a = n // 2 + i - hop // 2
                signal[a:a + hop] = 0
            envelope = np.convolve(signal ** 2, np.ones(hop) / hop, mode="same")
            self.assertEqual(qa.recording_spans(signal), qa.pieces(n, lambda a, b: envelope[a:b]))

    def test_short_audio_is_one_piece(self):
        self.assertEqual(qa.pieces(16000 * 60, lambda lo, hi: [0] * (hi - lo)), [(0, 16000 * 60)])

    def test_long_audio_is_cut_at_the_quietest_point_near_each_even_cut(self):
        n = 16000 * 300  # 5 minutes: 3 pieces, even cuts at 100 s and 200 s
        quiet = {16000 * 101, 16000 * 198}

        def energy(lo, hi):
            return [0.0 if i in quiet else 1.0 for i in range(lo, hi)]
        self.assertEqual(qa.pieces(n, energy), [(0, 16000 * 101), (16000 * 101, 16000 * 198), (16000 * 198, n)])


class Sentences(unittest.TestCase):
    def test_timed_sentences_per_file_in_order(self):
        with stand_in():
            out = asr.sentences(["/tmp/aaaa.wav", "/tmp/bbbb.wav"])
        self.assertEqual(len(out), 2)
        self.assertEqual({k: out[1][1][k] for k in ("start", "end", "text")}, {"start": 2.0, "end": 3.0, "text": "第二句。"})

    def test_a_file_that_failed_is_an_error_naming_it(self):
        with stand_in():
            with self.assertRaises(RuntimeError) as cm:
                asr.sentences(["/tmp/aaaa.wav", "/tmp/broken.wav"])
        self.assertIn("broken.wav", str(cm.exception))


class BankAgreement(unittest.TestCase):
    def test_extra_speech_at_the_edges_and_cer(self):
        from kakapo.pipeline.bank import agreement

        self.assertEqual(agreement("我们离古城还有半天", "我们离古城还有半天。"), (0.0, 0, 0))
        cer, pre, post = agreement("我们离古城还有半天", "么想我们离古城还有半天并不")
        self.assertEqual((cer, pre, post), (0.0, 2, 2))
        self.assertAlmostEqual(agreement("天宫下的龙晕", "天空下的龙晕")[0], 1 / 6)


if __name__ == "__main__":
    unittest.main()
