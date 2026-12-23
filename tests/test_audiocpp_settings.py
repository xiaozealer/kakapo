"""A runtime model's settings come from its runtime's own spec, read when asked: the two installed singing voice
conversion families (SoulX-Singer and Vevo2's svc route), Seed-VC, and a family no studio code has heard of. Only
safe tuning controls reach Model Defaults; the audio.cpp worker sends them under what the item owns. No program,
model or download here: the specs are cut-down copies of audio.cpp 0.9.8's."""
import importlib.util
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from kakapo.runtime import model_options, runtime_settings, setup
from kakapo.runtime import registry as rg

AC = rg.BUNDLED / "kakapo.audio-cpp"


def opt(name, kind, **kw):
    return {"name": name, "type": kind, "description": kw.pop("about", f"{name}."), "required": False, **kw}


SOULX = {"family": "soulx_singer", "options": {"request": [
    opt("num_steps", "int", default=32, min=1), opt("guidance_scale", "float", default=3, min=0),
    opt("seed", "int", default=2026, min=-1), opt("pitch_shift", "int", default=0, min=-24, max=24),
    opt("auto_pitch_shift", "bool", default=False), opt("reference_metadata_file", "path"),
    opt("target_metadata_file", "path"), opt("control", "enum", values=["score", "melody"], default="melody")],
    "session": [opt("weight_type", "enum", values=["native", "f16"])]}}
VEVO2 = {"family": "vevo2", "options": {"request": [
    opt("route", "enum", values=["zero_shot_tts", "style_preserved_svc"]), opt("source_audio", "audio_path"),
    opt("target_text", "string"), opt("use_prosody_code", "bool"), opt("use_pitch_shift", "bool"),
    opt("source_shift_steps", "int", default=0), opt("duration_sec", "float"), opt("reference_duration_sec", "float", min=0),
    opt("temperature", "float"), opt("top_k", "int"), opt("top_p", "float"), opt("repetition_penalty", "float"),
    opt("max_tokens", "int", min=1, default=500), opt("num_inference_steps", "int", min=1, default=32),
    opt("seed", "int", min=0, max=4294967295), opt("audio_chunk_mode", "enum", values=["auto", "none"], default="auto"),
    opt("cross_fade_duration_sec", "float", default=1)]}}
SEED_VC = {"family": "seed_vc", "options": {"request": [
    opt("route", "enum", values=["v2_vc", "v1_svc"]), opt("duration_scale", "float", min=0.0, default=1.0),
    opt("num_inference_steps", "int", min=1, default=30), opt("inference_guidance_scale", "float", default=0.7),
    opt("voice_anonymization", "bool", default=False), opt("seed", "int", min=0), opt("noise_file", "path"),
    opt("f0_condition", "bool"), opt("auto_f0_adjust", "bool", default=False), opt("semitone_shift", "int", default=0)]}}
# a family a later runtime brings: no code here knows it
FUTURE = {"family": "future_vc", "options": {"request": [
    opt("sampling_steps", "int", min=4, max=64, default=16), opt("cfg_strength", "float", min=0, max=10, default=2.5),
    opt("seed", "int"), opt("auto_f0_match", "bool", default=True), opt("prompt_audio_path", "path"),
    opt("style_text", "string"), opt("speaker_ids", "string_list"), opt("guidance_scale", "float", min=5, max=1),
    opt("decode_steps", "int", required=True), opt("pitch_semitone_shift", "int"), opt("mode", "enum", values=["a"]),
    opt("denoise", "bool", default=False), opt("upsample_steps", "float", min=0.5, default=1.5)]}}

ROWS = {"soulx_singer": {"task": "svc", "pitch_as": "pitch_shift", "options": ["seed", "auto_pitch_shift"]},
        "vevo2": {"task": "svc", "route": "style_preserved_svc", "options": ["duration_sec", "seed", "route", "use_pitch_shift"]},
        "seed_vc": {"task": "svc", "pitch_as": "semitone_shift", "options": ["seed", "route", "auto_f0_adjust"]},
        "future_vc": {"task": "svc", "options": ["seed"]}}


