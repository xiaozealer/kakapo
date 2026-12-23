"""IndexTTS 2.0 as a protocol-1 speak/1 plugin (src/kakapo/plugins/indexteam.indextts2): its worker and its lowering
live in the separately licensed package (kakapo-indextts: vs_indextts.speak_worker, speak_lowering,
steering, measure). It is the only maker of IndexTTS's lines. No model is loaded or run: the plugin's worker has its
model calls replaced (tests/plugins_speech/indextts2_entry.py, or a subclass here); its CUDA child is
tests/fake_worker.py.

- the copies: the constants the host keeps too are the host's;
- the steering loop against a fake model: line after line, the tries it makes and what it reaches;
- the measure: the plugin's numpy pYIN gives the studio's loudness.measure numbers (librosa);
- table tests of every control, and the manifest agreeing with them;
- the worker: batching, a failed batch, a target, the CUDA child; the conformance kit.
"""
import glob
import json
import math
import os
import re
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg
from kakapo.runtime.worker import WorkerClient
from kakapo.tts import engine as te
from kakapo.tts.engine import SpeechEngine
from tests.helpers import WorkspaceCase, clip

ROOT = Path(__file__).resolve().parent.parent
PACKAGE_SRC = Path(os.environ.get("KAKAPO_PACKAGES", "")) / "kakapo-indextts" / "src"
if not PACKAGE_SRC.is_absolute() or not (PACKAGE_SRC / "vs_indextts/speak_lowering.py").is_file():
    raise unittest.SkipTest("requires the optional IndexTTS integration package")
sys.path.insert(0, str(PACKAGE_SRC))

from vs_indextts import speak_lowering as L  # noqa: E402
from vs_indextts import speak_worker as W  # noqa: E402
from vs_indextts import steering as S  # noqa: E402

PLUGIN = "indexteam.indextts2"
FOLDER = ROOT / "src" / "kakapo" / "plugins" / PLUGIN
ENTRY = ROOT / "tests" / "plugins_speech" / "indextts2_entry.py"
FAKE = [sys.executable, str(ROOT / "tests" / "fake_worker.py")]
SPEAK_NAMES = {"fearful": "fear", "surprised": "surprise", "disgusted": "disgust"}  # the host's names -> speak/1's


def outcome(report, control):
    for kind in ("applied", "approximated", "dropped"):
        if control in report[kind]:
            return kind
    return "absent"


def gained(path):
    m = re.search(r"_g([+-]\d+\.\d)L\.wav$", path)
    return float(m[1]) if m else 0.0


def write_wav(path, seconds=0.1, sr=22050):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"\0\0" * int(seconds * sr))


def bank_clips(eng, voice):
    return [dict(c, audio=os.path.abspath(os.path.join(eng.root, c["audio"]))) for c in eng.bank.get(voice, [])]


def x_bank(eng, voice):
    """What the host sends as x.bank: the voice's clips and the bank's largest voices', as energy_axis ranks them."""
    ranked = sorted(eng.bank, key=lambda v: -len(eng.bank[v]))[:6]
    return {"own": bank_clips(eng, voice), "voices": [bank_clips(eng, v) for v in ranked]}


def neutral(eng, voice, text, ref, kw, speak_names=True):
    """The speak/1 item for a line of `voice` with synth()'s arguments kw, with the host's strength."""
    d = {"strength": eng.direction}
    name = (lambda m: SPEAK_NAMES.get(m, m)) if speak_names else (lambda m: m)
    if "emotion" in kw or "emotion2" in kw:
        d["mood"] = {"primary": name(kw.get("emotion")), "intensity": kw.get("mood_strength"), "secondary": name(kw.get("emotion2")),
                     "mix": kw.get("mood_mix", 0.0)}
    if kw.get("delivery_id"):
        emo = eng.find_ref(kw["delivery_id"])
        d["exemplar"] = {"audio": os.path.abspath(os.path.join(eng.root, emo["audio"])), "text": emo.get("text")}
    x = {}
    for k in ("speed", "delivery_alpha", "features", "hold", "offset", "offset_relative"):
        if k in kw:
            x[k] = kw[k]
    if "energy" in kw:
        x.update(energy=kw["energy"], bank=x_bank(eng, voice))
    if "take" in kw:
        d["takes"] = kw["take"] + 1
    if x:
        d["x"] = {PLUGIN: x}
    return {"key": "k", "text": text, "lang": "en" if L.language(text) == "EN" else "zh", "seed": 0,
            "voice": {"refs": [{"audio": os.path.abspath(os.path.join(eng.root, ref["audio"])), "text": ref.get("text")}]}, "direction": d, "out": "/tmp/x.wav"}


