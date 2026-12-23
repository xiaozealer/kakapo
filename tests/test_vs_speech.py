"""The mlx-audio runtime's speech module (plugins/kakapo.mlx-audio/_vs_speech.py, docs/design/ADAPTERS.md), run
with a fake runtime: its decoder writes small WAV files with the standard library and notes the seeds it is given, so
the take loop, retries, the choice of take, batching and clean-up are tested without MLX or PyTorch."""
import importlib.util
import os
import shutil
import struct
import sys
import tempfile
import unittest
import wave
from pathlib import Path

from kakapo.runtime import registry as rg

FOLDER = rg.BUNDLED / "kakapo.mlx-audio"
spec = importlib.util.spec_from_file_location("_vs_speech_under_test", FOLDER / "_vs_speech.py")
S = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = S  # its dataclasses look themselves up there
spec.loader.exec_module(S)

RATE = 8000


def write_wav(path, seconds, loud=True):
    n = int(RATE * seconds)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(struct.pack(f"<{n}h", *([8000 if loud else 0] * n)))


class Fake:
    """A runtime whose takes last `lengths[seed]` seconds (default 1.0), silent for the seeds in `silent`."""

    def __init__(self, lengths=None, silent=(), wrong=()):
        self.lengths, self.silent, self.wrong = dict(lengths or {}), set(silent), set(wrong)
        self.seeds, self.together, self.released = [], [], 0

    def load_model(self, folder):
        return "model"

    def lower(self, item, settings, *, ref_dur=None):
        d = item.get("direction") or {}
        n = int(d.get("takes") or 1)
        seeds = tuple(int(item.get("seed") or 0) + 7919 * k for k in range(n))
        report = {"applied": [], "approximated": {}, "dropped": [], "native": {"seeds": list(seeds)} if d.get("show_seeds", True) else {},
                  "flags": ["mine"] if d.get("flag") else []}
        return S.SpeechRequest(text=item["text"], params={"ref_dur": ref_dur, **settings}, seeds=seeds), report

    def speak(self, model, request, seed, out, progress):
        self.seeds.append(seed)
        sec = self.lengths.get(seed, 1.0)
        write_wav(out, sec, loud=seed not in self.silent)
        return S.TakeResult(out, sec + (1.0 if seed in self.wrong else 0.0))

    def speak_together(self, model, requests, seeds, outs, batch, progress):
        self.together.append(list(seeds))
        return [self.speak(model, r, s, o, progress) for r, s, o in zip(requests, seeds, outs)]

    def release(self):
        self.released += 1

    def defaults(self):
        return {"load_model": self.load_model, "lower": self.lower, "speak": self.speak}


class Runaway:
    """An adapter whose takes run on past 2 s, and are silent when their peak is nothing."""
    RETRY_OFFSETS = (100, 200)

    @staticmethod
    def assess(request, result):
        rate, frames, peak = S.wav_facts(result.path)
        if peak == 0:
            return S.Assessment("retry", reason="silent")
        if result.seconds > 2.0:
            return S.Assessment("retry", reason="runaway")
        return S.Assessment("accept")


class NoOffsets(Runaway):
    RETRY_OFFSETS = ()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.published = []

    def publish(self, p, item):
        shutil.copy(p, item["out"])
        self.published.append(p)
        return {"uri": item["out"], "dur": S.wav_facts(item["out"])[1] / RATE}

    def item(self, key="a", seed=11, **direction):
        return {"key": key, "text": "words", "seed": seed, "out": str(self.tmp / f"{key}.wav"), **({"direction": direction} if direction else {})}

    def run_line(self, fake, adapter=None, item=None, batch=1, settings=None):
        hooks = S.resolve(adapter, fake.defaults(), batch=batch)
        item = item or self.item()
        return S.line(hooks, "model", item, settings or {}, item["out"], lambda f, s: None, path=str, release=fake.release, publish=self.publish)

    def leftovers(self):
        return sorted(p.name for p in self.tmp.iterdir() if ".part" in p.name)


