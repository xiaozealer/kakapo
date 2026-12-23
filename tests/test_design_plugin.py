"""Voice design through Breeze TTS 2's plugin (plugins/breezeblue.breeze-tts2), the only way voices are designed: its
manifest, its worker (the mlx-audio runtime's, with Breeze's adapter and a stand-in model: tests/plugins_audio/) and
casting/design.py's Breeze, which asks it for takes (design_voice/1) and clips cloned from them (speak/1) and hears their
words itself. When the plugin cannot run here, a design fails with the user's sentence (speech_models.Unready). No
model is loaded."""
import ast
import importlib
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import textwrap
import time
import wave
from pathlib import Path
from unittest import mock

import numpy as np

from kakapo.casting import design
from kakapo.runtime import registry as rg
from kakapo.runtime import select, voice_levels
from kakapo.runtime.pool import Pool
from kakapo.services import steps
from kakapo.speech_models import Unready
from tests.helpers import WorkspaceCase
from tests.test_design import FakeBreeze, FakeScorer

ROOT = Path(__file__).resolve().parent.parent
SDK = ROOT / "sdk"
PLUGIN_ID = "breezeblue.breeze-tts2"
FOLDER = ROOT / "src" / "kakapo" / "plugins" / PLUGIN_ID
STANDIN = ROOT / "tests" / "plugins_audio" / "breeze_adapter.py"  # Breeze's adapter with the stand-in model
RUNTIME = "kakapo.mlx-audio"
if str(SDK / "conformance") not in sys.path:
    sys.path.insert(0, str(SDK / "conformance"))
vs = importlib.import_module("vs_conformance")

def standin_folder(root, entry=None):
    """A copy of the plugin folder under `root`, beside a copy of the mlx-audio runtime that runs it, whose adapter.py is
    the stand-in's (or `entry`, a script's text)."""
    folder = Path(root) / PLUGIN_ID
    shutil.copytree(FOLDER, folder)
    shutil.copytree(FOLDER.parent / RUNTIME, Path(root) / RUNTIME, ignore=shutil.ignore_patterns("__pycache__"))
    (folder / "adapter.py").write_text(entry or f"import sys\nsys.path[:0] = [{str(STANDIN.parent)!r}]\nfrom breeze_adapter import *  # noqa: F403\n", encoding="utf-8")
    return folder


def wav_facts(path):
    with wave.open(str(path)) as w:
        return w.getframerate(), w.getsampwidth(), w.getnchannels(), w.getnframes() / w.getframerate()


# ----- the manifest, the registry and the steps

def test_the_plugin_serves_design_and_cloning_on_a_mac_and_keeps_its_row():
    reg = rg.load(backend="mlx", installed=False)
    assert reg.problems == []
    p = reg.get(PLUGIN_ID)
    assert p.manifest.protocol == 1 and [o.contract for o in p.manifest.ops] == ["design_voice/1", "speak/1"]
    runtime = FOLDER.parent / RUNTIME  # the mlx-audio runtime runs it, with its adapter, in the environment of the runtime's lock
    assert (p.variant.runtime, p.variant.family, p.variant.adapter, p.variant.env, p.variant.lock) == (RUNTIME, "breeze_tts", "adapter.py", "", "locks/mlx.txt")
    assert p.command("/env/python") == ["/env/python", str(runtime / "worker.py"), "--model", str(FOLDER), "--family", "breeze_tts",
                                        "--adapter", str(FOLDER / "adapter.py")]
    assert not (FOLDER / "worker.py").exists() and not (FOLDER / "_vs_worker.py").exists()
    assert p.manifest.op("design_voice/1").direction["style_text"] == "emulated"
    sp = p.manifest.op("speak/1")
    assert sp.voice.modes == ("clone",) and sp.voice.needs_text and (sp.voice.refs_min, sp.voice.refs_max) == (1, 1)
    assert sp.direction["style_text"] == "native" and all(sp.direction[c] == "none" for c in ("mood", "exemplar", "strength", "takes", "events"))
    for o in p.manifest.ops:
        assert set(o.x) == {"cfg", "temperature", "top_k"} and o.sample_rate == 24000
    # its row in the Models sheet is as it was (models.py reads it from the manifest)
    e = next(e for e in reg.catalogue_entries() if e["plugin"] == PLUGIN_ID)
    assert (e["id"], e["task"], e["memory_gb"], e["env"], e["only"]) == ("breeze-tts-2", "designing", 11, "", "mlx")
    assert e["weights"][:2] == ("dir", "mlx-community/Breeze-TTS-2-mlx") and e["weights"][2] == rg.ConfigFolder("breeze_weights_dir")
    assert rg.load(backend="cuda", installed=False).get(PLUGIN_ID).variant is None