# ---------------------------------------------------------------- the folders
class FolderTest(unittest.TestCase):
    def test_the_manifest_is_protocol_1_with_its_worker_in_the_package(self):
        for backend in ("mlx", "cuda"):
            reg = rg.load(backend=backend, installed=False)
            self.assertEqual([x for x in reg.problems if PLUGIN in x.folder], [])
            p = reg.get(PLUGIN)
            self.assertEqual(p.manifest.protocol, 1)
            for v in p.manifest.variants:
                self.assertEqual((v.env, v.entry, v.module), ("speech", ("-m", "vs_indextts.speak_worker"), ""))
                self.assertTrue((PACKAGE_SRC / "vs_indextts" / "speak_worker.py").is_file())
            self.assertEqual(p.command("/env/python"), ["/env/python", "-m", "vs_indextts.speak_worker"])
        # what the Models sheet and the old path read from it is all still there
        m = mf.load(FOLDER)
        self.assertEqual((m.catalogue["id"], m.catalogue["speech"]), ("indextts-2.0", "2.0"))
        self.assertEqual([(v.name, v.env, v.memory_gb, [w.name for w in v.weights]) for v in m.variants],
                         [("mlx", "speech", 8, ["main"]), ("cuda", "speech", 8, ["main", "helpers"])])

    def test_the_plugin_is_the_only_maker_of_its_lines(self):
        self.assertFalse((PACKAGE_SRC / "vs_indextts" / "worker.py").exists())  # the old protocol-0 worker is gone
        self.assertTrue((PACKAGE_SRC / "vs_indextts" / "cuda_worker.py").is_file())  # the plugin's CUDA child
        host = [f for f in (ROOT / "src" / "kakapo").rglob("*.py")]  # the host starts none of the package's workers
        starts = lambda f: re.search(r"vs_indextts\.(worker|cuda_worker|speak_worker)\b", f.read_text(encoding="utf-8"))
        self.assertEqual([str(f) for f in host if starts(f)], [])

    def test_the_manifest_check_accepts_it(self):
        import io
        from contextlib import redirect_stdout

        from kakapo.runtime import plugins_cli

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = plugins_cli.main(["check", str(FOLDER)])  # the manifest only: nothing is run
        self.assertEqual(code, 0, buf.getvalue())
        self.assertIn("The manifest is valid.", buf.getvalue())


# ---------------------------------------------------------------- the copies the host keeps too
class CopiesTest(unittest.TestCase):
    def test_the_copied_constants_and_functions_are_the_hosts(self):
        self.assertEqual((L.MOOD_STRENGTH, L.DELIVERY_ALPHA, L.ENERGY_CLIPS, L.ENERGY_MIN_CLIPS, S.GAIN_RANGE, S.USUAL_TEXTS),
                         (te.MOOD_STRENGTH, te.DELIVERY_ALPHA, te.ENERGY_CLIPS, te.ENERGY_MIN_CLIPS, te.GAIN_RANGE, te.USUAL_TEXTS))
        for t in ("Hello there, Dora.", "你好。", "Alice 王来了。", "12345", ""):
            self.assertEqual(L.language(t), te.language(t))

    def test_two_moods_are_mixed_by_weight(self):
        v = L.mood_vector("sad", 0.6, "fearful", 0.5)  # half each: sad is index 2, fearful (the model's "afraid") 3
        self.assertEqual((v[2], v[3], sum(1 for x in v if x)), (0.3, 0.3, 2))
        v = L.mood_vector("happy", 0.5, "surprised", 0.3)
        self.assertEqual((v[0], v[6]), (round(0.5 * 0.7 * 0.9375, 4), round(0.5 * 0.3 * 0.6875, 4)))  # each damped by the model's bias
        self.assertAlmostEqual(sum(L.mood_vector("sad", 1.0, "fearful", 0.5)), L.MOOD_CAP, places=3)  # the sum is capped
        self.assertEqual(L.mood_vector("sad", 0.6, "sad", 0.5), L.mood_vector("sad", 0.6))  # the same mood twice is one
        self.assertEqual(L.mood_vector("sad", 0.6, "fearful", 0.0), L.mood_vector("sad", 0.6))
        self.assertEqual(L.mood_vector("neutral", 0.6, "fearful", 0.3), L.mood_vector("fearful", 0.6))
        self.assertEqual(L.mood_vector("melancholic", 0.5)[5], round(0.5 * 0.9375, 4))  # the model's "low" emotion


