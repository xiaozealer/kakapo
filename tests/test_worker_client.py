"""WorkerClient (runtime/worker.py), the one supervisor of every worker process, against model-free stand-ins: the legacy
workers (fake_worker.py, fake_edit_worker.py, protocol 0) and a protocol v1 worker (fake_v1_worker.py); and the v1
messages themselves (runtime/protocol.py)."""
import contextlib
import io
import os
import sys
import threading
import time
import unittest

from kakapo import memory
from kakapo.runtime import protocol
from kakapo.runtime.worker import WorkerClient
from tests.helpers import WorkspaceCase

HERE = os.path.dirname(os.path.abspath(__file__))
FAKE = [sys.executable, os.path.join(HERE, "fake_worker.py")]
FAKE_EDIT = [sys.executable, os.path.join(HERE, "fake_edit_worker.py")]
FAKE_V1 = [sys.executable, os.path.join(HERE, "fake_v1_worker.py")]


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def wait_for(cond, timeout=5.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.02)
    return False


class ClientCase(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.clients = []

    def tearDown(self):
        for c in self.clients:
            c.close()
            with c.lock:  # an idle unload still waiting for its worker to exit: Windows keeps the worker's log until then
                pass
            c.unregister()
        super().tearDown()

    def client(self, command, **kw):
        extra = kw.pop("extra_env", {})
        kw.setdefault("log_path", os.path.join(self.ws, "work/test_worker.log"))
        kw.setdefault("env", lambda: dict(os.environ, **extra))
        c = WorkerClient(command, **kw)
        self.clients.append(c)
        return c

    def in_thread(self, fn, *a, **kw):
        box = {}

        def run():
            try:
                box["out"] = fn(*a, **kw)
            except Exception as ex:
                box["err"] = ex

        t = threading.Thread(target=run)
        t.start()
        return t, box

    def out(self, name):
        return os.path.join(self.ws, name)


class LegacyTest(ClientCase):
    """protocol=0: driven exactly as the engines drove their workers before WorkerClient."""

    def locked_request(self, c, req, job=None, retry=False):
        with c.lock:
            c.cancelling = False
            return (c.request_retrying if retry else c.request)(req, job)

    def test_ready_after_the_progress_lines_of_its_start(self):
        c = self.client(FAKE, name="Fake", announce=True, extra_env={"FAKE_CONVERT": "1"})
        self.assertFalse(c.loaded)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            c.start()
        self.assertTrue(c.loaded)
        self.assertEqual((c.stats["loads"], c.stats["live_mb"], c.stats["gpu_mb"]), (1, 1000, 1500))
        self.assertIn("Fake worker: converting the model (first run only)", printed.getvalue())
        self.assertIn("Fake worker ready in", printed.getvalue())
        self.assertTrue(os.path.exists(c.log_path))

    def test_a_worker_that_never_says_ready_did_not_start(self):
        c = self.client([sys.executable, "-c", "print('{\"nope\": 1}')"], name="Broken")
        with self.assertRaisesRegex(RuntimeError, "Broken worker did not start, see .*test_worker.log"):
            c.start()
        self.assertFalse(c.loaded)
        c2 = self.client([sys.executable, "-c", "pass"], texts={"start_failed": "the editing model did not start"})
        with self.assertRaisesRegex(RuntimeError, "^the editing model did not start$"):
            c2.start()

    def test_invalid_greeting_reaps_worker_then_retries(self):
        c = self.client([sys.executable, "-c", "import sys; print('bad greeting', flush=True); sys.stdin.read()"])
        with self.assertRaisesRegex(RuntimeError, "did not start"):
            c.start()
        self.assertFalse(c.loaded)
        c.command = FAKE
        self.assertTrue(self.locked_request(c, {"text": "next", "out": self.out("a.wav")})["ok"])

    def test_progress_is_visible_while_a_request_is_made(self):
        c = self.client(FAKE)
        t, box = self.in_thread(self.locked_request, c, {"text": "slow line", "out": self.out("a.wav")}, "line-7")
        self.assertTrue(wait_for(lambda: c.progress and c.progress["frac"] > 0.2))
        self.assertEqual(c.progress["job"], "line-7")
        self.assertIn("speech synthesis", c.progress["stage"])
        self.assertTrue(c.status()["busy"])
        t.join(10)
        self.assertTrue(box["out"]["ok"])
        self.assertIsNone(c.progress)
        self.assertEqual(c.stats["loads"], 1)  # started on demand by the first request

    def test_cancel_stops_the_request_and_keeps_the_worker(self):
        c = self.client(FAKE)
        c.start()
        pid = c.proc.pid
        self.assertFalse(c.cancel())  # nothing is being made
        t, box = self.in_thread(self.locked_request, c, {"text": "slow line to stop", "out": self.out("a.wav")})
        self.assertTrue(wait_for(lambda: c.progress and c.progress["frac"] > 0.2))
        t0 = time.time()
        self.assertTrue(c.cancel())
        t.join(5)
        self.assertLess(time.time() - t0, 2.0)
        self.assertEqual(box["out"].get("cancelled"), True)
        self.assertEqual((c.loaded, c.proc.pid), (True, pid))
        self.assertTrue(self.locked_request(c, {"text": "next", "out": self.out("b.wav")})["ok"])

    def test_unloaded_when_idle_and_started_again_on_demand(self):
        c = self.client(FAKE, idle_unload_s=0.2)
        c.start()
        pid = c.proc.pid
        self.assertTrue(wait_for(lambda: not c.loaded, 5))
        self.assertTrue(wait_for(lambda: not alive(pid)))
        self.assertEqual(c.stats["idle_unloads"], 1)
        self.assertTrue(self.locked_request(c, {"text": "again", "out": self.out("a.wav")})["ok"])
        self.assertEqual(c.stats["loads"], 2)

    def test_restarted_when_its_memory_keeps_growing(self):
        c = self.client(FAKE, max_growth=1.5, extra_env={"FAKE_BASE_MB": "1000", "FAKE_LEAK_MB": "300"})
        c.start()
        first = c.proc.pid
        for k, live in enumerate((1300, 1600, 1900)):
            r = self.locked_request(c, {"text": f"line {k}", "out": self.out(f"{k}.wav")})
            self.assertEqual(r["live_mb"], live)
            self.assertFalse(c.guard_memory(r["live_mb"]))
        self.assertEqual((c.stats["baseline_live_mb"], c.stats["recycled"], c.loaded), (1300, 0, True))
        r = self.locked_request(c, {"text": "line 4", "out": self.out("4.wav")})  # 2200 MB: past 1.5 x 1300
        self.assertTrue(c.guard_memory(r["live_mb"]))
        self.assertEqual((c.stats["recycled"], c.loaded), (1, False))
        self.assertTrue(wait_for(lambda: not alive(first)))

    def test_a_request_that_runs_out_of_memory_is_retried_on_a_fresh_worker(self):
        c = self.client(FAKE)
        c.start()
        first = c.proc.pid
        r = self.locked_request(c, {"text": "oom on the first try", "out": self.out("a.wav")}, retry=True)
        self.assertTrue(r["ok"])
        self.assertEqual((c.stats["oom_retries"], c.stats["loads"]), (1, 2))
        self.assertNotEqual(c.proc.pid, first)
        r = self.locked_request(c, {"text": "fail now", "out": self.out("b.wav")}, retry=True)
        self.assertEqual((r["ok"], c.stats["oom_retries"]), (False, 1))  # any other failure is not retried
        self.assertIsInstance(protocol.error_of_legacy(r), protocol.Failed)

    def test_the_edit_worker_as_it_is(self):
        src = self.out("src.wav")
        with open(src, "wb") as f:
            f.write(b"RIFF")
        c = self.client(FAKE_EDIT, name="dots.tts.edit")
        stage = "editing, pass 1 of 2"
        req = {"source": src, "instruction": "slow <sub targ=\"新\">旧</sub>", "source_text": "旧", "out": self.out("o.wav")}

        def edit():
            with c.lock:
                c.cancelling = False
                return c.request(req, "e1", loading_stage="loading the editing model", stage=stage,
                                 stage_of=lambda r: stage if r.get("stage") == "editing" else r.get("stage", stage))

        t, box = self.in_thread(edit)
        self.assertTrue(wait_for(lambda: c.progress and c.progress["frac"] > 0))
        self.assertEqual(c.progress["stage"], stage)
        self.assertTrue(c.cancel())
        t.join(5)
        self.assertTrue(box["out"]["cancelled"])
        req["instruction"] = "<sub targ=\"新\">旧</sub>"
        t, box = self.in_thread(edit)
        t.join(5)
        self.assertEqual((box["out"]["ok"], box["out"]["target_text"]), (True, "新"))
        self.assertEqual(c.stats["loads"], 1)

    def test_a_resident_of_the_memory_scheduler(self):
        c = self.client(FAKE, resident="test-worker", need_gb=lambda: 5.0)
        self.assertNotIn("test-worker", memory.loaded())
        c.start()
        self.assertEqual(memory.loaded().get("test-worker"), 5.0)
        freed = memory.make_room("something-big", 10.0, budget=12.0, log=lambda m: None)
        self.assertEqual((freed, c.loaded), (["test-worker"], False))
        c.register("test-worker-2", need_gb=lambda: 1.0)  # the name may be given later (the studio does)
        c.start()
        self.assertEqual(memory.loaded().get("test-worker-2"), 1.0)
        memory.unregister("test-worker")

    def test_stop_leaves_no_process_behind(self):
        c = self.client(FAKE)
        c.start()
        pids = [c.proc.pid]
        c.start()  # a second start replaces the worker
        pids.append(c.proc.pid)
        self.assertTrue(wait_for(lambda: not alive(pids[0])))
        c.unload()
        self.assertTrue(wait_for(lambda: not alive(pids[1])))
        self.assertEqual((c.loaded, c.status()["gpu_mb"]), (False, None))


class V1Test(ClientCase):
    """protocol=1: describe, load, run, cancel by message, shutdown, progress notifications and typed errors."""

    def items(self, *texts):
        return [{"key": str(k), "text": t, "out": "file://" + self.out(f"item{k}.wav")} for k, t in enumerate(texts)]

    def test_describe_answers_before_the_model_is_loaded(self):
        log = self.out("v1.log")
        c = self.client(FAKE_V1, protocol=1, extra_env={"FAKE_V1_LOG": log})
        d = c.describe()
        self.assertEqual((d["protocols"], d["plugin"], d["ops"], d["loaded"]), ([1], "test.fake@1.0.0", ["speak/1"], False))
        self.assertTrue(c.loaded)  # the process runs, its model does not
        self.assertEqual(c.stats["loads"], 0)
        c.load()
        self.assertEqual((c.stats["loads"], c.settings, c.stats["live_mb"]), (1, {"steps": 10}, 1000))
        with open(log) as f:
            self.assertEqual(f.read().split(), ["describe", "load"])

    def test_failed_load_preparation_reaps_worker_then_retries(self):
        c = self.client(FAKE_V1, protocol=1)
        c.describe()
        proc = c.proc

        def missing_cache():
            raise OSError("model cache unavailable")

        c.load_params = missing_cache
        with self.assertRaisesRegex(OSError, "model cache unavailable"):
            c.load()
        self.assertIsNotNone(proc.poll())
        self.assertFalse(c.loaded)
        c.load_params = {}
        self.assertTrue(c.run("speak/1", self.items("next"))["items"][0]["ok"])

    def test_load_reports_progress(self):
        c = self.client(FAKE_V1, protocol=1, extra_env={"FAKE_LOAD_S": "1.5"})
        seen = []
        t, box = self.in_thread(c.run, "speak/1", self.items("hello"), job="j1")
        self.assertTrue(wait_for(lambda: (seen.append(dict(c.progress or {})) or True) and any(
            p.get("stage") == "loading the model" and p.get("frac", 0) > 0 for p in seen)))
        t.join(10)
        self.assertTrue(box["out"]["items"][0]["ok"])
        self.assertEqual((c.stats["loads"], c.stats["runs"]), (1, 1))

    def test_a_run_of_two_items_one_of_which_fails(self):
        c = self.client(FAKE_V1, protocol=1)
        r = c.run("speak/1", self.items("good line", "fail this one"))
        a, b = r["items"]
        self.assertTrue(a["ok"])
        self.assertTrue(os.path.exists(self.out("item0.wav")))
        self.assertEqual((b["ok"], b["error"]["code"]), (False, "failed"))
        self.assertEqual(r["memory"]["live_mb"], 1000)
        self.assertEqual(c.stats["live_mb"], 1000)

    def test_cancel_in_mid_run_answers_cancelled(self):
        c = self.client(FAKE_V1, protocol=1)
        c.start()
        pid = c.proc.pid
        self.assertFalse(c.cancel())  # nothing is running
        t, box = self.in_thread(c.run, "speak/1", self.items("slow line to stop"), job="j2")
        self.assertTrue(wait_for(lambda: c.progress and c.progress["frac"] > 0))
        self.assertEqual((c.progress["job"], c.progress["stage"], c.progress["item"]), ("j2", "speaking", 0))
        t0 = time.time()
        self.assertTrue(c.cancel())
        t.join(5)
        self.assertLess(time.time() - t0, 2.0)
        self.assertIsInstance(box.get("err"), protocol.Cancelled)
        self.assertEqual(box["err"].code, "cancelled")
        self.assertEqual((c.loaded, c.proc.pid, c.stats["cancelled"]), (True, pid, 1))
        self.assertTrue(c.run("speak/1", self.items("next"))["items"][0]["ok"])  # the same worker goes on

    def test_run_before_load_answers_invalid(self):
        c = self.client(FAKE_V1, protocol=1)
        c.start(load=False)
        with self.assertRaises(protocol.Invalid) as e:
            c._call("run", {"op": "speak/1", "options": {}, "items": self.items("too early")})
        self.assertEqual(e.exception.code, "invalid")
        self.assertTrue(c.loaded)
        with self.assertRaises(protocol.Unsupported):
            c._call("dance")
        self.assertTrue(c.run("speak/1", self.items("now"))["items"][0]["ok"])  # run() loads first

    def test_shutdown(self):
        c = self.client(FAKE_V1, protocol=1)
        c.start()
        proc = c.proc
        c.shutdown()
        self.assertEqual((c.loaded, proc.poll()), (False, 0))

    def test_stop_closes_stdin_and_the_worker_exits_by_itself(self):
        c = self.client(FAKE_V1, protocol=1)
        c.start()
        proc = c.proc
        c.stop()
        self.assertEqual(proc.poll(), 0)  # exited, not terminated

    def test_out_of_memory_is_retried_once_on_a_fresh_worker(self):
        c = self.client(FAKE_V1, protocol=1)
        c.start()
        first = c.proc.pid
        r = c.run("speak/1", self.items("oom on the first try"))
        self.assertTrue(r["items"][0]["ok"])
        self.assertEqual((c.stats["oom_retries"], c.stats["loads"]), (1, 2))
        self.assertNotEqual(c.proc.pid, first)

    def test_growth_and_idle_as_for_a_legacy_worker(self):
        c = self.client(FAKE_V1, protocol=1, max_growth=1.5, idle_unload_s=0.3, extra_env={"FAKE_LEAK_MB": "400"})
        c.run("speak/1", self.items("one"))  # 1400 MB after the first run
        self.assertEqual((c.stats["baseline_live_mb"], c.loaded), (1400, True))
        c.run("speak/1", self.items("two"))  # 1800: within 1.5x
        c.run("speak/1", self.items("three"))  # 2200: past it
        self.assertEqual((c.stats["recycled"], c.loaded), (1, False))
        c.run("speak/1", self.items("four"))
        self.assertTrue(wait_for(lambda: not c.loaded, 5))
        self.assertEqual(c.stats["idle_unloads"], 1)


class ProtocolTest(unittest.TestCase):
    def test_messages_are_one_line_with_the_version(self):
        line = protocol.encode(protocol.run(7, "speak/1", [{"text": "我"}], {"steps": 10}))
        self.assertTrue(line.endswith("\n") and line.count("\n") == 1)
        self.assertIn("我", line)
        msg = protocol.decode(line)
        self.assertEqual((msg["v"], msg["id"], msg["method"], msg["params"]["op"]), (1, 7, "run", "speak/1"))
        self.assertTrue(protocol.is_request(msg))
        self.assertTrue(protocol.is_notification(protocol.cancel(7)))
        self.assertTrue(protocol.is_progress(protocol.progress(7, 0.5, "speaking", item=0)))
        self.assertEqual(protocol.load(2, {"main": "/w"}, "/c", "/t")["params"], {"weights": {"main": "/w"}, "cache": "/c", "tmp": "/t", "options": {}})
        for bad in ("not json", "[1]", '{"v": 2, "id": 1}'):
            with self.assertRaises(protocol.ProtocolError):
                protocol.decode(bad)

    def test_an_exception_per_error_code(self):
        self.assertEqual(protocol.CODES, ("cancelled", "out_of_memory", "invalid", "unsupported", "failed"))
        for code, cls in protocol.ERRORS.items():
            reply = protocol.error(3, code, "One plain sentence.", {"x": 1})
            self.assertTrue(protocol.is_reply(reply))
            with self.assertRaises(cls) as e:
                protocol.result_of(reply)
            self.assertEqual((e.exception.code, e.exception.message, e.exception.data), (code, "One plain sentence.", {"x": 1}))
            self.assertEqual(e.exception.to_error()["code"], code)
        self.assertIsInstance(protocol.exception_for({"code": "weird", "message": "m"}), protocol.Failed)
        with self.assertRaises(ValueError):
            protocol.error(1, "weird", "m")
        self.assertEqual(protocol.result_of(protocol.result(4, {"a": 1})), {"a": 1})

    def test_legacy_answers_read_as_typed_errors(self):
        self.assertIsNone(protocol.error_of_legacy({"ok": True}))
        self.assertIsInstance(protocol.error_of_legacy({"ok": False, "cancelled": True}), protocol.Cancelled)
        self.assertIsInstance(protocol.error_of_legacy({"ok": False, "error": "[metal::malloc] Unable to allocate 89 bytes"}), protocol.OutOfMemory)
        self.assertIsInstance(protocol.error_of_legacy({"ok": False, "error": "RuntimeError: model exploded"}), protocol.Failed)


if __name__ == "__main__":
    unittest.main()
