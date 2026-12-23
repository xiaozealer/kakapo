"""`kakapo plugins verify` (runtime/verify.py): what it measures, how it decides, what it keeps, and the family it
ships as tried. The workers are stand-ins (verify.Run patched): they write tones and say what they were asked to hear. No
model is loaded and nothing is downloaded."""
import dataclasses
import io
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import soundfile as sf

from kakapo import hub
from kakapo.runtime import discovery, verify
from kakapo.runtime.manifest_rules import Variant
from tests.helpers import WorkspaceCase


def tone(path, secs=2.0, sr=24000, amp=0.3, hz=220.0):
    t = np.arange(int(secs * sr)) / sr
    sf.write(str(path), (amp * np.sin(2 * np.pi * hz * t)).astype(np.float32), sr)


class Measures(unittest.TestCase):
    def test_error_rate_counts_words_or_characters(self):
        self.assertEqual(verify.error_rate("The lamp is fine.", "the lamp is fine", "en"), 0.0)
        self.assertEqual(verify.error_rate("The lamp is fine.", "the lamp fine", "en"), 0.25)
        self.assertEqual(verify.error_rate("灯没有坏。", "灯没坏", "zh"), 0.25)
        self.assertEqual(verify.error_rate("hello", "", "en"), 1.0)

    def test_faults(self):
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            ok, quiet, loud = Path(d, "ok.wav"), Path(d, "quiet.wav"), Path(d, "loud.wav")
            tone(ok), tone(quiet, amp=0.0005), tone(loud, amp=3.0)
            self.assertEqual(verify.faults(verify.look(ok), "a short line", "en"), [])
            self.assertEqual(verify.faults(verify.look(quiet)), ["silent"])
            self.assertTrue(verify.faults(verify.look(loud))[0].startswith("clipped"))
            long = Path(d, "long.wav")
            tone(long, secs=9)
            self.assertIn("it went on talking", verify.faults(verify.look(long), "Hi there.", "en")[0])
            self.assertIn("where 4 s was asked", verify.faults(verify.look(ok), dur=4.0)[0])
            self.assertEqual(verify.faults(verify.look(Path(d, "none.wav")))[0][:24], "its file cannot be read ")

    def test_voices_kept_apart_or_not(self):
        a, b = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]
        near_a = [0.95, 0.1, 0.0]
        self.assertTrue(verify.apart([a, near_a, b, b], ["n", "n", "m", "m"])["apart"])
        self.assertFalse(verify.apart([a, b, a, b], ["n", "n", "m", "m"])["apart"])

    def test_presets_give_each_voice_its_own(self):
        from kakapo.runtime.manifest_rules import Preset, Voice

        v = Voice(modes=("preset",), default_preset="af_heart", presets=(
            Preset(id="af_heart", gender="female", lang="en"), Preset(id="af_bella", gender="female", lang="en"),
            Preset(id="am_adam", gender="male", lang="en"), Preset(id="zf_x", gender="female", lang="zh")))
        got = verify.presets(SimpleNamespace(voice=v), "en")
        self.assertEqual(got, {"narrator": "af_heart", "maya": "af_bella", "tom": "am_adam"})

    def test_every_voice_speaks_twice(self):
        for lang, lines in verify.SCENE.items():
            voices = [v for v, _ in lines]
            self.assertEqual(set(voices), set(verify.VOICES), lang)
            self.assertTrue(all(voices.count(v) >= 2 for v in verify.VOICES), lang)