# ---------------------------------------------------------------- every control, every outcome
REF = {"audio": "/clips/voice.wav", "text": "words"}
EX = {"audio": "/clips/manner.wav", "text": "the manner's words"}


def item(direction=None, text="Go away.", seed=0):
    return {"key": "k", "text": text, "lang": "en", "seed": seed, "voice": {"refs": [REF]}, "direction": direction or {}, "out": "/o.wav"}


def low(direction=None, adapter=None, **kw):
    return L.lower(item(direction, **kw), adapter=adapter, cache_dir="/cache")


class LoweringTest(unittest.TestCase):
    def test_an_ordinary_line(self):
        req, r = low()
        self.assertEqual(req, {"text": "Go away.", "ref": "/clips/voice.wav", "duration_factor": 1.0, "seed": 0, "lang": "EN"})
        self.assertEqual((r["applied"], r["dropped"], r["approximated"]), ([], [], {}))
        self.assertEqual(low(seed=7)[0]["seed"], 7)

    def test_mood(self):
        req, r = low({"mood": {"primary": "fear", "intensity": 0.5}})
        self.assertEqual((outcome(r, "mood"), req["emo_vector"], r["native"]["emotion"]), ("applied", L.mood_vector("fearful", 0.5), "fearful"))
        req, r = low({"mood": {"primary": "sad", "secondary": "fear", "mix": 0.3}})
        self.assertEqual(r["native"]["emotion"], "sad + fearful")
        req, r = low({"mood": {"primary": "sad", "secondary": "fear", "mix": 0.0}})
        self.assertEqual((r["dropped"], r["native"]["emotion"]), (["mood.secondary"], "sad"))
        _, r = low({"mood": {"primary": "sad", "secondary": "fear", "mix": 0.8}})
        self.assertIn("mood.mix", r["approximated"])
        req, r = low({"mood": {"primary": "neutral"}})
        self.assertEqual((outcome(r, "mood"), "emo_vector" in req), ("applied", False))
        self.assertEqual(outcome(low({"mood": {"primary": "calm"}})[1], "mood"), "approximated")
        self.assertEqual(outcome(low({"mood": "angry"})[1], "mood"), "applied")
        for d in ({"mood": {"primary": "excited"}}, {"mood": {"primary": "sad", "intensity": 0}}, {"mood": {"primary": "sad"}, "exemplar": EX}):
            req, r = low(d)
            self.assertEqual((outcome(r, "mood"), "emo_vector" in req), ("dropped", False), d)
            self.assertIn("mood", r["why"])

    def test_exemplar(self):
        req, r = low({"exemplar": EX})
        self.assertEqual((outcome(r, "exemplar"), req["emo"], req["emo_alpha"]), ("applied", EX["audio"], 0.5))
        req, _ = low({"exemplar": EX, "strength": 0.8, "x": {PLUGIN: {"delivery_alpha": 0.9}}})
        self.assertEqual(req["emo_alpha"], 0.72)
        for d in ({"exemplar": dict(REF)}, {"exemplar": EX, "strength": 0}, {"exemplar": EX, "x": {PLUGIN: {"delivery_alpha": 0}}}, {"exemplar": {"text": "x"}}):
            req, r = low(d)
            self.assertEqual((outcome(r, "exemplar"), "emo" in req), ("dropped", False), d)
        req, r = low({"exemplar": dict(REF), "mood": {"primary": "sad"}})  # the voice's own clip: the mood is used after all
        self.assertEqual((outcome(r, "mood"), "emo_vector" in req), ("applied", True))

    def test_strength(self):
        req, r = low({"mood": {"primary": "sad", "intensity": 1.0}, "strength": 0.5})
        self.assertEqual((outcome(r, "strength"), req["emo_vector"]), ("applied", L.mood_vector("sad", 0.5)))
        self.assertEqual(outcome(low({"strength": 0.5})[1], "strength"), "dropped")
        self.assertNotIn("emo_vector", low({"mood": {"primary": "sad"}, "strength": 0})[0])

    def test_what_indextts_does_not_have_is_dropped_never_an_error(self):
        _, r = low({"style_text": "tired", "events": [{"kind": "sigh"}], "takes": 3, "pitch": 0.1, "spans": [], "x": {"someone.else": {"a": 1}}})
        self.assertEqual(sorted(r["dropped"]), ["events", "pitch", "spans", "style_text", "takes", "x.someone.else"])
        self.assertIn("target", r["why"]["pitch"])
        for k in ("style_text", "events", "takes"):
            self.assertTrue(r["why"][k])

    def test_indextts_own_controls(self):
        req, r = low({"x": {PLUGIN: {"speed": 1.25, "hold": 2.5, "offset": [0.1, 0.0], "offset_relative": True, "nonsense": 1}}})
        self.assertEqual((req["duration_factor"], req["hold"], req["offset"], req["offset_relative"]), (0.8, 2.5, [0.1, 0.0], True))
        self.assertEqual((r["applied"], r["dropped"]), ([f"x.{PLUGIN}"], [f"x.{PLUGIN}.nonsense"]))
        req, r = low({"x": {PLUGIN: {"features": [0.3, 0.5]}}})
        self.assertEqual(("features" in req, r["dropped"]), (False, [f"x.{PLUGIN}.features"]))
        req, _ = low({"x": {PLUGIN: {"features": [0.3, 0.5]}}}, adapter="/w/adapter_pitch.safetensors")
        self.assertEqual((req["features"], req["adapter"]), ([0.3, 0.5], "/w/adapter_pitch.safetensors"))
        req, r = low({"x": {PLUGIN: {"energy": 1.0}}})
        self.assertEqual(("energy" in req, r["dropped"]), (False, [f"x.{PLUGIN}.energy"]))
        clips = [{"audio": f"/c/{k}.wav", "f0": 100 + k, "loud": -30 + k, "dur": 4.0} for k in range(16)]
        req, r = low({"x": {PLUGIN: {"energy": 1.0, "bank": {"own": clips}}}})
        self.assertEqual((req["energy"], req["energy_axis"]["pairs"][0]["hi"][-1], r["native"]["axis_own"]), (1.0, "/c/15.wav", True))
        self.assertTrue(req["energy_axis"]["cache"].startswith("/cache/axis_"))
        req, r = low({"x": {PLUGIN: {"energy": 1.0, "bank": {"own": clips[:3], "voices": [clips[:3], clips]}}}})
        self.assertEqual(r["native"]["axis_own"], False)

    def test_a_target_and_a_plan_for_the_steering_loop(self):
        _, r = low({"mood": {"primary": "fear", "intensity": 0.9}, "x": {PLUGIN: {"target": {"pitch": -15}, "voice": "Ann"}}})
        self.assertEqual({k: r["plan"][k] for k in ("mood", "mood_strength", "target", "voice")},
                         {"mood": "fearful", "mood_strength": 0.9, "target": {"pitch": -15}, "voice": "Ann"})
        _, r = low({"mood": {"primary": "sad"}, "exemplar": dict(REF)})  # beside an exemplar the mood never gives way (the host's rule)
        self.assertIsNone(r["plan"]["mood"])
        with self.assertRaises(ValueError):
            L.lower({"key": "k", "text": "x", "lang": "en", "out": "/o.wav"})