class SpeechModule(Base):
    def test_the_runtime_alone_keeps_its_one_take(self):
        fake = Fake()
        got = self.run_line(fake, item=self.item(show_seeds=False))
        self.assertEqual(fake.seeds, [11])
        self.assertNotIn("chosen", got["lowering"]["native"])  # a report that shows no seeds is left as it was
        self.assertEqual(got["flags"], [])
        self.assertEqual((fake.released, self.leftovers()), (1, []))

    def test_the_first_take_accepted_is_kept_and_named(self):
        fake = Fake(lengths={11: 3.0, 11 + 7919: 1.5})
        got = self.run_line(fake, NoOffsets, self.item(takes=3, flag=True))
        self.assertEqual(fake.seeds, [11, 11 + 7919, 11 + 2 * 7919])  # every take is made; the first accepted is kept
        self.assertEqual(got["lowering"]["native"]["chosen"], 1)
        self.assertEqual(got["flags"], ["mine"])  # the lowering's own flags are kept; no whole take was made again

    def test_a_take_that_runs_on_is_made_again_at_each_offset(self):
        fake = Fake(lengths={11: 3.0, 111: 2.5, 211: 1.0})
        got = self.run_line(fake, Runaway)
        self.assertEqual(fake.seeds, [11, 111, 211])
        self.assertEqual((got["lowering"]["native"]["chosen"], got["flags"]), (0, ["retried_runaway"]))
        self.assertEqual(got["audio"]["dur"], 1.0)

    def test_when_every_attempt_runs_on_the_shortest_is_kept(self):
        fake = Fake(lengths={11: 3.0, 111: 2.5, 211: 4.0})
        got = self.run_line(fake, Runaway)
        self.assertEqual(got["audio"]["dur"], 2.5)
        self.assertEqual(got["flags"], ["retried_runaway"])

    def test_without_offsets_the_shortest_take_is_kept_and_nothing_is_retried(self):
        fake = Fake(lengths={11: 3.0, 11 + 7919: 2.2, 11 + 2 * 7919: 5.0})
        got = self.run_line(fake, NoOffsets, self.item(takes=3))
        self.assertEqual(len(fake.seeds), 3)
        self.assertEqual((got["lowering"]["native"]["chosen"], got["flags"]), (1, []))

    def test_a_silent_attempt_is_never_kept_for_being_short(self):
        fake = Fake(lengths={11: 3.0, 111: 0.5, 211: 4.0}, silent={111})
        got = self.run_line(fake, Runaway)
        self.assertEqual(got["audio"]["dur"], 3.0)

    def test_when_every_attempt_is_silent_the_line_fails_and_nothing_is_published(self):
        fake = Fake(silent={11, 111, 211})
        with self.assertRaises(S.LineFailed) as e:
            self.run_line(fake, Runaway)
        self.assertEqual(e.exception.reason, "silent")
        self.assertEqual((self.published, self.leftovers(), fake.released), ([], [], 1))
        self.assertFalse(os.path.exists(self.tmp / "a.wav"))

    def test_a_take_whose_file_disagrees_with_its_length_is_never_kept(self):
        fake = Fake(lengths={11: 3.0, 11 + 7919: 0.5}, wrong={11 + 7919})
        got = self.run_line(fake, NoOffsets, self.item(takes=2))
        self.assertEqual(got["lowering"]["native"]["chosen"], 0)  # the short one said it was 1.5 s: not trusted

    def test_the_decoder_cannot_publish_or_remove_an_unassigned_file(self):
        fake = Fake()
        ref = self.tmp / "reference.wav"
        write_wav(ref, 1.0)
        fake.speak = lambda *args: S.TakeResult(str(ref), 1.0)
        with self.assertRaises(ValueError):
            self.run_line(fake)
        self.assertTrue(ref.exists())
        self.assertEqual((self.published, self.leftovers()), ([], []))

    def test_truncated_wav_and_invalid_duration_are_refused(self):
        path = self.tmp / "broken.wav"
        write_wav(path, 1.0)
        data = path.read_bytes()
        self.assertEqual(S.wav_facts(path, peak=False), (RATE, RATE, None))
        self.assertTrue(S.valid(S.TakeResult(path, float("nan"))))
        for broken in (data[:-100], data[:24] + bytes(4) + data[28:], data[:34] + bytes([1, 0]) + data[36:]):
            path.write_bytes(broken)
            self.assertTrue(S.valid(S.TakeResult(path, 1.0)))

    def test_a_failing_decoder_still_releases_and_cleans_up(self):
        fake = Fake()

        def broken(model, request, seed, out, progress):
            write_wav(out, 1.0)
            raise RuntimeError("the GPU went away")

        fake.speak = broken
        with self.assertRaises(RuntimeError):
            self.run_line(fake)
        self.assertEqual((fake.released, self.leftovers()), (1, []))

    def test_no_text_and_refused_lowering_are_the_items_fault(self):
        fake = Fake()
        with self.assertRaises(S.Invalid):
            self.run_line(fake, item={**self.item(), "text": " "})

        def refuses(item, settings, *, ref_dur=None):
            raise ValueError("an exemplar this model cannot take")

        fake.lower = refuses
        with self.assertRaises(S.Invalid):
            self.run_line(fake)

    def test_lowering_is_told_the_first_clips_length(self):
        fake = Fake()
        clip = self.tmp / "clip.wav"
        write_wav(clip, 4.0)
        item = {**self.item(), "voice": {"refs": [{"audio": "file://" + str(clip), "text": "hi"}]}}
        seen = {}
        lower = fake.lower

        def spy(item, settings, *, ref_dur=None):
            seen["dur"], seen["clip"] = ref_dur, item["voice"]["refs"][0]["audio"]
            return lower(item, settings, ref_dur=ref_dur)

        fake.lower = spy
        hooks = S.resolve(None, fake.defaults())
        S.line(hooks, "model", item, {}, item["out"], lambda f, s: None, path=lambda u: u.removeprefix("file://"),
               release=fake.release, publish=self.publish)
        self.assertEqual(seen, {"dur": 4.0, "clip": str(clip)})


