"""Small fixtures shared by the tests: a temporary workspace and a synthetic voice bank (no audio, no models)."""
import json
import os
import tempfile
import unittest


def clip(cid, dur=7.0, own_sim=0.9, quality=2.0, emotion="neutral", **extra):
    return {"id": cid, "audio": f"/nowhere/{cid}.wav", "text": f"text of {cid}", "dur": dur, "own_sim": own_sim, "quality": quality, "emotion": emotion, **extra}


def speech_engine(case, version="2.0", start=False, log=None, **env):
    """The studio's speech engine (tts/engine.py) on the bundled speech plugins with stand-in models
    (tests/plugins_speech): no model is loaded or run. A line's text can ask for a failure ("fail..."), running out of
    memory once ("oom...") or a slow line ("slow...") (standin.act). log: a file each native request is appended to.
    env: the workers' extra environment. Closed when the test ends; start: the model's worker started now."""
    import shutil

    from kakapo.tts.engine import SpeechEngine
    from tests.plugins_speech.host import attach

    folder = tempfile.mkdtemp(prefix="vs-speech-")
    case.addCleanup(shutil.rmtree, folder, True)
    engine = SpeechEngine(idle_unload_s=0, version=version)
    case.addCleanup(engine.close)
    attach(engine, folder, log=log, **{"VS_STANDIN_OOM": os.path.join(folder, "oom.marker"), **env})
    if start:
        engine.start()
    return engine


class WorkspaceCase(unittest.TestCase):
    """Runs each test inside an empty temporary workspace (KAKAPO_WORKSPACE points at it)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = os.path.realpath(self._tmp.name)
        self._old_env = os.environ.get("KAKAPO_WORKSPACE")
        self._old_cwd = os.getcwd()
        os.environ["KAKAPO_WORKSPACE"] = self.ws

    def tearDown(self):
        os.chdir(self._old_cwd)
        if self._old_env is None:
            os.environ.pop("KAKAPO_WORKSPACE", None)
        else:
            os.environ["KAKAPO_WORKSPACE"] = self._old_env
        self._tmp.cleanup()

    def write_json(self, rel, obj):
        path = os.path.join(self.ws, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(obj, f, ensure_ascii=False)
        return path


def optional_worker_fixture(root):
    """Create just the metadata and entry path for model catalogue tests. No vendor code."""
    from pathlib import Path

    packages = Path(root).resolve() / "packages"
    plugin = packages / "kakapo-indextts"
    worker = plugin / "src/vs_indextts/speak_worker.py"
    worker.parent.mkdir(parents=True, exist_ok=True)
    worker.write_text('raise RuntimeError("Catalogue fixture only")\n')
    (plugin / "pyproject.toml").write_text('[project]\nname = "kakapo-indextts"\nversion = "0.0.0"\n')
    return str(packages)