def test_plugins_check_accepts_the_manifest(capsys):
    from kakapo.runtime import plugins_cli

    assert plugins_cli.cmd_check(mock.Mock(folder=str(FOLDER), run=False, workspace=None)) == 0
    assert "The manifest is valid." in capsys.readouterr().out


def test_the_design_step_is_answered_on_a_mac_only(monkeypatch):
    monkeypatch.setattr(steps, "installed", lambda p: True)
    try:
        steps.refresh()
        steps.use(registry=rg.load(backend="mlx", installed=False))
        assert steps.plugin("design").id == PLUGIN_ID and steps.why_not("design") == ""
        steps.refresh()
        steps.use(registry=rg.load(backend="cuda", installed=False))
        assert steps.plugin("design") is None and steps.candidate("design") is None
    finally:
        steps._state.update(registry=None, unavailable={})


def test_nothing_in_the_plugin_folder_imports_the_studio():
    for f in FOLDER.rglob("*.py"):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            assert not [n for n in names if n == "kakapo" or n.startswith("kakapo.")], (f.name, names)
        for node in ast.walk(tree):  # nor by name (importlib.import_module, __import__, runpy)
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                assert not node.args[0].value.startswith("kakapo"), (f.name, node.args[0].value)


def test_the_plugins_length_rules_are_the_speech_models():
    sys.path.insert(0, str(FOLDER))
    try:
        bt = importlib.import_module("breeze_text")
    finally:
        sys.path.remove(str(FOLDER))
    vox = FOLDER.parent / "openbmb.voxcpm2"  # the two plugins' copies
    sys.path.insert(0, str(vox))
    try:
        vt = importlib.import_module("voxcpm_text")
    finally:
        sys.path.remove(str(vox))

    for text in ("The morning was quiet.", "早上很安静，我沿着小路慢慢走到村口。", "Hi", "  ", "a b c d e f g h"):
        for secs in (0.5, 3.0, 9.9, 12.0, 30.0, 120.0):
            assert bt.runaway(secs, text) == vt.runaway(secs, text), (secs, text)
    rng = np.random.default_rng(3)
    y = np.concatenate([np.zeros(4000), 0.3 * rng.standard_normal(24000), 1e-4 * rng.standard_normal(6000)]).astype(np.float32)
    for sr in (16000, 24000):
        assert np.array_equal(bt.trim_silence(y, sr), vt.trim_silence(y, sr))
    assert np.array_equal(bt.trim_silence(y[:10], 24000), vt.trim_silence(y[:10], 24000))


def test_the_kit_finds_the_worker_conforms(tmp_path):
    report = vs.run(standin_folder(tmp_path), python=sys.executable, timeout=60)
    assert report.ok, report.text()
    for name in ("manifest", "describe", "describe_matches_manifest", "run_before_load", "load", "golden", "outputs", "dropped",
                 "invalid", "unsupported_op", "shutdown", "exits_on_stdin_close", "stdout_clean", "schema"):
        assert report.checks[name].ok is True, (name, report.text())


# ----- Breeze is a designer, not a narrator

