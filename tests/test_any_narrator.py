"""Any installed speak/1 plugin narrates a chapter, and the page's controls follow its manifest's facts, never its name.

A made-up plugin (the plugin template's worker under another id, its own manifest) is added to a temporary workspace
the way `kakapo plugins add` leaves one (work/plugins/<id>/, its environment under work/envs/): it is offered under
Models, becomes the chapter's speech model, makes lines through the page's own routes (/api/tts, /api/tts_many) in its
worker, and /api/info reports the facts its manifest declares. Nothing under src/ names it. Also: the facts of a
words-directed and a clips-directed made-up plugin, a model whose worker cannot start (one plain sentence: lines are
made only by plugins), `auto = false`, and an unknown [[op]] key (the host's manifest rules and the kit's agree).
No model is loaded or run: the template's worker writes a tone.
"""
import json
import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

import pytest

from kakapo import config, director
from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg
from kakapo.runtime import select
from kakapo.services import speak
from kakapo.tts.engine import SpeechEngine
from tests.helpers import WorkspaceCase, clip

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "sdk" / "template"
PID, NAME = "acme.narrator", "Acme Narrator"

try:
    import fastapi  # noqa: F401
    import httpx  # noqa: F401

    HAVE_WEB = True
except ImportError:
    HAVE_WEB = False

HEAD = """[plugin]
id = "{pid}"
name = "{name}"
version = "1.0.0"
protocol = 1
code_licence = "Apache-2.0"

[about]
en = "A made-up speech model for a test."
zh = "测试用的虚构语音模型。"

[licence]
weights = "none"
commercial_use = "yes"
outputs = "unrestricted"
verified = false

[[variant]]
name = "cpu"
backend = "cpu"
python = "3.13"
lock = "locks/cpu-py313.txt"
entry = "worker.py"
memory_gb = 2.5
"""

# directed in words, with takes, two sounds and their labels, three clips per line, a Batch, and a note at its words
WORDS = HEAD + """
[[op]]
contract = "speak/1"
languages = ["en", "zh"]
sample_rate = 16000
batch = {max = 4, coupled = true}
[op.voice]
modes = ["clone"]
refs = {min = 1, max = 3, needs_text = false}
[op.direction]
style_text = "native"
mood = "emulated"
exemplar = "none"
strength = "emulated"
takes = "native"
[op.direction.events]
support = "native"
vocab = ["sigh", "laughing"]
labels = {sigh = "breathes out", laughing = "laughs"}
[op.options]
batch = {type = "integer", default = 2, enum = [1, 2, 4]}
[op.notes]
style_text = {en = "Words work <b>well</b> here.", zh = "提示词在这里<b>很好</b>。"}
"""

# directed by clips: a second mood, a delivery clip, speed, hold and a pitch target; one clip; no takes, no sounds
CLIPS = HEAD + """
[[op]]
contract = "speak/1"
languages = ["en"]
sample_rate = 16000
batch = 1
[op.voice]
modes = ["clone"]
refs = {min = 1, max = 1}
[op.direction]
style_text = "none"
mood = "native"
exemplar = "native"
strength = "native"
takes = "none"
events = "none"
[op.x]
speed = {type = "number", default = 1.0}
hold = {type = "number", default = 1.0}
target = {type = "object"}
"""


def add_plugin(ws, text, pid=PID, name=NAME, env=True):
    """The plugin folder as `kakapo plugins add` leaves it, with the template's worker; env: its environment made
    (a python that runs this interpreter), as set-up leaves it."""
    d = Path(ws) / "work" / "plugins" / pid
    d.mkdir(parents=True)
    (d / "plugin.toml").write_text(text.replace("{pid}", pid).replace("{name}", name), encoding="utf-8")
    shutil.copy(TEMPLATE / "_vs_worker.py", d / "_vs_worker.py")
    shutil.copytree(TEMPLATE / "locks", d / "locks")
    (d / "worker.py").write_text((TEMPLATE / "worker.py").read_text(encoding="utf-8").replace("example.tone@1.0.0", f"{pid}@1.0.0"), encoding="utf-8")
    if env:
        e = Path(ws) / "work" / "envs" / f"{pid}-cpu"
        (e / "bin").mkdir(parents=True)
        py = e / "bin" / "python"
        py.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        py.chmod(0o755)
        (e / ".kakapo-complete").write_text("")
    return d


