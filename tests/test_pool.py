"""The worker pool (runtime/pool.py) against the stand-in plugins of tests/plugins: one worker per plugin variant, the
memory resident it registers, the one GPU lane, settings remembered, and an environment that is not set up."""
import os
import shutil
import sys
import threading
import time
from pathlib import Path
from unittest import mock

from kakapo import memory
from kakapo.runtime import protocol, registry
from kakapo.runtime.pool import EnvironmentMissing, Pool, default_env_python
from tests.helpers import WorkspaceCase

PLUGINS = Path(__file__).resolve().parent / "plugins"


def install_plugins(ws, *extra):
    """The stand-in plugins copied into <ws>/work/plugins; extra: (new id, from id, args) copies under another id."""
    dest = Path(ws) / "work" / "plugins"
    dest.mkdir(parents=True, exist_ok=True)
    for src in PLUGINS.iterdir():
        if src.is_dir() and (src / "plugin.toml").is_file():
            shutil.copytree(src, dest / src.name, dirs_exist_ok=True)
    for new_id, from_id, args in extra:
        shutil.copytree(PLUGINS / from_id, dest / new_id, dirs_exist_ok=True)
        toml = (dest / new_id / "plugin.toml").read_text()
        toml = toml.replace(f'id = "{from_id}"', f'id = "{new_id}"').replace('entry = "worker.py"', f'entry = "worker.py"\nargs = {args!r}'.replace("'", '"'))
        (dest / new_id / "plugin.toml").write_text(toml)
    return dest


def make_registry(ws):
    return registry.Registry(backend="mlx", bundled=None, installed=Path(ws) / "work" / "plugins")


def make_pool(ws, **kw):
    kw.setdefault("env", lambda: dict(os.environ))
    return Pool(lambda plugin: sys.executable, workspace=ws, **kw)


def speak_item(ws, text, name="out.wav"):
    return {"key": "k", "text": text, "lang": "en", "seed": 0, "voice": {"refs": []}, "direction": {"strength": 0.5},
            "out": os.path.join(ws, name)}


class PoolTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        install_plugins(self.ws)
        self.reg = make_registry(self.ws)
        self.pool = make_pool(self.ws)
        self.tone = self.reg.get("test.tone")

    def tearDown(self):
        self.pool.stop_all()
        super().tearDown()

    def test_runs_and_reports(self):
        r = self.pool.run(self.tone, "speak/1", [speak_item(self.ws, "hello")])
        self.assertTrue(r["items"][0]["ok"])
        self.assertTrue(os.path.isfile(os.path.join(self.ws, "out.wav")))
        self.assertEqual(r["items"][0]["lowering"]["applied"], ["strength"])
        self.assertEqual(self.pool.stats(self.tone)["runs"], 1)

    def test_one_worker_per_variant(self):
        a = self.pool.client(self.tone)
        self.assertIs(a, self.pool.client(self.tone))
        self.assertIsNot(a, self.pool.client(self.reg.get("test.split")))

    def test_memory_resident_appears_and_disappears(self):
        self.assertNotIn("test.tone", memory._RESIDENTS)
        with mock.patch.object(memory, "make_room", return_value=[]) as room:
            self.pool.run(self.tone, "speak/1", [speak_item(self.ws, "a")])
        self.assertIn("test.tone", memory._RESIDENTS)
        room.assert_called_once()
        self.assertEqual(room.call_args[0][0], "test.tone")
        self.assertAlmostEqual(room.call_args[0][1], 1.0)  # the manifest's memory_gb, asked before the worker started
        self.assertIn("test.tone", memory.loaded())
        proc = self.pool.client(self.tone).proc
        self.pool.stop_all()
        self.assertNotIn("test.tone", memory._RESIDENTS)
        self.assertNotIn("test.tone", memory.loaded())
        self.assertIsNotNone(proc.poll())  # the worker is gone, and its memory with it

    def test_need_is_corrected_upward_by_what_the_worker_reports(self):
        with mock.patch.object(memory, "make_room", return_value=[]):
            self.pool.run(self.tone, "speak/1", [speak_item(self.ws, "a")])  # peak 1000 MB: below the manifest's 1 GB
            self.assertAlmostEqual(self.pool.need_gb(self.tone), 1.0)
            self.pool.run(self.tone, "speak/1", [speak_item(self.ws, "a")])  # peak 1100 MB
        self.assertAlmostEqual(self.pool.need_gb(self.tone), 1100 / 1024)
        self.assertAlmostEqual(memory._RESIDENTS["test.tone"].need_gb(), 1100 / 1024)

    def test_one_gpu_job_at_a_time(self):
        box = {}
        self.pool.gpu.acquire()
        t = threading.Thread(target=lambda: box.setdefault("r", self.pool.run(self.tone, "speak/1", [speak_item(self.ws, "a")])))
        t.start()
        time.sleep(0.5)
        self.assertNotIn("r", box)  # waits for the lane
        self.pool.gpu.release()
        t.join(10)
        self.assertTrue(box["r"]["items"][0]["ok"])

    def test_a_run_waiting_for_the_lane_can_be_stopped(self):
        self.pool.gpu.acquire()
        try:
            with self.assertRaises(protocol.Cancelled):
                self.pool.run(self.tone, "speak/1", [speak_item(self.ws, "a")], should_stop=lambda: True)
        finally:
            self.pool.gpu.release()

    def test_cancel_stops_the_run(self):
        box = {}

        def run():
            try:
                self.pool.run(self.tone, "speak/1", [speak_item(self.ws, "slow and long")])
            except protocol.Cancelled as ex:
                box["cancelled"] = ex

        t = threading.Thread(target=run)
        t.start()
        for _ in range(200):
            p = self.pool.progress(self.tone)
            if p and p.get("frac", 0) > 0:
                break
            time.sleep(0.02)
        self.assertTrue(self.pool.cancel(self.tone))
        t.join(10)
        self.assertIn("cancelled", box)

    def test_settings_are_remembered(self):
        self.assertIsNone(self.pool.known_settings(self.tone))
        self.assertEqual(self.pool.settings(self.tone), {"rate": 22050})
        again = make_pool(self.ws)
        self.assertEqual(again.known_settings(self.tone), {"rate": 22050})
        self.assertEqual(again.settings(self.tone), {"rate": 22050})
        self.assertEqual(again.clients, {})  # known: no worker started

    def test_a_worker_under_the_speech_lane_unloads_the_speech_model(self):
        """The studio's lane is the speech engine's own lock: a worker started under it makes room by unloading the
        speech model (the lock is held by this very run), not by loading next to it."""
        lane = threading.Lock()
        state = {"loaded": True}
        memory.register("speech", lambda: state["loaded"], lambda: 8.0, lambda: state.update(loaded=False), lock=lane,
                        last_used=lambda: 0.0)
        pool = make_pool(self.ws, gpu_lock=lane, held=("speech",))
        try:
            with mock.patch.object(memory, "budget_gb", return_value=4.0):
                self.assertTrue(pool.run(self.tone, "speak/1", [speak_item(self.ws, "a")])["items"][0]["ok"])
        finally:
            pool.stop_all()
            memory.unregister("speech")
        self.assertFalse(state["loaded"])

    def test_the_studio_names_no_resident_held_by_its_lane(self):
        """The speech model is a plugin worker, a resident with a lock of its own: no resident's lock is the lane."""
        from fastapi import FastAPI

        from kakapo.studio import jobs_api

        ex = jobs_api.mount(FastAPI(), self.ws, gpu_lock=threading.Lock(), registry=self.reg)
        self.assertEqual(ex.pool.held, ())
        self.assertEqual(jobs_api.mount(FastAPI(), self.ws, registry=self.reg).pool.held, ())

    def test_a_replaced_plugin_gets_a_new_worker(self):
        self.pool.run(self.tone, "speak/1", [speak_item(self.ws, "a")])
        old = self.pool.client(self.tone)
        proc = old.proc
        toml = Path(self.ws) / "work" / "plugins" / "test.tone" / "plugin.toml"
        toml.write_text(toml.read_text().replace('version = "1.0.0"', 'version = "1.1.0"'))
        tone2 = make_registry(self.ws).get("test.tone")
        new = self.pool.client(tone2)
        self.assertIsNot(new, old)
        self.assertIsNotNone(proc.poll())  # the old worker is gone
        self.assertIn("1.1.0", new.settings_key)
        self.assertEqual(self.pool.settings(tone2), {"rate": 22050})
        self.assertIn("test.tone", memory._RESIDENTS)  # the new worker is the resident

    def test_changed_load_params_get_a_new_worker(self):
        opts = {"steps": 1}
        pool = make_pool(self.ws, load_params=lambda plugin: {"weights": {}, "options": dict(opts)})
        try:
            a = pool.client(self.tone)
            self.assertIs(a, pool.client(self.tone))
            opts["steps"] = 2
            self.assertIsNot(a, pool.client(self.tone))
        finally:
            pool.stop_all()

    def test_environment_not_set_up(self):
        with self.assertRaises(EnvironmentMissing) as cm:
            default_env_python(self.tone)
        self.assertEqual(str(cm.exception), "The environment of Test Tone is not set up yet.")
        pool = Pool(workspace=self.ws)
        with self.assertRaises(EnvironmentMissing):
            pool.run(self.tone, "speak/1", [speak_item(self.ws, "a")])
        self.assertNotIn("test.tone", memory._RESIDENTS)

    def test_a_legacy_plugin_is_not_run_here(self):
        from dataclasses import replace

        # no bundled plugin is protocol 0 any more (Breeze TTS 2 was the last): one made up from its manifest
        breeze = registry.Registry(backend="mlx", installed=False).get("breezeblue.breeze-tts2")
        m = replace(breeze.manifest, protocol=0, variants=(replace(breeze.variant, entry=(), module="kakapo.tts.breeze_worker"),))
        legacy = registry.Plugin(m, m.variants[0], "bundled", breeze.folder)  # driven by the studio's own engine
        with self.assertRaises(EnvironmentMissing):
            self.pool.client(legacy)
