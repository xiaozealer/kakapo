"""The chapter's line Edit through the dots.tts.edit plugin's worker (services/edit.py), with the plugin's own worker.py
and a stand-in model (tests/edit_standin.py): no model is loaded or run.

- /api/edit runs edit_speech/1 on the pool the studio's plan jobs use, in the speech engine's GPU lane;
- a chapter edit and a project's Change the Words step are made by one worker;
- Stop reaches the worker, which keeps its model loaded;
- a plugin that is not installed, or whose worker does not start, gives the page the sentences it always gave;
- both variants: the mlx one takes the voice's clips, the cuda one does not, and each is cached apart; the worker picks
  its backend by variant;
- the plugin folder stands alone: nothing in it imports the studio.
"""
import importlib.util
import json
import os
import re
import sys
import tempfile
import threading
import time
import types
import unittest
import wave
from pathlib import Path
from unittest import mock

from kakapo.services import edit as service
from tests import edit_standin
from tests.helpers import WorkspaceCase, clip, speech_engine
from tests.plugins_speech import host as speech_host

ROOT = Path(__file__).resolve().parent.parent
FOLDER = ROOT / "src" / "kakapo" / "plugins" / "dots.tts-edit"
HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
EN = "To be or not to be, that is the question."


def write_wav(path, secs=1.0, sr=16000):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"\x00\x00" * int(secs * sr))
    return path


class Case(WorkspaceCase):
    variant = "mlx"

    def setUp(self):
        super().setUp()
        self.folder = tempfile.mkdtemp(dir=self.ws)
        self.log = os.path.join(self.folder, "asked.jsonl")
        self.reg = edit_standin.registry(self.folder, self.variant)
        self.plugin = self.reg.get("dots.tts-edit")
        self.src = write_wav(os.path.join(self.ws, "studio/cache/take.wav"))

    def pool(self, **kw):
        p = edit_standin.make_pool(self.ws, self.folder, variant=self.variant, log=self.log, **kw)
        self.addCleanup(p.stop_all)
        return p

    def editor(self, pool=None, **kw):
        kw.setdefault("installed", lambda p: True)
        return service.EditService(self.ws, pool=pool or self.pool(), registry=self.reg, idle_unload_s=0, **kw)

    def asked(self):
        return [json.loads(x) for x in open(self.log, encoding="utf-8")] if os.path.exists(self.log) else []

    def passes(self):
        return [x["req"] for x in self.asked() if "req" in x]