class FactsTest(WorkspaceCase):
    """What services/speak.facts reads from a manifest: the page's and the server's whole view of a speech model."""

    def facts(self, text):
        add_plugin(self.ws, text, env=False)
        p = speak.find(rg.load(workspace=self.ws), PID)
        self.assertTrue(speak.narrates(p))
        return speak.facts(p)

    def test_a_words_directed_plugin(self):
        f = self.facts(WORDS)
        self.assertEqual({k: f[k] for k in ("name", "words", "takes", "mix", "delivery", "speed", "pitch", "volume", "hold", "refs", "memory_gb")},
                         {"name": NAME, "words": True, "takes": True, "mix": False, "delivery": False, "speed": False, "pitch": False, "volume": True,
                          "hold": False, "refs": 3, "memory_gb": 2.5})
        self.assertEqual((f["sounds"], f["sound_labels"]["sigh"], f["batch"]), (["sigh", "laughing"], "breathes out", {"default": 2, "choices": [1, 2, 4]}))
        self.assertEqual(f["notes"]["style_text"]["zh"], "提示词在这里<b>很好</b>。")
        self.assertEqual(director.sounds_for(f["sounds"]), ["laughing", "sigh"])  # the director's markers it has, in their order

    def test_a_clips_directed_plugin(self):
        f = self.facts(CLIPS)
        self.assertEqual({k: f[k] for k in ("words", "takes", "mix", "delivery", "speed", "pitch", "hold", "refs", "batch", "sounds", "notes")},
                         {"words": False, "takes": False, "mix": True, "delivery": True, "speed": True, "pitch": True, "hold": True, "refs": 1,
                          "batch": None, "sounds": [], "notes": {}})

    @pytest.mark.usefixtures("optional_speech_catalogue")
    def test_the_bundled_models_keep_what_the_page_did_by_name(self):
        """VoxCPM2 and Drama 3 were `vox()`, IndexTTS was not: their manifests give the same answers."""
        reg = rg.load(backend="mlx", installed=False)
        got = {v: speak.facts_of(v, reg) for v in ("voxcpm2", "drama3", "2.0")}
        for v in ("voxcpm2", "drama3"):
            self.assertEqual([got[v][k] for k in ("words", "takes", "mix", "delivery", "speed", "pitch", "hold")], [True, True, False, False, False, False, False], v)
        self.assertEqual([got["2.0"][k] for k in ("words", "takes", "mix", "delivery", "speed", "pitch", "hold", "sounds")],
                         [False, False, True, True, True, True, True, []])
        self.assertEqual([got[v]["refs"] > 1 for v in ("voxcpm2", "drama3", "2.0")], [False, True, False])  # the Clips setting: Drama 3's
        self.assertEqual([got[v]["batch"] is not None for v in ("voxcpm2", "drama3", "2.0")], [False, True, False])  # Batch: Drama 3's
        self.assertEqual([sorted(got[v]["notes"]) for v in ("voxcpm2", "drama3", "2.0")], [["mood", "style_text"], ["batch", "refs", "style_text"], []])
        self.assertIn("whisper throughout", got["drama3"]["notes"]["style_text"]["en"])
        self.assertIn("全句耳语", got["drama3"]["notes"]["style_text"]["zh"])
        sys.path.insert(0, str(ROOT / "src" / "kakapo" / "plugins" / "fishaudio.drama3"))
        import drama3_text  # the plugin's own text rules

        self.assertEqual(got["drama3"]["sound_labels"], drama3_text.POINT_TAGS)  # the manifest's copy of the point tags
        self.assertEqual(got["voxcpm2"]["sound_labels"], {})

    def test_auto_false_is_never_chosen_unless_named_nor_offered_as_the_narrator(self):
        add_plugin(self.ws, WORDS, env=False)
        add_plugin(self.ws, WORDS.replace('takes = "native"', 'takes = "native"').replace("[op.voice]", "auto = false\n[op.voice]"), pid="acme.designer", name="Acme Designer")
        reg = rg.load(workspace=self.ws, backend="cpu", bundled=False)
        both = reg.serving("speak")
        self.assertEqual({p.id for p in both}, {PID, "acme.designer"})
        designer = reg.get("acme.designer")
        self.assertFalse(designer.op("speak").auto)
        pick = lambda plugins, **k: select.choose("speak", (), plugins, "personal", "cpu", None, None, (), **k)  # noqa: E731
        self.assertIsNone(pick([designer]).plugin)  # alone, still not chosen automatically
        self.assertEqual(pick([designer], preferred="acme.designer").plugin.id, "acme.designer")  # named: used
        self.assertEqual(pick(both).plugin.id, PID)
        self.assertEqual([p.id for p in speak.narrators(reg)], [PID])
        bundled = rg.load(backend="mlx", installed=False)
        self.assertFalse(bundled.get("breezeblue.breeze-tts2").op("speak").auto)  # Breeze TTS 2 keeps to its designed voices
        self.assertNotIn("breezeblue.breeze-tts2", [p.id for p in speak.narrators(bundled)])

    def test_a_model_whose_worker_cannot_start_says_so(self):
        """Its worker cannot start (no environment here): the user is told in one sentence, and is told again for the
        next line until the plugin is set up again or another model is chosen."""
        add_plugin(self.ws, WORDS, env=False)
        self.write_json("clone/bank/bank.json", {"W": [clip("w1")]})
        e = SpeechEngine(idle_unload_s=0, version=PID)
        self.addCleanup(e.close)
        for _ in range(2):
            with self.assertRaises(ValueError) as said:
                e.synth("Hello.", "W")
            self.assertEqual(str(said.exception), f"{NAME} could not start here: choose another speech model under Models")
        self.assertEqual(e.status()["loads"], 0)

    @pytest.mark.usefixtures("optional_speech_catalogue")
    def test_the_last_choice_is_kept_while_the_plugin_is_there(self):
        from kakapo.runtime import setup

        add_plugin(self.ws, WORDS, env=False)
        with mock.patch.dict(os.environ, {"KAKAPO_SPEECH": PID}):
            self.assertEqual(config.speech_model(), PID)
        shutil.rmtree(Path(self.ws) / "work" / "plugins" / PID)
        indextts_ready = lambda p, ws=None: {"ready": p.id == "indexteam.indextts2"}
        with mock.patch.dict(os.environ, {"KAKAPO_SPEECH": PID}), mock.patch.object(setup, "state", indextts_ready):
            self.assertEqual(config.speech_model(), "2.0")  # gone: the first one set up