ALL = {"style_text": "tired, almost a whisper", "mood": {"primary": "sad", "intensity": 0.6, "secondary": None, "mix": 0.0}, "exemplar": EX,
       "events": [{"kind": "sigh", "at": "start"}], "strength": 0.8, "takes": 2}
NEEDS = {"strength": {"mood": {"primary": "sad"}}}
SUPPORT_OF = {"applied": "native", "approximated": "emulated", "dropped": "none"}


class ManifestAgreementTest(unittest.TestCase):
    def test_the_manifest_says_what_the_lowering_does(self):
        op = mf.load(FOLDER).op("speak/1")
        conflicts = [set(c) for c in op.conflicts]
        for c, v in ALL.items():
            _, r = low({**NEEDS.get(c, {}), c: v})
            self.assertEqual(SUPPORT_OF[outcome(r, c)], op.direction[c], c)
        _, r = low(dict(ALL))
        used = {c for c in ALL if outcome(r, c) in ("applied", "approximated")}
        for c in ALL:
            got = SUPPORT_OF[outcome(r, c)]
            if got != op.direction[c]:
                self.assertEqual(got, "none", c)
                self.assertTrue(any(c in pair and (pair - {c}) & used for pair in conflicts), (c, op.conflicts))
        self.assertEqual(sorted(r["dropped"] + r["applied"] + list(r["approximated"])), sorted(ALL))
        self.assertEqual((op.direction["pace"], op.direction["pitch"], op.batch, op.batch_coupled, op.sample_rate), ("none", "none", 8, False, 22050))
        self.assertEqual(op.voice.bank, "measured")

    def test_every_x_control_is_documented(self):
        from kakapo.runtime.manifest import tomllib

        doc = tomllib.loads((FOLDER / "plugin.toml").read_text())["op"][0]["x"]
        self.assertEqual(sorted(doc), sorted(L.X_KEYS))