class FakeRun:
    """A stand-in for verify.Run: speak/1 writes a tone per voice, transcribe/1 hears `HEARS` (or the scene's line),
    embed_speaker/1 gives each voice its own direction, music/1 and sfx/1 write the length asked."""
    HEARS = None
    started = []

    def __init__(self, plugin, workspace, log):
        self.plugin = plugin
        FakeRun.started.append(plugin.id)

    def __call__(self, op, items, options=None):
        out = []
        for i in items:
            if op == "speak/1":
                v = i.get("voice") or {}
                hz = 200 + 60 * (sum(map(ord, str(v))) % 7)  # each voice its own pitch
                tone(i["out"], secs=1.5, hz=hz)
                out.append({"ok": True, "key": i["key"]})
            elif op == "transcribe/1":
                text = FakeRun.HEARS
                if text is None:  # the scene's line for this key, as said
                    text = "heard"
                out.append({"ok": True, "key": i["key"], "text": text, "segments": [{"start": 0.0, "end": 1.0, "text": text}]})
            elif op == "embed_speaker/1":
                y, _ = sf.read(i["audio"])
                f = float(np.abs(np.fft.rfft(y)).argmax())
                out.append({"ok": True, "key": i["key"], "vector": [np.cos(f / 50), np.sin(f / 50), 0.0]})
            else:
                tone(i["out"], secs=i["dur_s"], sr=44100)
                out.append({"ok": True, "key": i["key"]})
        return out

    def stop(self):
        pass