class Projection(unittest.TestCase):
    def names(self, spec, contract="convert_voice/1"):
        return runtime_settings.project(spec, contract, ROWS[spec["family"]])

    def test_soulx_singer_offers_steps_guidance_seed_and_leaves_pitch_to_the_operation(self):
        got = self.names(SOULX)
        self.assertEqual(sorted(got), ["guidance_scale", "num_steps", "seed"])
        self.assertEqual((got["num_steps"]["minimum"], got["num_steps"]["default"], got["num_steps"]["type"]), (1, 32, "integer"))
        self.assertEqual((got["guidance_scale"]["default"], got["guidance_scale"]["type"]), (3.0, "number"))
        self.assertEqual((got["seed"]["minimum"], got["seed"]["default"]), (-1, 2026))
        self.assertNotIn("auto_pitch_shift", got)

    def test_vevo2_svc_never_offers_routes_inputs_or_manual_shifts(self):
        got = self.names(VEVO2)
        self.assertEqual(sorted(got), ["num_inference_steps", "seed"])
        self.assertTrue(self.names(VEVO2, "speak/1")["temperature"]["advanced"])
        self.assertNotIn("use_pitch_shift", got)
        self.assertEqual(got["seed"]["maximum"], 4294967295)

    def test_seed_vc_and_a_future_family_by_the_same_rules(self):
        self.assertEqual(sorted(self.names(SEED_VC)), ["inference_guidance_scale", "num_inference_steps", "seed"])
        got = self.names(FUTURE)
        self.assertEqual(sorted(got), ["cfg_strength", "sampling_steps", "seed"])  # bad range, required, float steps: out
        self.assertEqual((got["sampling_steps"]["minimum"], got["sampling_steps"]["maximum"]), (4, 64))

    def test_what_the_item_owns_is_never_a_setting(self):
        self.assertNotIn("seed", runtime_settings.project(VEVO2, "speak/1", ROWS["vevo2"]))  # a speak item has its own seed
        self.assertNotIn("pitch_shift", self.names(SOULX))
        self.assertEqual(runtime_settings.project({"options": {"request": "x"}}, "convert_voice/1"), {})
        self.assertEqual(runtime_settings.project(None, "convert_voice/1"), {})