# ---------------------------------------------------------------- the measure
class MeasureTest(unittest.TestCase):
    """measure.py (numpy only, for the speech environment) against the studio's loudness.measure (librosa's pYIN)."""

    def test_the_same_numbers_as_the_studios_measure(self):
        try:
            import librosa  # noqa: F401
            import numpy as np
            import soundfile as sf
            import soxr  # noqa: F401
        except ImportError:
            self.skipTest("needs librosa, soundfile and soxr")
        from kakapo import loudness
        from vs_indextts import measure as M

        rng = np.random.default_rng(1)

        def voice(f0s, sr, dur, noise=0.02, on=None):
            t = np.arange(int(sr * dur)) / sr
            f = np.interp(t, np.linspace(0, dur, len(f0s)), f0s)
            ph = 2 * np.pi * np.cumsum(f) / sr
            y = sum(np.sin(k * ph) / k for k in range(1, 8)) * 0.2
            env = (np.sin(2 * np.pi * 1.5 * t) > -0.3).astype(float) if on is None else ((t > on[0]) & (t < on[1])).astype(float)
            return (y * env + noise * rng.standard_normal(len(t))).astype(np.float32)

        with tempfile.TemporaryDirectory() as tmp:
            cases = [([120, 140, 110], 22050, 2.0, {}), ([220, 260, 200], 24000, 1.5, {}), ([90, 95], 22050, 1.2, {}),
                     ([300, 350, 280, 320], 44100, 1.0, {}), ([150], 16000, 0.4, {}), ([400, 420], 22050, 0.6, {"on": (0.2, 0.27)}),
                     ([180], 22050, 0.5, {"noise": 0.3}), ([100], 22050, 0.3, {"noise": 0.0, "on": (1, 2)})]
            for i, (f0s, sr, dur, kw) in enumerate(cases):
                p = os.path.join(tmp, f"t{i}.wav")
                y = voice(f0s, sr, dur, **kw)
                sf.write(p, np.stack([y, y], axis=1) if i == 2 else y, sr)
                self.assertEqual(M.measure(p), loudness.measure(p), (i, f0s, sr))


