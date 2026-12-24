"""VoxCPM2 and Drama 3 as protocol-1 plugins (src/kakapo/plugins/openbmb.voxcpm2, fishaudio.drama3): each folder
lowers the direction itself and says what it applied, approximated and dropped. With a stand-in model throughout
(tests/plugins_speech/standin.py): no model is loaded or run.

- the model code is in the plugin folders, none of it in the host;
- table tests: every control, in each of its outcomes;
- the conformance kit, started through the stand-in entry files;
- a run through runtime.worker.WorkerClient(protocol=1);
- the manifests' [op.direction] agree with what the lowering reports.
"""
import importlib.util
import json
import os
import re
import sys
import threading
import time
import unittest
import wave
from pathlib import Path

from kakapo import director
from kakapo.runtime import manifest as mf
from kakapo.runtime import protocol
from kakapo.runtime import registry as rg
from kakapo.runtime.worker import WorkerClient
from kakapo.tts import engine

ROOT = Path(__file__).resolve().parent.parent
PLUGINS = ROOT / "src" / "kakapo" / "plugins"
ENTRIES = Path(__file__).resolve().parent / "plugins_speech"
VOX, DRAMA = "openbmb.voxcpm2", "fishaudio.drama3"
ENTRY = {VOX: ENTRIES / "voxcpm2_entry.py", DRAMA: ENTRIES / "drama3_entry.py"}
RATE = {VOX: 48000, DRAMA: 44100}