class Schema(unittest.TestCase):
    """model_options reads a runtime model's spec through its runtime's families file, with no manifest change."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.program = self.tmp / "program"
        specs = self.program / "audio.cpp" / "model_specs"
        specs.mkdir(parents=True)
        for spec in (SOULX, VEVO2, SEED_VC, FUTURE):
            (specs / f"{spec['family']}.json").write_text(json.dumps(spec))
        # the bundled runtime's own files, with a family added the way a newer families file would list it
        self.runtime = self.tmp / "kakapo.audio-cpp"
        self.runtime.mkdir()
        shutil.copy(AC / "plugin.toml", self.runtime / "plugin.toml")
        text = (AC / "families.toml").read_text(encoding="utf-8")
        (self.runtime / "families.toml").write_text(text + '\n[convert_voice.future_vc]\nname = "Future"\ntask = "svc"\nclone = true\n',
                                                    encoding="utf-8")
        patch = mock.patch.object(setup, "weights_paths", lambda plugin, workspace=None: {"program": str(self.program)})
        patch.start()
        self.addCleanup(patch.stop)

    def model(self, family, contract="convert_voice/1", folder=None):
        return SimpleNamespace(id=f"hf.{family}", variant=SimpleNamespace(name="metal"), remote=False, ops=[contract],
                               code_folder=str(folder or self.runtime),
                               manifest=SimpleNamespace(ops=[SimpleNamespace(contract=contract, options={})],
                                                        model=SimpleNamespace(runtime="kakapo.audio-cpp", family=family)))

    def test_both_installed_svc_models_and_a_future_family_get_settings(self):
        for family, expected in (("soulx_singer", {"num_steps", "guidance_scale", "seed"}),
                                 ("vevo2", {"num_inference_steps", "seed"}),
                                 ("future_vc", {"sampling_steps", "cfg_strength", "seed"})):
            props = model_options.schema(self.model(family), "convert_voice/1")["properties"]
            self.assertEqual(set(props), expected, family)
            self.assertTrue(all(p["source"] == "runtime" for p in props.values()))
        self.assertEqual(model_options.schema(self.model("soulx_singer"), "load/1")["properties"], {})

    def test_values_are_checked_against_the_spec(self):
        p = self.model("soulx_singer")
        self.assertEqual(model_options.validate(p, "convert_voice/1", {"num_steps": 12}), {"num_steps": 12})
        for bad in ({"auto_pitch_shift": True}, {"num_steps": 0}, {"num_steps": 1.5}, {"pitch_shift": 2}, {"route": "x"}, {"reference_metadata_file": "/x"},
                    {"guidance_scale": -1}):
            with self.assertRaises(ValueError):
                model_options.validate(p, "convert_voice/1", bad)

    def test_a_model_whose_runtime_has_no_specs_offers_nothing(self):
        bare = self.tmp / "bare"
        bare.mkdir()
        shutil.copy(AC / "plugin.toml", bare / "plugin.toml")
        (bare / "families.toml").write_text('runtime = "x"\n[convert_voice.soulx_singer]\ntask = "svc"\n')
        self.assertEqual(model_options.schema(self.model("soulx_singer", folder=bare), "convert_voice/1")["properties"], {})
        shutil.rmtree(self.program / "audio.cpp" / "model_specs")
        self.assertEqual(model_options.schema(self.model("vevo2"), "convert_voice/1")["properties"], {})

    def test_saved_auto_alignment_cannot_override_preserve_key(self):
        plugin, ws = self.model("soulx_singer"), self.tmp / "workspace"
        settings = ws / "studio/custom/model-options.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({plugin.id: {"convert_voice/1": {
            "defaults": {"auto_pitch_shift": True, "num_steps": 16},
            "projects": {"song": {"auto_pitch_shift": True, "seed": 8}}}}}))
        self.assertEqual(model_options.resolve(ws, plugin, "convert_voice/1", project="song"), {"num_steps": 16, "seed": 8})
        self.assertTrue(json.loads(settings.read_text())[plugin.id]["convert_voice/1"]["defaults"]["auto_pitch_shift"])

    def test_a_saved_default_resolves_only_when_chosen(self):
        p, ws = self.model("soulx_singer"), self.tmp / "ws"
        self.assertEqual(model_options.resolve(ws, p, "convert_voice/1"), {})  # nothing saved: nothing sent
        entry = {"model": p.id, "op": "convert_voice/1", "schema": model_options.schema(p, "convert_voice/1")}
        model_options.save(ws, entry, values={"num_steps": 20}, scope="defaults")
        self.assertEqual(model_options.resolve(ws, p, "convert_voice/1"), {"num_steps": 20})


class Worker(unittest.TestCase):
    """The worker sends a run's settings under its own defaults' place and under what the item owns."""

    def load(self, family, contract="convert_voice/1"):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        (folder / "model.json").write_text(json.dumps({"family": family, "contract": contract, "sample_rate": 16000}))
        sys.path.insert(0, str(AC))
        self.addCleanup(sys.path.remove, str(AC))
        argv = mock.patch.object(sys, "argv", ["worker.py", "--model", str(folder)])
        argv.start()
        self.addCleanup(argv.stop)
        spec = importlib.util.spec_from_file_location(f"acpp_worker_{family}", AC / "worker.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module, folder

    def test_long_conversion_keeps_time_and_silence_and_reports_each_chunk(self):
        import base64

        import numpy as np
        import soundfile as sf

        module, folder = self.load("soulx_singer")
        worker = module.AudioCpp()
        worker.tmp = folder
        src, out = folder / "src.wav", folder / "out.wav"
        x = np.full(16000 * 66 + 13, .25, dtype="float32")
        x[:16000 * 23] = 0
        sf.write(src, x, 16000, subtype="FLOAT")
        calls, events = [], []

        def echo(req, progress):
            calls.append(sf.info(req["audio"]).duration)
            return {"audio": base64.b64encode(Path(req["audio"]).read_bytes()).decode()}

        def progress(*args):
            pass

        progress.units = lambda frac, stage, done, total, unit: events.append((done, total, unit))
        worker.run = echo
        worker.convert({"audio": str(src), "out": str(out), "voice": {"refs": [{"audio": str(src)}]}}, progress)
        y, sr = sf.read(out)
        self.assertEqual(sr, 16000)
        np.testing.assert_allclose(x, y, atol=1e-4)
        self.assertTrue(1 < len(calls) < events[-1][1])  # a silent opening was skipped
        self.assertLess(max(calls), 22.2)
        self.assertEqual(events, [(i, len(events) - 1, "chunks") for i in range(len(events))])
        self.assertFalse(list(folder.glob("*/vocal.wav")))
        with self.assertRaisesRegex(module.WorkerError, "nearly silent"):
            worker.check_level(x, x / 100)

    def test_separated_intro_spikes_are_skipped_but_quiet_singing_keeps_its_position(self):
        import base64

        import numpy as np
        import soundfile as sf

        module, folder = self.load("seed_vc")
        worker = module.AudioCpp()
        worker.tmp = folder
        src, out = folder / "src.wav", folder / "out.wav"
        sr = 16000
        x = np.zeros((sr * 32, 2), dtype="float32")
        # Separation residue with a peak above the old sample gate. No pitch to extract.
        x[11 * sr:11 * sr + 6] = .0009
        x[16 * sr:16 * sr + 30] = -.0009
        # A quiet phrase below -60 dBFS, separated from the intro by a rest.
        x[23 * sr:24 * sr] = .0005 * np.sin(2 * np.pi * 220 * np.arange(sr) / sr)[:, None]
        sf.write(src, x, sr, subtype="FLOAT")
        calls = []

        def echo(req, progress):
            calls.append(sf.info(req["audio"]).duration)
            return {"audio": base64.b64encode(Path(req["audio"]).read_bytes()).decode()}

        worker.run = echo
        worker.convert({"audio": str(src), "out": str(out), "voice": {"refs": [{"audio": str(src)}]}}, lambda *a: None)
        self.assertEqual(len(calls), 1)
        y, rate = sf.read(out)
        self.assertEqual(rate, sr)
        x[:23 * sr] = 0
        np.testing.assert_allclose(y, x[:, 0], atol=1e-7)

    def convert(self, family, spec, options, shift=0):
        import numpy as np
        import soundfile as sf

        module, folder = self.load(family)
        w = module.AudioCpp()
        w.spec, sent = spec, {}
        src = folder / "src.wav"
        sf.write(src, np.full(1600, .1, dtype="float32"), 16000)
        w.input_path = lambda item, kind="audio": str(src)
        w.run = lambda req, progress: sent.update(req) or {}
        w.write = mock.Mock(return_value="audio")
        out = w.run_item("convert_voice/1", {"pitch_shift": shift, "voice": {"refs": [{"path": "r.wav"}]}}, options,
                         lambda *a: None)
        return sent.get("options", {}), out

    def test_soulx_settings_override_the_workers_defaults_and_the_pitch_stays_the_items(self):
        opts, out = self.convert("soulx_singer", SOULX, {"num_steps": 12, "auto_pitch_shift": True, "guidance_scale": 2}, shift=3)
        self.assertEqual(opts, {"auto_pitch_shift": False, "num_steps": 12, "guidance_scale": 2.0, "pitch_shift": 3})
        self.assertEqual(out["lowering"]["native"], opts)

    def test_no_settings_change_nothing(self):
        self.assertEqual(self.convert("soulx_singer", SOULX, {})[0], {"auto_pitch_shift": False})
        self.assertEqual(self.convert("vevo2", VEVO2, {})[0], {"use_pitch_shift": False, "route": "style_preserved_svc"})

    def test_vevo2_keeps_its_route_and_refuses_what_its_spec_does_not_allow(self):
        opts, _ = self.convert("vevo2", VEVO2, {"use_pitch_shift": True, "num_inference_steps": 8, "route": "zero_shot_tts"})
        self.assertEqual(opts, {"use_pitch_shift": False, "num_inference_steps": 8, "route": "style_preserved_svc"})
        from _vs_worker import WorkerError

        with self.assertRaises(WorkerError):
            self.convert("vevo2", VEVO2, {"num_inference_steps": 0})
        with self.assertRaises(WorkerError):
            self.convert("vevo2", VEVO2, {"use_pitch_shift": "yes"})
        self.assertEqual(self.convert("vevo2", VEVO2, {"target_text": "words"})[0]["route"], "style_preserved_svc")  # text: never sent