# ---------------------------------------------------------------- the steering loop
def fake_model(req, gain=0.0):
    """A fake model: pitch and level as known functions of the native request (the speak stand-in has the same)."""
    e = req.get("energy", 0.0)
    f = (req.get("features") or [0.0, 0.0])[0]
    v = sum(req.get("emo_vector") or [])
    return {"f0": 100 * math.exp(0.3 * e + 0.8 * f + 0.9 * v), "level": -20 + 2 * e + 10 * v + gain}


class PluginRig(W.IndexTTS2):
    """The plugin's worker in this process with the fake model."""

    def __init__(self, adapter=None):
        super().__init__()
        self.asked, self._adapter = {}, adapter

    def load_model(self, weights, progress):
        return {"version": "2.0", "decoder_steps": 16, "pad_frames": 128, "gpt_batch": 8, "backend": "test"}

    def speak(self, req, out, progress):
        self.asked[out] = req
        write_wav(out)
        return 0.1

    def release(self):
        pass

    def measure(self, path):
        return fake_model(self.asked[path + ".part.wav"])

    def adapter_file(self):
        return self._adapter


class SteeringTest(WorkspaceCase):
    """The plugin's steering, line after line on the same voice, against fake_model: the tries it makes (knob, mood
    strength, pitch, level), what it reaches and the slope it remembers."""

    def setUp(self):
        super().setUp()
        refs = [clip(f"c{k}", f0=90 + 10 * k, loud=-30 + k) for k in range(20)]
        for r in refs:
            r["dur"] = 5.0
        self.write_json("clone/bank/bank.json", {"V": refs})

    def rigs(self, adapter=False):
        eng = SpeechEngine(idle_unload_s=0, version="2.0")  # the bank, as the host reads it
        self.addCleanup(eng.close)
        eng.direction = 0.8
        ad = None
        if adapter:
            ad = os.path.join(self.ws, "adapter_pitch.safetensors")
            open(ad, "wb").close()
        w = PluginRig(adapter=ad)
        tmp = tempfile.mkdtemp(dir=self.ws)
        w.load({}, os.path.join(tmp, "cache"), os.path.join(tmp, "tmp"), {}, lambda *a, **k: None)
        return eng, w

    def item(self, eng, text, pitch, volume, kw):
        it = neutral(eng, "V", text, eng.bank["V"][0], kw)
        it["direction"].setdefault("x", {}).setdefault(PLUGIN, {}).update(target={"pitch": pitch, "volume": volume}, voice="V", bank=x_bank(eng, "V"))
        it["out"] = os.path.join(self.ws, f"plugin_{len(os.listdir(self.ws))}.wav")
        return it

    def both(self, eng, w, text, pitch=None, volume=None, **kw):
        it = self.item(eng, text, pitch, volume, kw)
        before = set(glob.glob(os.path.join(w.cache, "target_*.json")))
        res = w.run_item("speak/1", it, {}, lambda *a, **k: None)
        memo = (set(glob.glob(os.path.join(w.cache, "target_*.json"))) - before).pop()
        with open(memo) as f:
            plugin_memo = json.load(f)
        pr = res["reached"]
        self.assertEqual((pr["tries"], plugin_memo["reached"]), (len(plugin_memo["tries"]), {k: v for k, v in pr.items() if k not in ("cached", "secs")}))
        self.assertEqual((pr["pitch_target"], pr["volume_target"]), (pitch, volume))
        if volume is not None:
            self.assertAlmostEqual(pr["volume_before_gain"] + pr["gain_db"], volume, delta=0.11)
        self.assertTrue(os.path.exists(it["out"]))
        self.assertEqual(res["lowering"]["native"]["reached"], pr)
        return None, pr

    def test_along_the_energy_axis_line_after_line(self):
        eng, w = self.rigs()
        _, hr = self.both(eng, w, "快跑！", pitch=60, volume=8)
        self.assertGreaterEqual(hr["tries"], 2)
        self.assertLessEqual(abs(hr["pitch"] - 60), 8)
        self.both(eng, w, "快走吧！", pitch=30, volume=2)  # starts from the slope the first line taught
        self.assertGreater(w.steering.slopes[("V", "axis")], S.SLOPE0)
        _, pr = self.both(eng, w, "嘘。", volume=-6)  # volume only: one take and a gain
        self.assertEqual((pr["tries"], pr["energy"]), (1, 0.0))
        self.both(eng, w, "Run, now!", pitch=-20)  # English: its own usual pitch
        _, pr = self.both(eng, w, "太高了。", pitch=200)  # far: within its tries, never past the energy's range
        self.assertTrue(pr["tries"] <= S.TARGET_TRIES and S.ENERGY_RANGE[0] <= pr["energy"] <= S.ENERGY_RANGE[1], pr)

    def test_with_the_trained_adapter(self):
        eng, w = self.rigs(adapter=True)
        _, pr = self.both(eng, w, "快跑！", pitch=60, volume=8)
        self.assertEqual(pr["via"], "adapter")
        self.assertLessEqual(abs(pr["pitch"] - 60), 8)
        self.assertLessEqual(pr["tries"], 2)  # one correction is enough
        self.both(eng, w, "慢点。", pitch=-25)

    def test_a_strong_mood_gives_way(self):
        eng, w = self.rigs()
        _, pr = self.both(eng, w, "别出声。", pitch=-15, volume=-8, emotion="fearful", mood_strength=0.9)
        self.assertIsNotNone(pr["mood_strength"])
        self.assertLess(pr["mood_strength"], 0.9)
        self.assertEqual(pr["energy"], S.ENERGY_RANGE[0])

    def test_asking_again_costs_nothing(self):
        eng, w = self.rigs()
        self.both(eng, w, "快跑！", pitch=60, volume=8)
        n = len(w.asked)
        res = w.run_item("speak/1", self.item(eng, "快跑！", 60, 8, {}), {}, lambda *a, **k: None)
        self.assertEqual((res["reached"]["cached"], len(w.asked)), (True, n))