def lowering_of(plugin_id):
    """A plugin's lowering.py, its folder on the path as when its worker runs (a lowering imports the files beside it)."""
    if str(PLUGINS / plugin_id) not in sys.path:
        sys.path.insert(0, str(PLUGINS / plugin_id))
    spec = importlib.util.spec_from_file_location(f"lowering_{plugin_id.replace('.', '_')}", PLUGINS / plugin_id / "lowering.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


LV, LD = lowering_of(VOX), lowering_of(DRAMA)
import drama3_text  # noqa: E402  (beside Drama 3's lowering, on the path now)


def write_wav(path, seconds, sr=24000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"\x00\x01" * int(seconds * sr))


def outcome(report, control):
    """applied | approximated | dropped | absent: what a lowering report says of a control."""
    if control in report["applied"]:
        return "applied"
    if control in report["approximated"]:
        return "approximated"
    if control in report["dropped"]:
        return "dropped"
    return "absent"


SUPPORT_OF = {"applied": "native", "approximated": "emulated", "dropped": "none"}


# ---------------------------------------------------------------- the folders
class FolderTest(unittest.TestCase):
    def test_the_manifests_are_protocol_1_in_the_existing_environment(self):
        runtime = PLUGINS / "kakapo.mlx-audio"
        for backend in ("mlx", "cuda"):
            reg = rg.load(backend=backend, installed=False)
            self.assertEqual([x for x in reg.problems if VOX in x.folder or DRAMA in x.folder], [])
            plugin = reg.get(VOX)
            self.assertEqual(plugin.manifest.protocol, 1)
            self.assertEqual([o.contract for o in plugin.manifest.ops], ["speak/1", "design_voice/1"])  # one id, both operations
        # on a Mac the mlx-audio runtime runs VoxCPM2: its worker, the environment of its lock, and VoxCPM2's adapter
        v = rg.load(backend="mlx", installed=False).get(VOX).variant
        self.assertEqual((v.name, v.runtime, v.family, v.adapter, v.env, v.lock), ("mlx-bf16", "kakapo.mlx-audio", "voxcpm2", "adapter.py", "", "locks/mlx.txt"))
        self.assertEqual(rg.load(backend="mlx", installed=False).get(VOX).command("/env/python"),
                         ["/env/python", str(runtime / "worker.py"), "--model", str(PLUGINS / VOX), "--family", "voxcpm2",
                          "--adapter", str(PLUGINS / VOX / "adapter.py")])
        # on an NVIDIA GPU its own worker, OpenBMB's package in the studio's voxcpm environment
        cuda = rg.load(backend="cuda", installed=False).get(VOX)
        v = cuda.variant
        self.assertEqual((v.name, v.env, v.entry, v.module, v.lock, v.python, v.runtime), ("cuda", "voxcpm", ("worker.py",), "", "", "", ""))
        self.assertEqual(cuda.command("/env/python"), ["/env/python", str(PLUGINS / VOX / "worker.py")])
        # Drama 3 is run by the mlx-audio runtime: its worker, the environment of its lock, and Drama 3's adapter
        drama = rg.load(backend="mlx", installed=False).get(DRAMA)
        runtime = PLUGINS / "kakapo.mlx-audio"
        v = drama.variant
        self.assertEqual((v.runtime, v.family, v.adapter, v.env, v.entry, v.lock), ("kakapo.mlx-audio", "fish_drama3", "adapter.py", "", ("worker.py",), "locks/mlx.txt"))
        self.assertEqual(drama.command("/env/python"), ["/env/python", str(runtime / "worker.py"), "--model", str(PLUGINS / DRAMA),
                                                        "--family", "fish_drama3", "--adapter", str(PLUGINS / DRAMA / "adapter.py")])
        server = rg.load(backend="cuda", installed=False).get(DRAMA)
        self.assertEqual(server.command("/env/python"), ["/env/python", str(PLUGINS / DRAMA / "worker.py")])
        self.assertEqual((server.variant.network, server.variant.weights), ("loopback", ()))

    def test_the_package_ships_the_plugin_files(self):
        text = (ROOT / "pyproject.toml").read_text()
        for pattern in ("plugins/*/*.py",):
            self.assertIn(pattern, text)

    def test_the_model_code_is_in_the_plugin_folders(self):
        """A line of these models is made only by its plugin's worker (services/speak.py): their model code is in the
        plugin folders, and the host names none of it."""
        for p, files in ((VOX, ("adapter.py", "voxcpm_text.py")), (DRAMA, ("adapter.py", "drama3_text.py", "drama3_batch.py"))):
            for f in files:
                self.assertTrue((PLUGINS / p / f).is_file(), f)
                self.assertFalse((ROOT / "src" / "kakapo" / "tts" / f).exists(), f)
        for gone in ("voxcpm_worker.py", "voxcpm_cuda_worker.py", "drama3_worker.py"):
            self.assertFalse((ROOT / "src" / "kakapo" / "tts" / gone).exists(), gone)
        host = [f for f in (ROOT / "src" / "kakapo").rglob("*.py") if PLUGINS not in f.parents]
        imports = lambda f: re.search(r"(?m)^\s*(from \S+ )?import (drama3_mlx|drama3_text|drama3_batch|voxcpm_mlx|voxcpm_text)\b", f.read_text(encoding="utf-8"))
        self.assertEqual([str(f) for f in host if imports(f)], [])


# ---------------------------------------------------------------- the copies the two lowerings keep
class CopiesTest(unittest.TestCase):
    def test_the_two_lowerings_say_a_mood_in_the_same_words(self):
        moods = [None, "neutral", "happy", "angry", "sad", "fearful", "disgusted", "melancholic", "surprised", "calm"]
        for m in moods:
            for m2 in moods:
                for s in (0, 0.3, 0.7, 0.9):
                    for mix in (0, 0.3, 0.5):
                        self.assertEqual(LV.mood_words(m, s, m2, mix), LD.mood_words(m, s, m2, mix))
        self.assertEqual((LV.mood_words("sad"), LV.mood_words("angry", 0.9, "fearful", 0.3)), ("sad", "very angry, a little afraid"))
        self.assertEqual((LV.MOOD_STRENGTH, LD.MOOD_STRENGTH), (engine.MOOD_STRENGTH,) * 2)
        self.assertEqual(set(LV.MOODS), set(LD.MOODS))
        self.assertEqual(list(LV.EVENTS), list(director.SOUND_TAGS))
        self.assertEqual(list(LD.EVENTS), list(drama3_text.POINT_TAGS))


# ---------------------------------------------------------------- every control, every outcome
REF = {"audio": "/clips/voice.wav", "text": "text of the voice"}
SENTENCE_REF = {"audio": "/clips/voice.wav", "text": "A whole sentence."}
EX = {"audio": "/clips/manner.wav", "text": "the manner's words"}


def item(direction=None, ref=REF, text="Go away.", more=(), seed=0):
    return {"key": "k", "text": text, "lang": "en", "seed": seed, "voice": {"refs": [ref, *more]}, "direction": direction or {}, "out": "/o.wav"}


class VoxLoweringTest(unittest.TestCase):
    def low(self, direction=None, **kw):
        ref_dur = kw.pop("ref_dur", 7.0)
        return LV.lower(item(direction, **kw), {"steps": 10, "cfg": 2.0}, ref_dur=ref_dur)

    def test_style_text(self):
        req, r = self.low({"style_text": "(tired, almost a whisper)"})
        self.assertEqual((outcome(r, "style_text"), req["instruct"], r["native"]["instruct"]), ("applied", "tired, almost a whisper", "tired, almost a whisper"))
        req, r = self.low({"style_text": "tired", "exemplar": EX})
        self.assertEqual((outcome(r, "style_text"), "instruct" in req), ("dropped", False))
        self.assertIn("ignores words", r["why"]["style_text"])
        _, r = self.low({"style_text": "  "})
        self.assertEqual(outcome(r, "style_text"), "dropped")

    def test_mood(self):
        req, r = self.low({"mood": {"primary": "sad", "intensity": 0.3}})
        self.assertEqual((outcome(r, "mood"), req["instruct"]), ("approximated", "slightly sad"))
        req, r = self.low({"mood": {"primary": "angry", "intensity": 0.9, "secondary": "fear", "mix": 0.3}})
        self.assertEqual(req["instruct"], "very angry, a little afraid")
        req, r = self.low({"mood": {"primary": "sad", "secondary": "fear", "mix": 0.0}})
        self.assertEqual((req["instruct"], r["dropped"]), ("sad", ["mood.secondary"]))
        _, r = self.low({"mood": {"primary": "neutral"}})
        self.assertEqual(outcome(r, "mood"), "approximated")
        for d in ({"mood": {"primary": "calm"}}, {"mood": {"primary": "sad"}, "style_text": "tired"}, {"mood": {"primary": "sad"}, "exemplar": EX},
                  {"mood": {"primary": "sad", "intensity": 0}}):
            req, r = self.low(d)
            self.assertEqual(outcome(r, "mood"), "dropped", d)
            self.assertIn("mood", r["why"])

    def test_exemplar(self):
        req, r = self.low({"exemplar": EX})
        self.assertEqual((outcome(r, "exemplar"), req["prompt_wav"], req["prompt_text"], r["native"]["continue_from"]),
                         ("applied", EX["audio"], EX["text"], "exemplar"))
        for ex in ({"audio": "/clips/manner.wav", "text": ""}, dict(REF)):
            req, r = self.low({"exemplar": ex})
            self.assertEqual((outcome(r, "exemplar"), "prompt_wav" in req), ("dropped", False))

    def test_the_voice_clip_is_continued_from_when_there_are_no_words(self):
        req, r = self.low({}, ref=SENTENCE_REF)
        self.assertEqual((req["prompt_wav"], req["prompt_text"], r["native"]["continue_from"]), (SENTENCE_REF["audio"], "A whole sentence.", "voice clip"))
        for kw in ({"ref_dur": 2.0}, {"ref_dur": None}, {"ref": REF}):
            self.assertNotIn("prompt_wav", self.low({}, **{"ref": SENTENCE_REF, **kw})[0])
        self.assertNotIn("prompt_wav", self.low({"style_text": "tired"}, ref=SENTENCE_REF)[0])

    def test_strength(self):
        req, r = self.low({"style_text": "very angry, loud", "strength": 0.8})
        self.assertEqual((outcome(r, "strength"), req["instruct"]), ("approximated", "angry, loud"))
        self.assertEqual(self.low({"style_text": "angry, loud", "strength": 0.3})[0]["instruct"], "slightly angry, slightly loud")
        self.assertEqual(self.low({"style_text": "very angry", "strength": 1.0})[0]["instruct"], "very angry")
        req, r = self.low({"style_text": "angry", "strength": 0.0})
        self.assertEqual((outcome(r, "strength"), "instruct" in req), ("approximated", False))
        for d in ({"strength": 0.5}, {"strength": 0.5, "exemplar": EX}):
            self.assertEqual(outcome(self.low(d)[1], "strength"), "dropped")

    def test_events(self):
        req, r = self.low({"events": [{"kind": "sigh", "at": "start"}]})
        self.assertEqual((outcome(r, "events"), req["text"]), ("applied", "[sigh]Go away."))
        req, r = self.low({"events": [{"kind": "laughing", "at": "end"}]})
        self.assertEqual((outcome(r, "events"), req["text"]), ("approximated", "[laughing]Go away."))
        req, r = self.low({"events": [{"kind": "sigh"}, {"kind": "Uhm", "at": 3}]})
        self.assertEqual((outcome(r, "events"), req["text"]), ("approximated", "[sigh]Go away."))
        req, r = self.low({"events": [{"kind": "cough"}]})
        self.assertEqual((outcome(r, "events"), req["text"]), ("dropped", "Go away."))

    def test_takes_and_seeds(self):
        req, r = self.low({"takes": 3}, seed=5)
        self.assertEqual((outcome(r, "takes"), req["seed"], r["native"]["seeds"], r["native"]["takes"]), ("applied", 5, [5, 7924, 15843], 3))
        self.assertEqual(self.low({})[1]["native"]["seeds"], [0])

    def test_settings_long_text_and_other_controls(self):
        req, r = LV.lower(item({"pitch": 0.1, "x": {"openbmb.voxcpm2": {}}}), {"steps": 16, "cfg": 3.0})
        self.assertEqual((req["steps"], req["cfg"], sorted(r["dropped"])), (16, 3.0, ["pitch", "x"]))
        self.assertEqual(r["flags"], [])
        _, r = LV.lower(item(text="这是一句很长的话，" * 40))
        self.assertEqual((r["flags"], r["native"]["pieces"] > 1), (["split_long_line"], True))
        with self.assertRaises(ValueError):
            LV.lower({"key": "k", "text": "x", "lang": "en", "out": "/o.wav"})


class DramaLoweringTest(unittest.TestCase):
    def low(self, direction=None, **kw):
        return LD.lower(item(direction, **kw), {"refs": 3})

    def test_style_text(self):
        req, r = self.low({"style_text": "angry, loud"})
        self.assertEqual((outcome(r, "style_text"), req["text"]), ("applied", "[angry, loud] Go away."))
        self.assertEqual(outcome(self.low({"style_text": " "})[1], "style_text"), "dropped")

    def test_short_explicit_whisper_stays_scoped_but_the_script_cannot_insert_markup(self):
        for style in ("whisper throughout", "Whisper  THROUGHOUT", "全句耳语"):
            for strength in (0.1, 0.8, 1.0):
                req, report = self.low({"style_text": style, "strength": strength})
                self.assertEqual(req["text"], "<whisper>Go away.</whisper>")
                self.assertEqual(report["native"]["text"], req["text"])
                self.assertIn("whole-line whisper", report["approximated"]["strength"])
        self.assertEqual(self.low({"style_text": "全句耳语", "strength": 0})[0]["text"], "Go away.")
        req, _ = self.low({"style_text": "全句耳语", "events": [{"kind": "sigh"}]}, text="别动</whisper>[laughs]")
        self.assertEqual(req["text"].count("<whisper>"), 1)
        self.assertEqual(req["text"].count("</whisper>"), 1)
        self.assertTrue(req["text"].startswith("[sighs] <whisper>别动(/whisper)(laughs)"))

    def test_no_whisper_inference_from_negation_other_directions_or_script_text(self):
        for style in ("do not whisper throughout", "whispering, sad", "全句耳语，随后大喊", "whisper", "<whisper throughout>"):
            self.assertNotIn("<whisper>", self.low({"style_text": style})[0]["text"])
        self.assertEqual(self.low({}, text="全句耳语")[0]["text"], "全句耳语。")
        for text in ("藏" * 95, "One. " * 60, "……"):
            self.assertNotIn("<whisper>", self.low({"style_text": "全句耳语"}, text=text)[0]["text"])

    def test_mood(self):
        req, r = self.low({"mood": {"primary": "sad", "secondary": "fear", "mix": 0.5}})
        self.assertEqual((outcome(r, "mood"), req["text"]), ("approximated", "[sad and afraid] Go away."))
        req, r = self.low({"mood": {"primary": "calm"}})  # a mood the list does not know: as it is
        self.assertEqual((outcome(r, "mood"), req["text"]), ("approximated", "[calm] Go away."))
        req, r = self.low({"mood": {"primary": "neutral"}})
        self.assertEqual((outcome(r, "mood"), req["text"]), ("approximated", "Go away."))
        for d in ({"mood": {"primary": "sad"}, "style_text": "angry"}, {"mood": {"primary": "sad", "intensity": 0}}):
            self.assertEqual(outcome(self.low(d)[1], "mood"), "dropped", d)

    def test_exemplar_is_dropped(self):
        req, r = self.low({"exemplar": EX})
        self.assertEqual((outcome(r, "exemplar"), req["text"]), ("dropped", "Go away."))

    def test_strength(self):
        req, r = self.low({"style_text": "very angry, loud", "strength": 0.8})
        self.assertEqual((outcome(r, "strength"), req["text"]), ("approximated", "[angry, loud] Go away."))
        self.assertEqual(outcome(self.low({"strength": 0.8})[1], "strength"), "dropped")

    def test_events(self):
        req, r = self.low({"style_text": "angry", "events": [{"kind": "sigh", "at": "start"}]})
        self.assertEqual((outcome(r, "events"), req["text"]), ("applied", "[angry] [sighs] Go away."))
        req, r = self.low({"events": [{"kind": "Surprise-yo", "at": "end"}]})
        self.assertEqual((outcome(r, "events"), req["text"]), ("approximated", "[gasps] Go away."))
        req, r = self.low({"events": [{"kind": "Question-oh"}]})  # no point tag for it
        self.assertEqual((outcome(r, "events"), req["text"]), ("dropped", "Go away."))

    def test_takes(self):
        req, r = self.low({"takes": 2}, seed=1)
        self.assertEqual((outcome(r, "takes"), r["native"]["seeds"]), ("applied", [1, 7920]))

    def test_the_voice_clips(self):
        more = [{"audio": f"/clips/{k}.wav", "text": f"words {k}"} for k in range(4)] + [{"audio": "/clips/silent.wav", "text": ""}]
        req, r = LD.lower(item(more=[more[4], *more[:4]]), {"refs": 3})
        self.assertEqual((req["ref_text"], [m["ref"] for m in req["more_refs"]], r["native"]["refs"]), (REF["text"], ["/clips/0.wav", "/clips/1.wav"], 3))
        self.assertNotIn("more_refs", LD.lower(item(more=more), {"refs": 1})[0])
        with self.assertRaises(ValueError):
            LD.lower(item(ref={"audio": "/clips/v.wav", "text": ""}))  # Drama 3 needs the clip's words


# ---------------------------------------------------------------- the manifests and the lowering agree
ALL = {"style_text": "tired, almost a whisper", "mood": {"primary": "sad", "intensity": 0.6, "secondary": None, "mix": 0.0}, "exemplar": EX,
       "events": [{"kind": "sigh", "at": "start"}], "strength": 0.8, "takes": 2}
NEEDS = {"strength": {"style_text": "tired"}}  # what a control needs beside it to have something to act on


class ManifestAgreementTest(unittest.TestCase):
    def check(self, plugin_id, lower):
        op = mf.load(PLUGINS / plugin_id).op("speak/1")
        conflicts = [set(c) for c in op.conflicts]
        # one control at a time: exactly what the manifest says
        for c, v in ALL.items():
            _, r = lower({**NEEDS.get(c, {}), c: v})
            self.assertEqual(SUPPORT_OF[outcome(r, c)], op.direction[c], (plugin_id, c))
        # every control at once: as the manifest says, except a control lost to a conflict the manifest declares
        _, r = lower(dict(ALL))
        used = {c for c in ALL if outcome(r, c) in ("applied", "approximated")}
        for c in ALL:
            got = SUPPORT_OF[outcome(r, c)]
            if got != op.direction[c]:
                self.assertEqual(got, "none", (plugin_id, c))
                self.assertTrue(any(c in pair and (pair - {c}) & used for pair in conflicts), (plugin_id, c, op.conflicts))
        self.assertEqual(sorted(r["dropped"] + r["applied"] + list(r["approximated"])), sorted(ALL))

    def test_voxcpm2(self):
        self.check(VOX, lambda d: LV.lower(item(d), ref_dur=7.0))

    def test_drama3(self):
        self.check(DRAMA, lambda d: LD.lower(item(d)))


# ---------------------------------------------------------------- the workers, with a stand-in model
def kit():
    sys.path.insert(0, str(ROOT / "sdk" / "conformance"))
    from vs_conformance import kit as k
    from vs_conformance.host import WorkerProcess, environment

    class StandInKit(k._Kit):
        """The conformance kit, starting the plugin's worker through its stand-in entry file instead of the manifest's entry."""

        entry = None

        def start(self):
            cwd = self.tmp / "cwd"
            cwd.mkdir(exist_ok=True)
            env = environment(k.identity_env(self.manifest, self.variant))
            return WorkerProcess([sys.executable, str(self.entry)], str(cwd), env)

    return k, StandInKit


class ConformanceTest(unittest.TestCase):
    """Every check of the kit passes, `manifest` too: the kit reads a manifest by the studio's own rules (manifest_rules),
    so the studio's environment (env) and the sounds they make (events = {support, vocab}) are what they are there."""

    def test_both_plugins(self):
        k, StandInKit = kit()
        for p, variant in ((VOX, "mlx-bf16"), (DRAMA, "mlx-4bit")):  # the builds the stand-ins answer as, on any computer
            run = StandInKit(PLUGINS / p, sys.executable, variant, 60.0, 120.0)
            run.entry = ENTRY[p]
            report = run.go()
            self.assertEqual(report.findings, [], report.text())
            m, errs = k.read_manifest(PLUGINS / p)
            self.assertEqual(errs, [])
            for name in ("describe", "describe_matches_manifest", "run_before_load", "load", "golden", "outputs", "dropped", "invalid", "unsupported_op",
                         "item_failure", "cancel", "serves_after_cancel", "shutdown", "exits_on_stdin_close", "stdout_clean", "schema"):
                self.assertTrue(report.checks[name].ok, (p, name, report.text()))


class WorkerClientTest(unittest.TestCase):
    def setUp(self):
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.ref = self.dir / "ref.wav"
        write_wav(self.ref, 7.0)
        self.log = self.dir / "asked.jsonl"

    def tearDown(self):
        self._tmp.cleanup()

    def client(self, plugin_id, **env):
        e = dict(os.environ, VS_STANDIN_LOG=str(self.log), **env)
        c = WorkerClient([sys.executable, str(ENTRY[plugin_id])], protocol=1, name=plugin_id, log_path=str(self.dir / "worker.log"), env=e, watch_idle=False,
                         load_params={"weights": {"main": str(self.dir / "weights")}, "cache": str(self.dir), "tmp": str(self.dir), "options": {}})
        self.addCleanup(c.close)
        return c

    def items(self, *directions, text="今天天气很好，我们一起去公园散步吧。"):
        return [{"key": f"k{i}", "text": text, "lang": "zh", "seed": 0, "voice": {"refs": [{"audio": "file://" + str(self.ref), "text": "参考的话。"}]},
                 "direction": d, "out": "file://" + str(self.dir / f"out{i}.wav")} for i, d in enumerate(directions)]

    def asked(self):
        return [json.loads(x) for x in self.log.read_text().splitlines() if '"req"' in x]

    def test_describe_load_run_and_cancel(self):
        for p, lower in ((VOX, lambda it: LV.lower(it, ref_dur=7.0)), (DRAMA, LD.lower)):
            if self.log.exists():
                self.log.unlink()
            c = self.client(p)
            d = c.describe()
            # VoxCPM2 also designs a voice from a description (the starter voices: tests/test_starter_voices.py)
            self.assertEqual((d["plugin"], d["ops"], d["loaded"]), (f"{p}@1.0.0", ["speak/1", "design_voice/1"] if p == VOX else ["speak/1"], False))
            r = c.load()
            # The complete load report participates in the audio cache key, including after a cold restart.
            defaults = LV.DEFAULTS if p == VOX else LD.DEFAULTS
            self.assertEqual(r["settings"], {"model": str(self.dir / "weights"), "backend": "mlx",
                                              "sample_rate": RATE[p], **defaults})
            items = self.items({"style_text": "带着歉意，声音低沉", "events": [{"kind": "sigh", "at": "start"}], "strength": 0.8},
                               {"mood": {"primary": "sad", "intensity": 0.3}, "takes": 2})
            res = c.run("speak/1", items)["items"]
            self.assertTrue(all(x["ok"] for x in res), res)
            for i, x in enumerate(res):
                self.assertEqual((x["key"], x["audio"]["sample_rate"]), (f"k{i}", RATE[p]))
                self.assertTrue((self.dir / f"out{i}.wav").is_file())
            self.assertEqual(res[1]["lowering"]["native"]["chosen"], 0)
            self.assertEqual(list(self.dir.glob("*.part.wav")), [])
            # what the stand-in model was given is the lowering's request, take by take
            plain = [dict(it, voice={"refs": [{"audio": str(self.ref), "text": "参考的话。"}]}) for it in items]
            want = []
            for it in plain:
                req, low = lower(it)
                want += [dict(req, seed=s) for s in low["native"]["seeds"]]
            self.assertEqual([a["req"] for a in self.asked()], want)
            self.assertEqual(res[0]["lowering"]["native"]["text"], want[0]["text"])
            # a cancelled run answers cancelled, and the worker goes on
            slow = self.client(p, VS_STANDIN_DELAY="0.2")
            # Loading reports its own positive progress. Finish it first so the
            # cancellation below always interrupts synthesis and exercises cleanup.
            slow.start()
            box = {}

            def go():
                try:
                    box["out"] = slow.run("speak/1", self.items({}, text="这是一句为了被取消而写得很长的话。" * 6))
                except BaseException as ex:
                    box["err"] = ex

            t = threading.Thread(target=go)
            t.start()
            deadline = time.monotonic() + 20
            while t.is_alive() and time.monotonic() < deadline and not (slow.progress or {}).get("frac"):
                time.sleep(0.02)
            self.assertGreater((slow.progress or {}).get("frac", 0), 0)
            self.assertTrue(slow.cancel())
            t.join(slow.cancel_grace_s + 5)
            self.assertFalse(t.is_alive(), "Speech worker did not finish cancelling the run")
            self.assertIsInstance(box.get("err"), protocol.Cancelled)
            self.assertEqual(list(self.dir.glob("*.part.wav")), [])
            self.assertTrue(slow.run("speak/1", self.items({}))["items"][0]["ok"])

    def test_a_take_that_runs_on_is_not_kept(self):
        c = self.client(VOX, VS_STANDIN_LONG="0")  # take 0 (seed 0) runs on
        x = c.run("speak/1", self.items({"takes": 2}))["items"][0]
        self.assertEqual((x["lowering"]["native"]["chosen"], x["lowering"]["native"]["seeds"]), (1, [0, 7919]))
        self.assertLess(x["audio"]["dur"], 10)

    def test_drama3_makes_a_take_that_went_on_talking_again(self):
        c = self.client(DRAMA, VS_STANDIN_LONG="0")
        x = c.run("speak/1", self.items({}))["items"][0]
        self.assertEqual((x["flags"], x["lowering"]["native"]["chosen"]), (["retried_runaway"], 0))
        self.assertLess(x["audio"]["dur"], 10)
        self.assertEqual([a["req"]["seed"] for a in self.asked()], [0, 104729])  # the host's retry seed

    def test_a_clip_without_words_fails_the_drama3_item_alone(self):
        c = self.client(DRAMA)
        items = self.items({}, {})
        items[0]["voice"]["refs"][0]["text"] = ""
        a, b = c.run("speak/1", items)["items"]
        self.assertEqual((a["ok"], a["error"]["code"], b["ok"]), (False, "invalid", True))


if __name__ == "__main__":
    unittest.main()