def test_breeze_is_never_the_chapters_speech_model():
    from kakapo.services.speak import PluginUnavailable, SpeakService

    s = SpeakService(mock.Mock(version="voxcpm2"), registry=rg.load(backend="mlx", installed=False))
    for v in ("2.0", "voxcpm2", "drama3", "breeze-tts-2", "breezeblue", "designing"):
        try:
            p = s.plugin(v)
        except PluginUnavailable:  # no chapter's speech model of that name here
            p = None
        assert p is None or p.id != PLUGIN_ID, v


def test_a_speech_step_chosen_automatically_is_not_breeze():
    """A plan's speech step: Breeze serves speak/1 in clone mode, but where it runs VoxCPM2 does too, in the same
    environment (so installed together) and with less memory; a commercial licence setting excludes Breeze outright."""
    reg = rg.load(backend="mlx", installed=False)
    cands = [p for p in reg.serving("speak/1") if p.manifest.protocol == 1]
    assert PLUGIN_ID in [p.id for p in cands]
    local = {p.id for p in cands if p.variant and p.variant.backend == "mlx"}
    for installed in (local, {PLUGIN_ID, "openbmb.voxcpm2"}):
        for needs in (["voice:clone", "lang:zh"], ["voice:clone", "lang:en", "style_text"]):
            for budget in (None, 64.0, 16.0, 11.0):
                c = select.choose("speak", needs, cands, "personal", "mlx", "darwin-arm64", budget, installed)
                assert c.plugin is not None and c.plugin.id != PLUGIN_ID, (installed, needs, budget, c.reason)
    c = select.choose("speak", ["voice:clone"], [reg.get(PLUGIN_ID)], "commercial-safe", "mlx", "darwin-arm64", None, {PLUGIN_ID})
    assert c.plugin is None


# ----- takes through the plugin's worker

class ThroughThePlugin(WorkspaceCase):
    """The shipped plugin folder as the bundled "design" step, its worker the stand-in, through a pool."""

    entry = None

    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.ws, "standin.jsonl")
        self.env = mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "mlx", "VS_STANDIN_LOG": self.log})
        self.env.start()
        self.root = Path(self.ws) / "bundled"
        standin_folder(self.root, self.entry)
        self.reg = rg.Registry(backend="mlx", bundled=self.root, installed=False)
        self.assertEqual(self.reg.problems, [])
        self.pool = Pool(lambda plugin: sys.executable, workspace=self.ws, env=lambda: dict(os.environ), make_room=False)
        steps.refresh()
        steps.use(registry=self.reg, pool=self.pool)
        self.there = mock.patch.object(steps, "installed", return_value=True)
        self.there.start()
        self.heard = []

    def tearDown(self):
        self.there.stop()
        self.pool.stop_all()
        steps._state.update(registry=None, pool=None, own_pool=False, unavailable={})
        self.env.stop()
        super().tearDown()

    def breeze(self, hear=None):
        def heard(path):
            self.heard.append(os.path.basename(path))
            return hear(path) if hear else "heard"
        return design.Breeze(hear_take=heard)

    def calls(self, path=None):
        path = path or self.log
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as f:
            return [json.loads(x) for x in f]

    def anchor(self, b, lang="en", name="anchor_0.wav", desc="A man in his fifties, low and slightly husky.", **kw):
        out = os.path.join(self.ws, name)
        return out, b.take(design.ANCHOR_TEXT[lang], out, description=desc, instruct=design.NEUTRAL[lang], lang=lang, **kw)