class ThroughThePoolTest(Case):
    def test_an_edit_is_one_edit_speech_run_of_the_plugins_worker(self):
        pool = self.pool()
        ed = self.editor(pool)
        self.assertIs(ed.plugin(), self.reg.get("dots.tts-edit"))  # found by what its manifest serves and takes
        with mock.patch.object(pool, "run", wraps=pool.run) as run:
            r = ed.edit(self.src, EN, [{"kind": "replace", "start": 32, "end": 40, "text": "answer"}], opts={"num_steps": 8, "seed": 5}, job="j")
        (plugin, op, items), kw = run.call_args
        self.assertEqual((plugin.id, op, len(items)), ("dots.tts-edit", "edit_speech/1", 1))
        item = items[0]
        self.assertEqual({k: item[k] for k in ("audio", "text", "edits", "seed", "out")},
                         {"audio": self.src, "text": EN, "edits": [{"kind": "replace", "start": 32, "end": 40, "text": "answer"}], "seed": 5, "out": r["path"]})
        self.assertEqual(kw["options"], {"num_steps": 8, "guidance_scale": 1.0, "speaker_scale": 1.5, "use_xvector": True, "ode_method": "euler"})
        self.assertEqual(kw["job"], "j")
        # the model is given what the page was shown: the instruction speech_edit compiles, with the page's settings
        (req,) = self.passes()
        self.assertEqual(req["instruction"], r["instruction"])
        self.assertEqual({k: req[k] for k in ("num_steps", "seed", "use_xvector", "source_text")}, {"num_steps": 8, "seed": 5, "use_xvector": True, "source_text": EN})
        self.assertEqual((r["target_text"], r["use_xvector"], r["cached"]), ("To be or not to be, that is the answer.", True, False))
        self.assertEqual(pool.stats(plugin)["runs"], 1)
        self.assertTrue(ed.edit(self.src, EN, [{"kind": "replace", "start": 32, "end": 40, "text": "answer"}], opts={"num_steps": 8, "seed": 5})["cached"])
        self.assertEqual(pool.stats(plugin)["runs"], 1)  # from the edit cache, as before

    def test_instructions_written_by_hand_and_clean_up_go_as_the_runs_options(self):
        pool = self.pool()
        ed = self.editor(pool)
        with mock.patch.object(pool, "run", wraps=pool.run) as run:
            r = ed.edit(self.src, "你好，我是阿明。", [], instructions=['  你好，我是<sub targ="小明">阿明</sub>。', '<emo type="sad" level="1">你好，我是小明。</emo>'])
            self.assertEqual(run.call_args.kwargs["options"]["instructions"], ['你好，我是<sub targ="小明">阿明</sub>。', '<emo type="sad" level="1">你好，我是小明。</emo>'])
            ed.edit(self.src, EN, [], enhance=True)
            self.assertTrue(run.call_args.kwargs["options"]["enhance"])
        self.assertEqual(r["target_text"], "你好，我是小明。")
        self.assertEqual([p["instruction"] for p in self.passes()],
                         ['你好，我是<sub targ="小明">阿明</sub>。', '<emo type="sad" level="1">你好，我是小明。</emo>', f"<enhance>{EN}</enhance>"])


    def test_what_the_host_sends_and_the_worker_answers_is_valid_edit_speech(self):
        """Clean-up only sends an item with no edits (so may an instruction written by hand); the result carries
        lowering: both as edit_speech_1.json says."""
        sys.path.insert(0, str(ROOT / "sdk" / "conformance"))
        self.addCleanup(sys.path.remove, str(ROOT / "sdk" / "conformance"))
        schema = importlib.import_module("vs_conformance.schema")
        pool, seen = self.pool(), []
        ed, real = self.editor(pool), pool.run

        def run(plugin, op, items, **kw):
            got = real(plugin, op, items, **kw)
            seen.append((items[0], got["items"][0]))
            return got

        with mock.patch.object(pool, "run", side_effect=run):
            ed.edit(self.src, EN, [], enhance=True)
            ed.edit(self.src, "你好，我是阿明。", [], instructions=['你好，我是<sub targ="小明">阿明</sub>。'])
            ed.edit(self.src, EN, [{"kind": "replace", "start": 32, "end": 40, "text": "answer"}])
        s = schema.op_schema("edit_speech/1")
        self.assertEqual(seen[0][0]["edits"], [])  # clean-up only: nothing for an edit to name
        for item, res in seen:
            self.assertEqual(schema.validate(item, s, "#/$defs/item"), [])
            self.assertEqual(schema.validate(res, s, "#/$defs/result"), [])
            self.assertTrue(res["ok"] and "native" in res["lowering"])


class OneWorkerTest(Case):
    def test_a_chapter_edit_and_a_projects_step_share_one_worker(self):
        from kakapo.project.artifacts import ArtifactStore
        from kakapo.project.store import ProjectStore
        from kakapo.runtime.executor import Executor

        lane = threading.Lock()
        pool = self.pool(gpu_lock=lane)
        artifacts = ArtifactStore(self.ws)
        store = ProjectStore(self.ws, artifacts)
        ex = Executor(self.ws, self.reg, pool, artifacts, store, budget=lambda: 64.0, installed=lambda: {"dots.tts-edit"},
                      platform=edit_standin.PLATFORM[self.variant])
        p = store.create("Talk")
        key = artifacts.put(write_wav(os.path.join(self.ws, "talk.wav"), secs=2.0), name="talk.wav")
        _, t = store.add_track(p.id, "Talk", "dialogue")
        _, c = store.add_clip(p.id, t.id, [key], name="talk", start_s=0.0, payload={"text": "part 1 part 2"})
        st = ex.wait(ex.start(p.id, [{"op": "edit_speech/1", "clip": c.id, "args": {"words": "part 1 part two"}}]), 60)
        self.assertEqual(st["state"], "done", st)
        self.assertEqual(st["steps"][0]["plugin"]["id"], "dots.tts-edit")
        self.assertEqual(store.load(p.id).clip(c.id).payload["said"], {store.load(p.id).clip(c.id).take: "part 1 part two"})
        timeline = self.passes()[-1]
        self.assertEqual(timeline["instruction"], 'part 1 part <sub targ="two">2</sub>')  # the worker lowered the step's edits itself

        ed = self.editor(pool)
        ed.edit(self.src, EN, [{"kind": "emotion", "start": 0, "end": 2, "type": "sad"}])
        self.assertEqual(list(pool.clients), ["dots.tts-edit/" + self.variant])  # one worker
        st = pool.stats(self.plugin)
        self.assertEqual((st["loads"], st["runs"]), (1, 2))
        self.assertEqual(len([x for x in self.asked() if "load" in x]), 1)