class Verify(WorkspaceCase):
    def setUp(self):
        super().setUp()
        FakeRun.started, FakeRun.HEARS = [], None
        run = mock.patch.object(verify, "Run", FakeRun)
        run.start()
        self.addCleanup(run.stop)

    def plugin(self, pid, contract, languages=("en",), voice=None, model=None):
        from kakapo.runtime.manifest_rules import Op

        op = Op(contract=contract, languages=languages, voice=voice)
        m = SimpleNamespace(id=pid, name=pid, version="1.0.0", ops=[op], op=lambda c: op if c == contract else None,
                            serves=lambda c: c == contract, model=model, protocol=1)
        return SimpleNamespace(id=pid, name=pid, manifest=m, variant=Variant("mlx", "mlx"), source="installed", folder="/x")

    def run_verify(self, target, others=(), hears=None, langs=None, ship=False):
        reg = SimpleNamespace(plugins=lambda: [target, *others], get=lambda i: next((p for p in [target, *others] if p.id == i), None))
        out = io.StringIO()
        with mock.patch.object(verify.rg, "load", return_value=reg), mock.patch.object(verify, "ready", return_value=True), \
                mock.patch.object(verify, "hearer", return_value=hears), \
                mock.patch.object(verify, "voiceprinter", return_value=self.plugin("vp", "embed_speaker/1")):
            rep = verify.verify(target.id, self.ws, langs=langs, out=out, ship_it=ship)
        return rep, out.getvalue()

    def kokoro_like(self, pid="hf.kokoro", model=None):
        from kakapo.runtime.manifest_rules import Preset, Voice

        v = Voice(modes=("preset",), default_preset="a", presets=(Preset(id="a", gender="female"), Preset(id="b", gender="female"),
                                                                   Preset(id="c", gender="male")))
        return self.plugin(pid, "speak/1", voice=v, model=model)

    def test_speech_heard_right_passes_and_is_kept(self):
        target = self.kokoro_like(model=SimpleNamespace(runtime="kakapo.mlx-audio", family="kokoro"))
        hears = self.plugin("asr", "transcribe/1")
        lines = iter(t for _, t in verify.SCENE["en"])
        with mock.patch.object(FakeRun, "__call__", autospec=True, side_effect=self.hearing(lines)):
            rep, said = self.run_verify(target, hears=hears)
        self.assertEqual(rep.verdict, "passed", said)
        part = rep.parts["en"]
        self.assertEqual(part["mean_error_rate"], 0.0)
        self.assertTrue(part["apart"]["apart"])
        self.assertEqual(len(list(Path(rep.folder).glob("en-*.wav"))), 7)
        kept = verify.records(self.ws)["hf.kokoro"]
        self.assertEqual(kept["discovery_identity"], discovery.identity(target))
        self.assertEqual((kept["verdict"], kept["family"], kept["version"]), ("passed", "kokoro", "1.0.0"))
        self.assertTrue(json.loads(Path(rep.folder, "report.json").read_text())["parts"]["en"]["lines"])

    def hearing(self, lines):
        real = FakeRun.__call__

        def call(self_, op, items, options=None):
            if op == "transcribe/1":
                return [{"ok": True, "key": i["key"], "text": next(lines)} for i in items]
            return real(self_, op, items, options)
        return call

    def test_speech_heard_wrong_fails(self):
        FakeRun.HEARS = "something else entirely"
        rep, said = self.run_verify(self.kokoro_like(), hears=self.plugin("asr", "transcribe/1"))
        self.assertEqual(rep.verdict, "failed")
        self.assertIn("wrong", said)

    def test_no_recogniser_is_unheard_not_passed(self):
        rep, said = self.run_verify(self.kokoro_like(), hears=None)
        self.assertEqual(rep.verdict, "unheard")
        self.assertIn("nobody heard the lines", said)
        self.assertIsNone(verify.records(self.ws)["hf.kokoro"]["summary"]["en"]["mean_error_rate"])

    def test_a_cloning_model_gets_clips_said_by_a_model_of_its_own_voices(self):
        from kakapo.runtime.manifest_rules import Voice

        cloner = self.plugin("cloner", "speak/1", voice=Voice(modes=("clone",), refs_min=1, refs_max=1))
        rep, said = self.run_verify(cloner, others=[self.kokoro_like()], hears=None)
        self.assertIn("said by hf.kokoro", said)
        self.assertEqual(FakeRun.started[:2], ["hf.kokoro", "cloner"])
        self.assertTrue(Path(rep.folder, "en-1-narrator.wav").is_file())

    def test_a_cloning_model_without_a_voice_maker_says_so(self):
        from kakapo.runtime.manifest_rules import Voice

        rep, said = self.run_verify(self.plugin("cloner", "speak/1", voice=Voice(modes=("clone",))), hears=None)
        self.assertEqual(rep.verdict, "failed")
        self.assertIn("set one up first", said)

    def test_music_of_the_length_asked_passes(self):
        rep, said = self.run_verify(self.plugin("mus", "music/1"))
        self.assertEqual(rep.verdict, "passed", said)
        self.assertEqual(len(rep.parts["all"]["sounds"]), 2)

    def test_a_contract_verify_does_not_do_is_refused(self):
        with self.assertRaises(verify.NotReady) as e:
            self.run_verify(self.plugin("sep", "separate/1"))
        self.assertIn("verify checks speak/1", str(e.exception))

    def test_ship_writes_the_runtimes_tried_file_and_the_family_is_then_tried(self):
        import shutil

        from kakapo.runtime import registry as rg

        bundled = Path(self.ws) / "bundled"
        shutil.copytree(rg.BUNDLED / "kakapo.mlx-audio", bundled / "kakapo.mlx-audio")
        model = Path(self.ws) / "hf.kokoro"
        model.mkdir()
        (model / "model.json").write_text(json.dumps({"repo": "mlx-community/Kokoro-82M-bf16", "revision": "abc"}))
        target = self.kokoro_like(model=SimpleNamespace(runtime="kakapo.mlx-audio", family="kokoro"))
        target.folder = str(model)
        rt_plugin = SimpleNamespace(id="kakapo.mlx-audio", folder=str(bundled / "kakapo.mlx-audio"),
                                    manifest=SimpleNamespace(version="0.6.10", serves=lambda c: False))
        lines = iter(t for _, t in verify.SCENE["en"])
        with mock.patch.object(verify.rg, "BUNDLED", bundled), \
                mock.patch.object(FakeRun, "__call__", autospec=True, side_effect=self.hearing(lines)):
            rep, said = self.run_verify(target, others=[rt_plugin], hears=self.plugin("asr", "transcribe/1"), ship=True)
        self.assertIn("tried.toml", said)
        from kakapo.runtime.manifest import tomllib

        row = tomllib.loads((bundled / "kakapo.mlx-audio" / "tried.toml").read_text())["speak"]["kokoro"]
        self.assertEqual((row["repo"], row["verdict"], row["langs"], row["error_rate"]), ("mlx-community/Kokoro-82M-bf16", "passed", ["en"], 0.0))
        real = rg.load(installed=False).get("kakapo.mlx-audio")
        rt = hub.Runtime(dataclasses.replace(real, folder=str(bundled / "kakapo.mlx-audio")))
        self.assertTrue(rt.families("speak/1")["kokoro"].get("tried"))

    def test_ship_refuses_a_model_of_no_bundled_runtime(self):
        with self.assertRaises(verify.NotReady):
            self.run_verify(self.kokoro_like(), hears=None, ship=True)