class TakesTest(ThroughThePlugin):
    def test_load_preserves_the_original_cache_settings(self):
        from kakapo.runtime.setup import weights_paths

        plugin = self.reg.get(PLUGIN_ID)
        self.assertEqual(self.pool.settings(plugin), {
            "model": weights_paths(plugin, self.ws)["main"], "backend": "mlx", "sample_rate": 24000,
            "temperature": 0.9, "top_k": 50, "top_p": 1.0, "repetition_penalty": 1.1,
        })

    def test_a_voice_is_designed_with_its_description_and_how_it_is_said(self):
        b = self.breeze()
        try:
            for lang, desc in (("en", "A man in his fifties, low and slightly husky."), ("zh", "一位中年男性的声音，音调偏低。")):
                out, r = self.anchor(b, lang, f"anchor_{lang}.wav", desc)
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["heard"], "heard")
                self.assertAlmostEqual(r["dur"], wav_facts(out)[3], places=2)
                self.assertEqual(wav_facts(out)[:3], (24000, 2, 1))
                call = self.calls()[-1]
                self.assertEqual(call["instruct"], (desc + design.NEUTRAL[lang]).strip())  # as Breeze was always given them, joined
                self.assertEqual((call["seed"], call["cfg"], call["ref_audio"], call["temperature"], call["top_k"]), (design.SEED, 4.0, None, 0.9, 50))
                self.assertEqual(call["text"], design.ANCHOR_TEXT[lang])
            self.assertEqual(self.heard, ["anchor_en.wav", "anchor_zh.wav"])  # heard here, not in the worker
            self.assertEqual(self.pool.stats(steps.plugin("design"))["loads"], 1)
        finally:
            b.close()
        self.assertIsNone(self.pool.stats(steps.plugin("design")))  # close() stops the worker: its memory goes now

    def test_clips_are_cloned_from_the_take_through_speak(self):
        b = self.breeze()
        try:
            anchor, _ = self.anchor(b)
            calm = os.path.join(self.ws, "neutral_0.wav")
            # The worker receives a level-adjusted copy of the anchor. Verify both ends of that handoff.
            original = Path(anchor).read_bytes()
            with mock.patch.object(voice_levels, "_write", wraps=voice_levels._write) as write:
                r = b.take(design.FALLBACK["en"][0], calm, ref=anchor, ref_text=design.ANCHOR_TEXT["en"], lang="en")
            self.assertTrue(r["ok"], r)
            write.assert_called_once()
            source, prepared, _ = write.call_args.args
            self.assertEqual(source, Path(anchor))
            self.assertEqual(Path(anchor).read_bytes(), original)
            call = self.calls()[-1]
            self.assertEqual(Path(call["ref_audio"]), prepared)
            self.assertFalse(prepared.exists())
            self.assertEqual((call["ref_text"], call["instruct"], call["cfg"]), (design.ANCHOR_TEXT["en"], None, 1.0))
            angry = os.path.join(self.ws, "angry_0_mild.wav")
            words = design.MILDER["en"] + design.DIRECTION["en"]["angry"]
            r = b.take(design.MOOD_TEXT["en"]["angry"][0], angry, instruct=words, ref=anchor, ref_text=design.ANCHOR_TEXT["en"], lang="en")
            self.assertTrue(r["ok"], r)
            call = self.calls()[-1]
            self.assertEqual((call["instruct"], call["cfg"], call["seed"]), (words.strip(), 4.0, design.SEED))
            self.assertEqual(self.heard, ["anchor_0.wav", "neutral_0.wav", "angry_0_mild.wav"])
            self.assertEqual(self.pool.stats(steps.plugin("design"))["loads"], 1)  # one worker for both operations
        finally:
            b.close()

    def test_breezes_own_controls_travel_as_its_x(self):
        b = self.breeze()
        try:
            self.anchor(b, cfg=3.0, temperature=0.5, top_k=10)
            call = self.calls()[-1]
            self.assertEqual((call["cfg"], call["temperature"], call["top_k"]), (3.0, 0.5, 10))
        finally:
            b.close()

    def test_a_take_that_runs_on_is_rejected(self):
        b = self.breeze()
        try:
            out = os.path.join(self.ws, "anchor_0.wav")
            r = b.take("RUNAWAY " + design.ANCHOR_TEXT["en"], out, description="A man.", instruct=design.NEUTRAL["en"], lang="en")
            self.assertEqual(r, {"ok": False, "runaway": True})
            anchor, _ = self.anchor(b, name="anchor_1.wav")
            clone = os.path.join(self.ws, "neutral_0.wav")
            r = b.take("RUNAWAY again", clone, ref=anchor, ref_text=design.ANCHOR_TEXT["en"], lang="en")
            self.assertEqual(r, {"ok": False, "runaway": True})
            self.assertFalse(os.path.exists(out) or os.path.exists(clone))
            self.assertEqual([f for f in os.listdir(self.ws) if f.endswith(".part.wav")], [])
            self.assertEqual(self.heard, ["anchor_1.wav"])  # a take that was not made is not heard
        finally:
            b.close()

    def test_a_take_whose_words_cannot_be_heard_is_no_take(self):
        def deaf(path):
            raise RuntimeError("speech recognition failed")
        b = self.breeze(deaf)
        try:
            _, r = self.anchor(b)
            self.assertEqual((r["ok"], "speech recognition failed" in r["error"]), (False, True))
        finally:
            b.close()

    def test_the_host_hears_through_the_recogniser_untimed(self):
        from kakapo import asr

        path = os.path.join(self.ws, "a.wav")
        with mock.patch.object(asr, "transcribe", return_value={path: {"path": path, "text": "早上很安静。", "lang": "Chinese"}}) as t:
            self.assertEqual(design.hear(path), "早上很安静。")
        t.assert_called_once_with([path], timed=False)
        with mock.patch.object(asr, "transcribe", return_value={path: {"path": path, "error": "no audio"}}):
            with self.assertRaises(RuntimeError):
                design.hear(path)