class StopTest(Case):
    def test_stop_reaches_the_worker_and_the_model_stays_loaded(self):
        pool = self.pool()
        ed = self.editor(pool)
        out = {}

        def run():
            try:
                ed.edit(self.src, "slow line.", [{"kind": "emotion", "start": 0, "end": 4, "type": "sad"}], job="j1")
            except service.Cancelled as e:
                out["e"] = e

        self.assertFalse(ed.cancel())  # nothing to stop
        t = threading.Thread(target=run)
        t0 = time.time()
        t.start()
        # Loading also reports positive progress. Only an edit pass has an item index.
        for _ in range(200):
            progress = ed.progress
            if progress and progress.get("item") == 0 and progress["frac"] > 0:
                break
            time.sleep(0.02)
        else:
            self.fail("The worker never reported progress on the first edit")
        self.assertEqual(progress["job"], "j1")
        self.assertTrue(ed.cancel())
        t.join(10)
        self.assertIn("e", out)
        self.assertLess(time.time() - t0, 2.9)  # stopped in mid-pass, not run to its end
        self.assertEqual((pool.stats(self.plugin)["cancelled"], ed.status()["cancelled"]), (1, 1))
        self.assertTrue(ed.loaded)
        self.assertEqual(ed.edit(self.src, EN, [{"kind": "emotion", "start": 0, "end": 2, "type": "sad"}])["cached"], False)  # it keeps serving
        self.assertEqual(pool.stats(self.plugin)["loads"], 1)


class NotThereTest(Case):
    def test_a_plugin_that_is_not_installed_says_the_sentence_it_always_did(self):
        ed = self.editor(installed=lambda p: False)
        self.assertFalse(ed.available)
        with self.assertRaises(service.NotInstalled) as cm:
            ed.edit(self.src, EN, [{"kind": "emotion", "start": 0, "end": 2, "type": "sad"}])
        self.assertEqual(str(cm.exception), "the editing model (dots.tts.edit) is not installed: set KAKAPO_DOTS_PYTHON")
        from kakapo.runtime import registry as rg

        empty = service.EditService(self.ws, pool=self.pool(), registry=rg.load(backend="mlx", bundled=Path(self.folder) / "none", installed=False))
        self.assertIsNone(empty.plugin())
        self.assertFalse(empty.available)

    def test_an_environment_that_is_missing_says_it_too(self):
        from kakapo.runtime.pool import EnvironmentMissing, Pool

        def missing(plugin):
            raise EnvironmentMissing("The environment of dots.tts.edit is not set up yet.")

        pool = Pool(missing, workspace=self.ws, make_room=False)
        with self.assertRaises(service.NotInstalled):
            self.editor(pool).edit(self.src, EN, [{"kind": "emotion", "start": 0, "end": 2, "type": "sad"}])

    def test_a_worker_that_does_not_start_or_load_gives_the_start_failed_sentence(self):
        for env in ({"VS_STANDIN_LOAD_FAIL": "1"}, {}):
            with self.subTest(env=env), mock.patch.dict(os.environ, env):
                if not env:  # a worker that exits at once
                    (Path(self.folder) / "dots.tts-edit" / "worker.py").write_text("raise SystemExit(3)\n")
                pool = self.pool()
                with self.assertRaises(RuntimeError) as cm:
                    self.editor(pool).edit(self.src, EN, [{"kind": "emotion", "start": 0, "end": 2, "type": "sad"}])
                self.assertEqual(str(cm.exception), f"the editing model did not start, see {pool.log_path}")

    def test_a_failed_edit_says_why(self):
        with self.assertRaises(RuntimeError) as cm:
            self.editor().edit(self.src, "fail now.", [{"kind": "emotion", "start": 0, "end": 4, "type": "sad"}])
        self.assertEqual(str(cm.exception), "RuntimeError: the fake model failed")