class Batches(Base):
    def run_lines(self, fake, items, batch=2, stops=lambda ex: False):
        hooks = S.resolve(Runaway, {**fake.defaults(), "speak_together": fake.speak_together}, batch=batch)
        return S.lines(hooks, "model", items, {}, batch, lambda f, s: None, path=str, release=fake.release, publish=self.publish,
                       stops_run=stops)

    def test_lines_of_one_take_share_steps_and_a_last_one_is_made_alone(self):
        fake = Fake()
        items = [self.item(k, seed=i) for i, k in enumerate("abcde")] + [self.item("f", seed=50, takes=2)]
        got = self.run_lines(fake, items)
        self.assertEqual(fake.together, [[0, 1], [2, 3]])
        self.assertEqual([r["lowering"]["native"].get("batched") for r in got], [True, True, True, True, None, None])
        self.assertEqual(fake.seeds, [0, 1, 2, 3, 4, 50, 50 + 7919])  # e alone, then f's two takes
        self.assertEqual(self.leftovers(), [])

    def test_only_the_line_of_a_batch_that_ran_on_is_made_again(self):
        fake = Fake(lengths={1: 3.0})
        got = self.run_lines(fake, [self.item("a", seed=0), self.item("b", seed=1)])
        self.assertEqual(fake.together, [[0, 1]])
        self.assertEqual(fake.seeds, [0, 1, 101])
        self.assertEqual([r["flags"] for r in got], [[], ["retried_runaway"]])

    def test_reversed_batch_results_are_discarded_and_regenerated_in_order(self):
        fake = Fake(lengths={1: 0.5})
        together = fake.speak_together
        fake.speak_together = lambda *args: together(*args)[::-1]
        got = self.run_lines(fake, [self.item("a", seed=0), self.item("b", seed=1)])
        self.assertEqual([r["audio"]["dur"] for r in got], [1.0, 0.5])
        self.assertEqual(self.leftovers(), [])

    def test_an_invalid_line_is_only_lowered_once(self):
        fake = Fake()
        seen = []

        def refuse(item, settings, *, ref_dur=None):
            seen.append(item["key"])
            raise ValueError("bad clip")

        fake.lower = refuse
        got = self.run_lines(fake, [self.item()])
        self.assertIsInstance(got[0], S.Invalid)
        self.assertEqual(seen, ["a"])

    def test_a_batch_that_fails_is_made_a_line_at_a_time(self):
        fake = Fake()

        def broken(model, requests, seeds, outs, batch, progress):
            for o in outs:
                write_wav(o, 1.0)
            raise RuntimeError("a shape it cannot join")

        fake.speak_together = broken
        got = self.run_lines(fake, [self.item("a", seed=0), self.item("b", seed=1)])
        self.assertEqual(fake.seeds, [0, 1])
        self.assertEqual([r["lowering"]["native"].get("batched") for r in got], [None, None])
        self.assertEqual(self.leftovers(), [])

    def test_a_cancel_stops_the_run_and_leaves_nothing(self):
        class Cancelled(BaseException):  # the shim uses BaseException so ordinary failures cannot swallow a cancel
            pass

        fake = Fake()

        def cancelled(model, requests, seeds, outs, batch, progress):
            for o in outs:
                write_wav(o, 1.0)
            raise Cancelled()

        fake.speak_together = cancelled
        with self.assertRaises(Cancelled):
            self.run_lines(fake, [self.item("a", seed=0), self.item("b", seed=1)], stops=lambda ex: isinstance(ex, Cancelled))
        self.assertEqual((fake.seeds, self.leftovers(), self.published), ([], [], []))

    def test_one_lines_failure_is_its_own_result(self):
        fake = Fake(silent={0, 100, 200})
        got = self.run_lines(fake, [self.item("a", seed=0), self.item("b", seed=1)])
        self.assertIsInstance(got[0], S.LineFailed)
        self.assertEqual(got[1]["audio"]["dur"], 1.0)