SAID = mock.Mock(return_value="Designing a voice needs Breeze TTS 2, which is not set up here: ...")  # a steps.sentence


class NotHereTest(ThroughThePlugin):
    def test_no_plugin_for_the_step_fails_the_design_with_the_users_sentence(self):
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=None), why_not=mock.Mock(return_value="not installed"), sentence=SAID):
            b = self.breeze()
            with self.assertRaises(Unready) as cm:
                self.anchor(b)
            b.close()
        self.assertEqual(str(cm.exception), SAID.return_value)  # steps.sentence's, for the plugin chosen for the step
        self.assertEqual((self.calls(), self.heard), ([], []))

    def test_a_take_that_cannot_be_heard_for_want_of_a_recogniser_is_the_users_sentence(self):
        def unready(path):
            raise Unready("Recognising speech needs Qwen3-ASR, which is not set up here: ...")
        b = self.breeze(unready)
        try:
            with self.assertRaises(Unready) as cm:
                self.anchor(b)
        finally:
            b.close()
        self.assertEqual(str(cm.exception), "Recognising speech needs Qwen3-ASR, which is not set up here: ...")

    def test_design_all_reports_the_sentence_in_the_voices_place(self):
        """What the page shows for a voice that was not designed (server.run_design_job: its "error")."""
        from kakapo.tts.base import VoiceBank

        self.write_json("clone/bank/bank.json", {})
        spec = {"character": "老王", "description": "一位中年男性的声音。", "profile": {}, "lines": [], "lang": "zh", "moods": []}
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=None), why_not=mock.Mock(return_value="not installed"), sentence=SAID):
            out = design.design_all([spec], VoiceBank(), scorer=FakeScorer(), log=lambda m: None)
        self.assertEqual(out, [{"character": "老王", "error": SAID.return_value}])


class UnavailableTest(ThroughThePlugin):
    entry = "import sys\nsys.exit(3)\n"  # the plugin's adapter cannot be loaded here: its worker never gets ready

    def test_a_worker_that_cannot_start_is_the_users_sentence(self):
        b = self.breeze()
        try:
            with self.assertRaises(Unready) as cm:
                self.anchor(b)
            self.assertEqual(str(cm.exception), steps.sentence("design"))
            self.assertTrue(str(cm.exception).startswith("Designing a voice needs "), str(cm.exception))
            self.assertIn("whose worker could not start here", str(cm.exception))
            with self.assertRaises(Unready):  # a first take that is a clone (mood clips for a recorded voice) too
                b.take("A clip.", os.path.join(self.ws, "happy_0.wav"), instruct="Happy.", ref=os.path.join(self.ws, "rec.wav"), ref_text="Hello.", lang="en")
        finally:
            b.close()
        self.assertEqual(self.heard, [])