# ---------------------------------------------------------------- the worker: batching, a target, the CUDA child
class WorkerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.ref = self.dir / "ref.wav"
        write_wav(self.ref, 3.0)
        self.log = self.dir / "asked.jsonl"

    def tearDown(self):
        self._tmp.cleanup()

    def client(self, **env):
        e = dict(os.environ, VS_STANDIN_LOG=str(self.log), **env)
        c = WorkerClient([sys.executable, str(ENTRY)], protocol=1, name=PLUGIN, log_path=str(self.dir / "worker.log"), env=e, watch_idle=False,
                         load_params={"weights": {}, "cache": str(self.dir / "cache"), "tmp": str(self.dir / "tmp"), "options": {}})
        self.addCleanup(c.close)
        return c

    def items(self, *directions, text="今天天气很好，我们一起去公园散步吧。"):
        return [{"key": f"k{i}", "text": text, "lang": "zh", "seed": 0, "voice": {"refs": [{"audio": "file://" + str(self.ref)}]},
                 "direction": d, "out": "file://" + str(self.dir / f"out{i}.wav")} for i, d in enumerate(directions)]

    def asked(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()]

    def test_the_lines_of_a_run_share_the_token_loop_and_a_target_is_made_alone(self):
        c = self.client()
        d = c.describe()
        self.assertEqual((d["plugin"], d["ops"], d["loaded"]), (f"{PLUGIN}@1.0.0", ["speak/1"], False))
        self.assertEqual(c.load()["settings"]["sample_rate"], 22050)
        items = self.items({}, {"mood": {"primary": "sad", "intensity": 0.4}}, {"x": {PLUGIN: {"target": {"volume": 3}}}},
                           {"exemplar": {"audio": str(self.ref)}, "style_text": "tired"})
        res = c.run("speak/1", items)["items"]
        self.assertTrue(all(x["ok"] for x in res), res)
        self.assertEqual([x["key"] for x in res], ["k0", "k1", "k2", "k3"])
        for i in range(4):
            self.assertTrue((self.dir / f"out{i}.wav").is_file())
        self.assertEqual(list(self.dir.glob("*.part.wav")), [])
        asked = self.asked()
        many = [a for a in asked if "many" in a]
        self.assertEqual(len(many), 1)  # the three plain lines in one go
        plain = [dict(it, voice={"refs": [{"audio": str(self.ref)}]}) for it in items]
        self.assertEqual(many[0]["many"], [L.lower(plain[i], cache_dir=str(self.dir / "cache"))[0] for i in (0, 1, 3)])
        singles = [a["req"] for a in asked if "req" in a]
        self.assertEqual(len(singles), 4)  # the target: the three usual sentences and its one take (volume only)
        self.assertEqual(res[2]["reached"]["gain_db"], 3.0)  # the stand-in measures every take at the usual level
        self.assertEqual(res[3]["lowering"]["dropped"], ["exemplar", "style_text"])  # the voice's own clip is no delivery clip
        self.assertIn("sad", res[1]["lowering"]["native"]["emotion"])

    def test_a_failed_shared_loop_makes_each_line_alone(self):
        c = self.client(VS_STANDIN_FAIL_MANY="1")
        res = c.run("speak/1", self.items({}, {}, {}))["items"]
        self.assertTrue(all(x["ok"] for x in res), res)
        asked = self.asked()
        self.assertEqual((len([a for a in asked if "many" in a]), len([a for a in asked if "req" in a])), (1, 3))
        self.assertEqual(list(self.dir.glob("*.part.wav")), [])

    def test_the_cuda_child_serves_lines_and_stops(self):
        seen = []
        child = W._CudaChild(FAKE, lambda frac, stage: seen.append(stage), env=dict(os.environ, KAKAPO_INDEXTTS_VERSION="2.0"))
        self.addCleanup(child.close)
        self.assertIn("loading the model", seen)
        out = str(self.dir / "one.wav")
        self.assertEqual(child.request({"text": "你好。", "ref": str(self.ref), "out": out}, lambda *a: None)["dur"], 0.1)
        self.assertTrue(os.path.exists(out))
        outs = [str(self.dir / f"m{k}.wav") for k in range(2)]
        self.assertEqual(child.request({"lines": [{"text": "一。", "ref": str(self.ref), "out": o} for o in outs]}, lambda *a: None)["durs"], [0.1, 0.1])
        with self.assertRaises(RuntimeError):
            child.request({"text": "fail now", "ref": str(self.ref), "out": out}, lambda *a: None)
        calls = []

        def stop_soon(frac, stage):
            calls.append(frac)
            if len(calls) > 3:
                raise W.Cancelled()

        with self.assertRaises(W.Cancelled):
            child.request({"text": "slow line", "ref": str(self.ref), "out": str(self.dir / "slow.wav")}, stop_soon)
        self.assertEqual(child.request({"text": "又一句。", "ref": str(self.ref), "out": out}, lambda *a: None)["dur"], 0.1)  # still serving