class VariantTest(Case):
    def test_the_mlx_variant_takes_the_voices_clips(self):
        clips = [write_wav(os.path.join(self.ws, f"c{k}.wav")) for k in range(2)]
        ed = self.editor()
        self.assertTrue(ed.takes("speaker_audio"))
        ed.edit(self.src, EN, [{"kind": "emotion", "start": 0, "end": 2, "type": "sad"}], speaker_audio=clips)
        self.assertEqual(self.passes()[0]["speaker_audio"], sorted(clips))
        self.assertEqual(self.asked()[0]["variant"], "mlx")


class CudaVariantTest(Case):
    variant = "cuda"

    def test_the_cuda_variant_runs_without_the_voices_clips_and_is_cached_apart(self):
        clips = [write_wav(os.path.join(self.ws, "c0.wav"))]
        ed = self.editor()
        self.assertEqual(ed.plugin().variant.name, "cuda")
        self.assertFalse(ed.takes("speaker_audio"))  # the makers' runtime has no such input: the manifest says so
        ops = [{"kind": "emotion", "start": 0, "end": 2, "type": "sad"}]
        r = ed.edit(self.src, EN, ops, speaker_audio=clips)
        self.assertNotIn("speaker_audio", self.passes()[0])
        self.assertEqual(self.asked()[0]["variant"], "cuda")
        mlx_reg = edit_standin.registry(tempfile.mkdtemp(dir=self.ws), "mlx")
        mlx = service.EditService(self.ws, pool=self.pool(), registry=mlx_reg, installed=lambda p: True)
        with mock.patch.object(mlx, "_run", side_effect=RuntimeError("stop here")), mock.patch.object(mlx, "takes", return_value=False):
            with self.assertRaises(RuntimeError):
                mlx.edit(self.src, EN, ops)
            self.assertNotEqual(mlx._run.call_args.args[1]["out"], r["path"])  # another backend draws other noise: another take