class SameVoiceTest(ThroughThePlugin):
    """design_voice through the plugin keeps and drops the same takes as through tests/test_design.py's stand-in Breeze
    (which answers with the words heard, as the worker that heard its own takes did), for the same words heard: the
    hearing check is on the host, with the same thresholds."""

    # what the recogniser heard, by take: wrong words in the first anchor (revised: CLEARER), a calm clip and a mood clip
    WRONG = {"anchor_0.wav": "something else entirely", "neutral_2.wav": "我把水壶放在了", "angry_1.wav": "你凭什么"}

    def heard_as(self, out, text):
        return self.WRONG.get(os.path.basename(out), text)

    def legacy_run(self, spec):
        outer = self

        class Legacy(FakeBreeze):
            def take(self, text, out, **kw):
                r = super().take(text, out, **kw)
                return {**r, "heard": outer.heard_as(out, text)}

        b = Legacy()
        with mock.patch.object(design, "pitch", return_value=150.0):
            return design.design_voice(spec, b, FakeScorer(), {}, os.path.join(self.ws, "legacy")), b

    def plugin_run(self, spec):
        asked = {}

        class Asked(design.Breeze):
            def take(self, text, out, **kw):
                asked[out] = text
                return super().take(text, out, **kw)

        b = Asked(hear_take=lambda out: self.heard_as(out, asked[out]))
        try:
            with mock.patch.object(design, "pitch", return_value=150.0):
                return design.design_voice(spec, b, FakeScorer(), {}, os.path.join(self.ws, "plugin"))
        finally:
            b.close()

    def test_the_same_takes_are_kept(self):
        spec = {"character": "老王", "description": "一位中年男性的声音。", "profile": {"gender": "男", "age": "中年"}, "lines": [], "lang": "zh",
                "moods": ["angry", "happy"]}
        os.makedirs(os.path.join(self.ws, "legacy"))
        os.makedirs(os.path.join(self.ws, "plugin"))
        a, fake = self.legacy_run(spec)
        b = self.plugin_run(spec)
        view = lambda m: (m["description"], m["flag"], m["moods"], [(os.path.basename(c["path"]), c["kind"], c["mood"]) for c in m["clips"]])  # noqa: E731
        self.assertEqual(view(b), view(a))
        self.assertEqual(a["description"], spec["description"] + " " + design.CLEARER["zh"])  # the wrong words were a failed check
        self.assertNotIn("neutral_2.wav", [os.path.basename(c["path"]) for c in a["clips"]])
        made = self.calls()
        self.assertEqual([c["instruct"] for c in made], [t["instruct"].strip() if t["instruct"] else None for t in fake.takes])
        self.assertEqual([c["text"] for c in made], [t["text"] for t in fake.takes])


# ----- a design that is stopped stops the worker's take

HOST = textwrap.dedent("""
    import os, sys, threading, time
    from pathlib import Path
    from unittest import mock
    from kakapo.casting import design
    from kakapo.runtime import registry as rg
    from kakapo.runtime.pool import Pool, slot_of
    from kakapo.services import steps

    ws, root = sys.argv[1], sys.argv[2]
    reg = rg.Registry(backend="mlx", bundled=root, installed=False)
    pool = Pool(lambda plugin: sys.executable, workspace=ws, env=lambda: dict(os.environ), make_room=False)
    steps.use(registry=reg, pool=pool)
    steps.installed = lambda p: True
    p = reg.get("breezeblue.breeze-tts2")

    def tell():
        while True:
            c = pool.clients.get(slot_of(p))
            if c is not None and c.proc is not None and c.loaded:
                print("worker", c.proc.pid, flush=True)
                return
            time.sleep(0.05)
    threading.Thread(target=tell, daemon=True).start()
    b = design.Breeze(hear_take=lambda path: "x")
    b.take("A long take that the stand-in makes slowly.", os.path.join(ws, "anchor_0.wav"), description="A man.", instruct=" Calm.", lang="en")
    print("finished", flush=True)
""")


