"""What a set-up or download job tells as `progress`: measured bytes while weights download, else the stage alone.
Nothing is installed or downloaded: the template plugin with test_plugin_setup's stand-ins."""
import threading
import time
from pathlib import Path

from kakapo.runtime import setup as su
from kakapo.studio import chat_hub, plugins_api
from tests.test_plugin_setup import SDK, SetupCase, StandIns, copy_plugin


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class MeterTest(SetupCase):
    def test_bytes_rate_and_time_left_come_from_what_was_measured(self):
        clock = Clock()
        meter = su.Meter(1000, clock=clock)
        first = meter.snap("download", 100)
        self.assertEqual((first["source"], first["completed"], first["total"], first["unit"]), ("measured", 100, 1000, "bytes"))
        self.assertNotIn("bytes_per_second", first)  # no second of samples yet: no rate, no time left
        self.assertNotIn("estimated_remaining_seconds", first)
        clock.now += 2
        later = meter.snap("download", 300)
        self.assertEqual(later["bytes_per_second"], 100.0)
        self.assertEqual(later["estimated_remaining_seconds"], 7.0)
        self.assertEqual(later["elapsed_seconds"], 2.0)

    def test_a_declared_size_the_disk_outgrows_is_no_total(self):
        meter = su.Meter(1000, clock=Clock())
        over = meter.snap("download", 1500)
        self.assertEqual(over["source"], "unknown")
        self.assertNotIn("total", over)
        self.assertEqual((over["completed"], over["unit"]), (1500, "bytes"))

    def test_an_entry_without_a_size_has_bytes_and_no_total(self):
        clock = Clock()
        meter = su.Meter(None, clock=clock)
        meter.snap("download", 0)
        clock.now += 1
        snap = meter.snap("download", 50)
        self.assertEqual((snap["source"], snap["completed"], snap["bytes_per_second"]), ("unknown", 50, 50.0))
        self.assertNotIn("estimated_remaining_seconds", snap)


class SetUpReports(SetupCase):
    def added(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        code, out, _ = self.cli("add", str(src))
        self.assertEqual(code, 0, out)
        return self.plugin("example.tone")

    def test_stages_are_unknown_and_the_download_is_measured(self):
        p, stand, told = self.added(), StandIns(), []
        su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch, adopt=False, report=told.append)
        stages = [t["stage"] for t in told]
        self.assertEqual(stages[0], "environment")
        self.assertIn("environment_ready", stages)
        self.assertIn("download", stages)
        self.assertEqual(stages[-1], "ready")
        for t in told:
            if t["stage"] == "download":
                self.assertEqual((t["unit"], t["total"]), ("bytes", 1_000_000))  # the entry's size_mb, in bytes
            else:
                self.assertEqual(t["source"], "unknown")
                self.assertNotIn("completed", t)

    def test_older_callers_still_get_frac_and_stage(self):
        p, stand, told = self.added(), StandIns(), []
        su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch, adopt=False, progress=lambda f, s: told.append((f, s)))
        self.assertEqual(told[-1], (1.0, "ready"))

    def test_a_slow_download_reports_bytes_on_disk_as_they_grow(self):
        p, stand, told = self.added(), StandIns(), []

        def fetch(w, folder, should_stop=None):
            Path(folder, "weights.bin").write_bytes(b"\0" * 4096)
            time.sleep(1.2)  # two ticks of the watcher

        su.set_up(p, self.ws, run=stand.run, fetch=fetch, adopt=False, verify=False, report=told.append)
        grown = [t["completed"] for t in told if t["stage"] == "download"]
        self.assertEqual(grown[0], 0)
        self.assertGreaterEqual(max(grown), 4096)


class JobProgress(SetupCase):
    def test_a_job_carries_progress_from_start_to_end(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        self.assertEqual(self.cli("add", str(src))[0], 0)
        p, stand = self.plugin("example.tone"), StandIns()
        gate = threading.Event()

        def fetch(w, folder, should_stop=None):
            gate.wait(5)
            stand.fetch(w, folder, should_stop)

        jobs = plugins_api.Jobs(self.ws, run=stand.run, fetch=fetch, access=lambda repo: "yes")
        jid = jobs.start(p)
        self.assertIn(jobs.view(jid)["progress"]["stage"], ("starting", "environment", "packages", "environment_ready", "download"))
        deadline = time.time() + 5
        while jobs.view(jid)["progress"]["stage"] != "download" and time.time() < deadline:
            time.sleep(0.05)
        view = jobs.view(jid)
        self.assertEqual((view["progress"]["stage"], view["progress"]["unit"]), ("download", "bytes"))
        gate.set()
        while jobs.view(jid)["state"] == "running" and time.time() < deadline + 10:
            time.sleep(0.05)
        view = jobs.view(jid)
        self.assertEqual(view["state"], "done", view["error"])
        self.assertEqual(view["progress"], {"stage": "ready", "source": "unknown"})
        self.assertEqual((view["frac"], view["stage"]), (1.0, "ready"))

    def test_a_stopped_job_says_so(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        self.assertEqual(self.cli("add", str(src))[0], 0)
        p, made = self.plugin("example.tone"), threading.Event()
        stand = StandIns(stop_after_venv=made)
        jobs = plugins_api.Jobs(self.ws, run=stand.run, fetch=stand.fetch, access=lambda repo: "yes")
        jid = jobs.start(p)
        made.wait(5)
        jobs.cancel(jid)
        deadline = time.time() + 10
        while jobs.view(jid)["state"] == "running" and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(jobs.view(jid)["progress"]["stage"], "stopped")


class ChatHubProgress(SetupCase):
    def test_the_download_phase_is_measured_and_the_others_are_not(self):
        d = chat_hub.Download()
        d.state = {"state": "running", "phase": "setup", "runtime": "mlx"}
        self.assertEqual(d.status()["progress"], {"stage": "setup", "source": "unknown"})
        stage = Path(self.ws) / "stage"
        stage.mkdir()
        (stage / "model.safetensors").write_bytes(b"\1" * 3000)
        d.state.update(phase="download", size=10_000)
        d.progress, d.meter = (stage, ("model.safetensors",)), su.Meter(10_000)
        got = d.status()["progress"]
        self.assertEqual((got["source"], got["total"], got["unit"]), ("measured", 10_000, "bytes"))
        self.assertLessEqual(got["completed"], 3000)
        d.state.update(phase="validate")
        self.assertEqual(d.status()["progress"]["stage"], "validate")
        d.state = {"state": "done", "folder": "x"}
        d.progress = d.meter = None
        self.assertEqual(d.status()["progress"], {"stage": "done", "source": "unknown"})