class BackendChoiceTest(unittest.TestCase):
    """worker.py loads the model of its variant: mlx_backend.MlxEditor with the main weights, else torch_backend's."""

    def worker(self, variant):
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        spec = importlib.util.spec_from_file_location("dots_edit_worker_under_test", FOLDER / "worker.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        w = mod.DotsEdit()
        w.variant = variant
        return w

    def test_each_variant_loads_its_own_backend(self):
        made = []

        class Editor:
            settings = {"backend": "x"}

            def __init__(self, *a):
                made.append(a)

        fakes = {"mlx_backend": types.SimpleNamespace(MlxEditor=lambda w: made.append(("mlx", w)) or Editor()),
                 "torch_backend": types.SimpleNamespace(TorchEditor=lambda: made.append(("torch",)) or Editor())}
        with mock.patch.dict(sys.modules, fakes):
            self.assertEqual(self.worker("mlx").load_model({"main": "/w/dots_edit"}), {"backend": "x"})
            self.worker("cuda").load_model({"main": "/hf/cache"})
        self.assertEqual([m for m in made if m], [("mlx", "/w/dots_edit"), ("torch",)])

    def test_the_backends_and_the_worker_compile(self):
        import py_compile

        with tempfile.TemporaryDirectory() as d:
            for name in ("worker.py", "lowering.py", "mlx_backend.py", "torch_backend.py"):
                py_compile.compile(str(FOLDER / name), doraise=True, cfile=os.path.join(d, "x.pyc"))


class StandsAloneTest(unittest.TestCase):
    def test_nothing_in_the_plugin_folder_imports_the_studio(self):
        offenders = []
        for path in FOLDER.rglob("*.py"):
            for line in path.read_text(encoding="utf-8").splitlines():
                if re.match(r"\s*(import|from)\s+kakapo\b", line) or "kakapo." in line and re.search(r"\b(import|-m)\b", line):
                    offenders.append(f"{path.relative_to(FOLDER)}: {line.strip()}")
        self.assertEqual(offenders, [])

    def test_the_host_has_no_editing_worker_of_its_own(self):
        retired = ROOT / "src" / "kakapo" / "edit"
        # Switching branches can leave ignored bytecode from the former package.
        self.assertEqual([p for p in retired.rglob("*") if p.is_file() and "__pycache__" not in p.parts], [])


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class StudioTest(Case):
    """The studio's own editor (create_app with no editor given): its plan jobs' pool, the speech engine's lane."""

    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.services.speak import SpeakService
        from kakapo.studio import server

        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": [clip("m1")]})
        self.engine = speech_engine(self)
        speech_host.registry(self.folder)  # the speech plugins (stand-ins) beside the editing one, on the same pool
        self.reg = edit_standin.registry(self.folder, self.variant)
        self.shared = self.pool(gpu_lock=self.engine.lock)
        self.engine._speech = SpeakService(self.engine, registry=self.reg, pool=self.shared)
        for p in (mock.patch("kakapo.runtime.registry.load", return_value=self.reg),
                  mock.patch.object(service.EditService, "installed", lambda self, p: True),
                  mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())):
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(server.create_app(self.engine))
        self.addCleanup(self.client.close)

    def take(self, text="你好，我是阿明。"):
        return self.client.post("/api/tts", json={"text": text, "voice": "阿明"}).json()

    def test_the_line_editor_runs_on_the_plan_jobs_pool_in_the_speech_lane(self):
        self.assertTrue(self.client.get("/api/edit/info").json()["available"])
        take = self.take()
        lane = []
        run = self.shared.run
        self.shared.run = lambda *a, **kw: lane.append(self.engine.lock.locked()) or run(*a, **kw)
        r = self.client.post("/api/edit", json={"path": take["path"], "text": "你好，我是阿明。", "ops": [{"kind": "replace", "start": 5, "end": 7, "text": "小明"}]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["target_text"], "你好，我是小明。")
        self.assertEqual(list(self.shared.clients), ["indexteam.indextts2/mlx", "dots.tts-edit/mlx"])  # the line's speech model and the editor: one pool
        self.assertEqual(lane, [False])  # the lane is taken by the pool itself, the speech engine's lock
        self.assertEqual(self.client.get("/api/progress").json()["edit"]["edits"], 1)
        self.client.post("/api/unload")
        self.assertFalse(self.shared.clients["dots.tts-edit/mlx"].loaded)

    def test_the_page_gets_the_sentences_it_always_did(self):
        take = self.take()
        body = {"path": take["path"], "text": "你好，我是阿明。", "ops": [{"kind": "emotion", "start": 0, "end": 2, "type": "sad"}]}
        with mock.patch.object(service.EditService, "installed", lambda self, p: False):
            r = self.client.post("/api/edit", json=body)
        self.assertEqual((r.status_code, r.json()["detail"]), (400, "the editing model (dots.tts.edit) is not installed: set KAKAPO_DOTS_PYTHON"))
        with mock.patch.dict(os.environ, {"VS_STANDIN_LOAD_FAIL": "1"}):
            r = self.client.post("/api/edit", json=body)
        self.assertEqual((r.status_code, r.json()["detail"]), (500, f"editing failed: the editing model did not start, see {self.shared.log_path}"))

    def test_stop_on_the_page_stops_the_edit(self):
        take = self.take("slow line.")
        out = {}
        t = threading.Thread(target=lambda: out.update(r=self.client.post("/api/edit", json={"path": take["path"], "text": "slow line.", "job": "j1",
                                                                                             "ops": [{"kind": "emotion", "start": 0, "end": 4, "type": "sad"}]})))
        t.start()
        for _ in range(200):
            p = self.client.get("/api/progress").json()["progress"]
            if p and p["job"] == "j1" and p["frac"] > 0:
                break
            time.sleep(0.02)
        self.assertEqual(p["job"], "j1")
        self.assertTrue(self.client.post("/api/cancel").json()["cancelled"])
        t.join(10)
        self.assertEqual(out["r"].status_code, 409)
        self.assertEqual(self.shared.stats(self.plugin)["cancelled"], 1)


if __name__ == "__main__":
    unittest.main()