class ConformanceTest(unittest.TestCase):
    """Every check of the kit passes, `manifest` too: the kit reads a manifest by the studio's own rules (manifest_rules),
    so the studio's speech environment (env) and a module of its package (entry = ["-m", ...]) are taken as the registry
    takes them (FolderTest). The kit is pointed at the stand-in entry file instead."""

    def test_the_kit(self):
        sys.path.insert(0, str(ROOT / "sdk" / "conformance"))
        from vs_conformance import kit as k

        manifest, errs = k.read_manifest(FOLDER)
        self.assertEqual(errs, [])
        # The stand-in inherits the real worker's fixed variant. On supported hosts the
        # automatic choice must still agree. Other hosts can run the same protocol checks
        # without relying on the manifest's arbitrary first-variant fallback.
        variant = W.IndexTTS2.variant
        chosen, note = k.pick_variant(manifest)
        if not note:
            self.assertEqual(chosen["name"], variant)
        with mock.patch.object(k._Kit, "command", return_value=[str(ENTRY)]):
            report = k.run(FOLDER, python=sys.executable, variant=variant, timeout=60, load_timeout=120)
        self.assertEqual(report.findings, [], report.text())
        for name in ("describe", "describe_matches_manifest", "run_before_load", "load", "golden", "outputs", "dropped", "invalid", "unsupported_op",
                     "item_failure", "cancel", "serves_after_cancel", "shutdown", "exits_on_stdin_close", "stdout_clean", "schema"):
            self.assertTrue(report.checks[name].ok, (name, report.text()))


if __name__ == "__main__":
    unittest.main()