class StopTest(WorkspaceCase):
    def test_a_design_process_that_is_terminated_ends_its_workers_take(self):
        root = Path(self.ws) / "bundled"
        standin_folder(root)
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT / "src"), str(ROOT)]), VS_STANDIN_DELAY="2", KAKAPO_BACKEND="mlx")
        host = subprocess.Popen([sys.executable, "-c", HOST, self.ws, str(root)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env)
        try:
            line = host.stdout.readline()
            while line and not line.startswith("worker "):  # the pool's own lines
                line = host.stdout.readline()
            self.assertTrue(line.startswith("worker "), line)
            pid = int(line.split()[1])
            time.sleep(0.5)  # the take is being made (about 20 s of it)
            os.kill(pid, 0)
            self.assertIsNone(host.poll())
            host.send_signal(signal.SIGTERM)  # as the studio stops a design job (server.run_design: p.terminate())
            host.wait(timeout=10)
            for _ in range(100):  # its stdin closed: the shim cancels the take and the worker exits
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.05)
            else:
                os.kill(pid, signal.SIGKILL)
                self.fail("the worker kept making its take after the design process ended")
            self.assertEqual([f for f in os.listdir(self.ws) if f.endswith(".wav")], [])  # nothing half-made is left
        finally:
            if host.poll() is None:
                host.kill()


# ----- the parity script: the plugin's takes, their samples and words, written under OUT


def parity_script():
    spec = importlib.util.spec_from_file_location("parity_design", ROOT / "scripts" / "parity" / "design.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ParityScriptTest(ThroughThePlugin):
    def run_script(self, args):
        pool = lambda workspace: Pool(lambda plugin: sys.executable, workspace=workspace, env=lambda: dict(os.environ), make_room=False)  # noqa: E731
        with mock.patch("kakapo.runtime.pool.Pool", side_effect=pool):
            return parity_script().main(args)

    def test_the_plugins_take_and_clip_are_written_with_their_samples_hash(self):
        out = Path(self.ws) / "parity"
        for lang, instruct in (("en", None), ("zh", design.DIRECTION["zh"]["sad"])):
            args = [str(out / lang), "--lang", lang, "--no-hear"] + (["--instruct", instruct] if instruct else [])
            self.assertEqual(self.run_script(args), 0)
            got = json.load(open(out / lang / "design.json", encoding="utf-8"))
            self.assertEqual(set(got["takes"]), {"anchor", "clone"})
            for name, take in got["takes"].items():
                self.assertTrue(take["ok"], take)
                self.assertEqual(take["sample_rate"], 24000)
                self.assertEqual(len(take["sha256"]), 64)
                self.assertTrue(take["path"].startswith(str(out / lang)))
            self.assertEqual(got["text"], design.ANCHOR_TEXT[lang])
        made = self.calls()
        self.assertEqual(len(made), 4)  # per language: the take, then the clip cloned from it
        self.assertEqual([c["ref_audio"] is None for c in made], [True, False, True, False])
        wavs = {str(p.relative_to(self.ws)).split(os.sep)[0] for p in Path(self.ws).rglob("*.wav")}
        self.assertEqual(wavs, {"parity"})  # everything under OUT

    def test_a_take_not_made_fails_and_no_plugin_is_its_own_status(self):
        out = Path(self.ws) / "parity"
        self.assertEqual(self.run_script([str(out / "a"), "--no-hear", "--text", "RUNAWAY " + design.ANCHOR_TEXT["en"]]), 1)
        self.assertEqual(json.load(open(out / "a" / "design.json", encoding="utf-8"))["takes"], {"anchor": {"ok": False, "runaway": True, "path": str(out / "a" / "plugin" / "anchor.wav")}})
        with mock.patch.multiple(steps, plugin=mock.Mock(return_value=None), why_not=mock.Mock(return_value="not installed")):
            self.assertEqual(self.run_script([str(out / "b"), "--no-hear"]), 2)
        self.assertFalse((out / "b" / "design.json").exists())