class Resolving(unittest.TestCase):
    def defaults(self):
        f = Fake()
        return f.defaults()

    def test_what_cannot_work_is_refused_when_the_model_loads(self):
        class Together:
            @staticmethod
            def speak_together(model, requests, seeds, outs, batch, progress):
                return []

        class Undeclared:
            OPS = {"design_voice/1": lambda *a: None}

        class BadOffsets:
            RETRY_OFFSETS = (-1,)

        class BadSpeak:
            @staticmethod
            def speak(model, request, out, progress):
                return None

        class BadLower:
            @staticmethod
            def lower(item, settings):
                return None

        class BadOp:
            OPS = {"design_voice/1": None}

        cases = [(BadLower, {}, "ref_dur"), (BadOp, {"ops": ["design_voice/1"]}, "design_voice/1"),
                 (Together, {}, "batch above one"), (Undeclared, {}, "does not declare"), (BadOffsets, {}, "positive"),
                 (BadSpeak, {}, "speak cannot be called"), (None, {"ops": ["design_voice/1"]}, "nothing handles")]
        for adapter, kw, said in cases:
            with self.subTest(said), self.assertRaises(ValueError) as e:
                S.resolve(adapter, self.defaults(), **kw)
            self.assertIn(said, str(e.exception))

    def test_an_adapter_replaces_only_what_it_gives(self):
        class Own:
            DEFAULTS = {"steps": 10, "cfg": 2.0}

            @staticmethod
            def assess(request, result):
                return S.Assessment("accept")

        d = self.defaults()
        h = S.resolve(Own, d)
        self.assertIs(h.lower.__func__, d["lower"].__func__)
        self.assertEqual(h.adapted, ("assess", "DEFAULTS"))
        self.assertEqual(S.settings_of(h, {"steps": "16", "batch": 8}, {"cfg": 1}), {"steps": 16, "cfg": 1.0})
        self.assertEqual(S.settings_of(S.resolve(None, d), {"voice": "af_heart"}, {"batch": 4}), {"voice": "af_heart", "batch": 4})

    def test_another_operation_is_published_through_its_handler(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)

        class Design:
            @staticmethod
            def design(model, item, settings, out, progress):
                part = out + ".part.wav"
                write_wav(part, 1.0)
                return S.TakeResult(part, 1.0), {"native": {"instruct": item["description"]}}, []

            OPS = {"design_voice/1": design}

        fake = Fake()
        h = S.resolve(Design, fake.defaults(), ops=["design_voice/1"])
        out = str(tmp / "d.wav")
        got = S.op(h, "design_voice/1", "model", {"text": "hi", "description": "an old man", "out": out}, {}, out, lambda f, s: None,
                   path=str, release=fake.release, publish=lambda p, item: shutil.copy(p, item["out"]) and {"uri": item["out"]})
        self.assertEqual(got["lowering"], {"native": {"instruct": "an old man"}})
        self.assertEqual((sorted(x.name for x in tmp.iterdir()), fake.released), (["d.wav"], 1))

    def test_it_imports_neither_mlx_nor_torch(self):
        src = (FOLDER / "_vs_speech.py").read_text()
        self.assertNotRegex(src, r"(?m)^\s*(import|from)\s+(mlx|torch|numpy)")


if __name__ == "__main__":
    unittest.main()