class UnknownKeysTest(unittest.TestCase):
    """A key of [[op]] nothing reads is a mistake: the host's manifest rules and the kit's say so alike."""

    def test_a_typo_is_a_problem_for_both(self):
        import importlib
        import tempfile

        from kakapo.runtime.manifest import tomllib

        if str(ROOT / "sdk" / "conformance") not in sys.path:
            sys.path.insert(0, str(ROOT / "sdk" / "conformance"))
        kit = importlib.import_module("vs_conformance.kit")
        text = HEAD.replace("{pid}", PID).replace("{name}", NAME) + '\n[[op]]\ncontract = "transcribe/1"\nlanguages = ["en"]\nuntimmed = true\n'
        with self.assertRaises(mf.ManifestError) as said:
            mf.parse(tomllib.loads(text), "plugin.toml")
        self.assertIn("untimmed is not a key of [[op]]", str(said.exception))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        (d / "plugin.toml").write_text(text)
        _, errs = kit.read_manifest(d)
        self.assertTrue(any("[[op]] 'transcribe/1' untimmed is not a key of [[op]]" in e for e in errs), errs)
        self.assertEqual(kit.rules.OP_KEYS, mf.OP_KEYS)  # the kit's list is the host's: one file of rules, copied

    def test_every_bundled_manifest_keeps_to_the_keys(self):
        from kakapo.runtime.manifest import tomllib

        for f in sorted((ROOT / "src" / "kakapo" / "plugins").glob("*/plugin.toml")):
            for o in tomllib.loads(f.read_text(encoding="utf-8")).get("op", []):
                self.assertEqual([k for k in o if k not in mf.OP_KEYS], [], f)


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class StudioNarratorTest(WorkspaceCase):
    """The made-up plugin through the studio's routes, as the page uses them."""

    def setUp(self):
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        super().setUp()
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "W": [clip("w1"), clip("w2"), clip("w3")]})
        add_plugin(self.ws, WORDS)
        self.engine = SpeechEngine(idle_unload_s=0, version="2.0")
        self.addCleanup(self.engine.close)
        no_llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        no_llm.start()
        self.addCleanup(no_llm.stop)
        self.client = TestClient(server.create_app(self.engine, line_checker=None))
        self.addCleanup(self.client.close)

    def test_it_is_chosen_under_models_and_makes_the_lines(self):
        m = self.client.get("/api/models").json()
        self.assertIn({"id": PID, "label": NAME, "available": True}, m["speech"]["options"])
        self.assertEqual(self.client.post("/api/model", json={"speech": PID}).json()["speech"]["current"], PID)
        info = self.client.get("/api/info").json()
        self.assertEqual((info["engine"], info["version"], info["speech"]), (NAME, "", PID))
        f = info["facts"]
        self.assertEqual((f["plugin"], f["words"], f["takes"], f["refs"], f["memory_gb"]), (PID, True, True, 3, 2.5))
        self.assertEqual((info["controls"], info["sounds"], info["sound_labels"]["sigh"]),
                         ({"speed": False, "pitch": False, "hold": False}, ["laughing", "sigh"], "breathes out"))
        self.assertEqual((info["batch"], info["batch_default"], info["batches"]), (2, 2, [1, 2, 4]))  # its own Batch choices

        one = self.client.post("/api/tts", json={"text": "Good morning.", "voice": "W", "words": "softly", "sound": "sigh"})
        self.assertEqual(one.status_code, 200, one.text)
        r = one.json()
        self.assertTrue(os.path.basename(r["path"]).startswith("sp_"), r["path"])  # made through SpeakService (the plugin's worker)
        record = json.loads(Path(self.ws, r["path"][:-4] + ".json").read_text())
        self.assertEqual((record["plugin"], record["item"]["direction"]["style_text"], record["item"]["direction"]["events"]),
                         (PID, "softly", [{"kind": "sigh", "at": "start"}]))
        self.assertTrue(r["composed"]["words"].endswith("softly"))  # the words shown, with the studio's degree (tts/degree.py)
        again = self.client.post("/api/tts", json={"text": "Good morning.", "voice": "W", "words": "softly", "sound": "sigh", "take": 1}).json()
        self.assertNotEqual(again["path"], r["path"])  # takes: Regenerate is another take
        many = self.client.post("/api/tts_many", json={"lines": [{"text": "One.", "voice": "W"}, {"text": "Two.", "voice": "NARRATOR"}]})
        self.assertEqual(many.status_code, 200, many.text)
        self.assertTrue(all(os.path.basename(x["path"]).startswith("sp_") for x in many.json()["lines"]))
        d = self.client.post("/api/direct", json={"lines": [{"label": "W", "voice": "W", "text": "Go."}], "nums": [1], "mode": "clips"})
        self.assertEqual(d.status_code, 400)  # directed in words, as its manifest says

    def test_nothing_in_the_studio_names_it(self):
        hits = [str(p) for p in (ROOT / "src").rglob("*") if p.is_file() and p.suffix in (".py", ".html", ".toml", ".js", ".json")
                and (PID in p.read_text(encoding="utf-8", errors="ignore") or NAME in p.read_text(encoding="utf-8", errors="ignore"))]
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
