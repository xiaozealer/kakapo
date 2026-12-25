"""The bundled remote plugin generic.http-speech against a fake speech endpoint this test serves on 127.0.0.1: success,
an HTTP error, a time-out, one retry on a connection error, a cancel, a clone it cannot do, and the conformance kit as
far as it applies. Nothing here contacts any other host."""
import io
import json
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import kakapo
from kakapo.runtime import protocol
from kakapo.runtime.worker import WorkerClient

ROOT = Path(__file__).resolve().parents[1]
# Exercise the worker shipped with the interpreter's Kakapo, including packaged desktop builds.
PLUGIN = Path(kakapo.__file__).resolve().parent / "plugins" / "generic.http-speech"
KEY = "sk-test-0123456789abcdef-SECRET"
RATE = 24000


def wav_bytes(secs=0.4, rate=RATE, streamed=False):
    """A mono 16-bit WAV; streamed: the lengths in the header are unknown (0xFFFFFFFF), as streaming servers send."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x10" * int(secs * rate))
    data = bytearray(buf.getvalue())
    if streamed:
        data[4:8] = struct.pack("<I", 0xFFFFFFFF)
        i = data.find(b"data")
        data[i + 4:i + 8] = struct.pack("<I", 0xFFFFFFFF)
    return bytes(data)


class FakeSpeech:
    """POST /v1/audio/speech on 127.0.0.1. `mode` says how it answers: status (an HTTP error with a body that holds a
    secret), sleep (seconds before answering), drop (how many requests to answer by closing the connection), streamed."""

    def __init__(self):
        self.requests = []
        self.mode = {"status": 200, "sleep": 0.0, "drop": 0, "streamed": False, "body": None}
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                fake.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
                if fake.mode["drop"] > 0:
                    fake.mode["drop"] -= 1
                    self.close_connection = True
                    self.connection.shutdown(2)
                    return
                if fake.mode["sleep"]:
                    time.sleep(fake.mode["sleep"])
                if self.path != "/v1/audio/speech":
                    self.send_error(404)
                    return
                status = fake.mode["status"]
                if status != 200:
                    data = json.dumps({"error": f"bad key {KEY} for this account"}).encode()
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                data = fake.mode["body"] if fake.mode["body"] is not None else wav_bytes(0.2 + 0.01 * len(body.get("input", "")), streamed=fake.mode["streamed"])
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}/v1"
        self.host = f"127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def speak_item(out, text="Hello there.", **kw):
    return {"key": kw.pop("key", "k1"), "text": text, "lang": "en", "seed": 0, "voice": kw.pop("voice", {}), "direction": kw.pop("direction", {}),
            "out": str(out), **kw}


class WorkerTest(unittest.TestCase):
    """The worker driven directly, as the studio's pool drives it (protocol 1 through WorkerClient)."""

    def setUp(self):
        self.fake = FakeSpeech()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.log = self.dir / "worker.log"
        self.clients = []

    def tearDown(self):
        for c in self.clients:
            c.close()
        self.fake.close()
        self.tmp.cleanup()

    def client(self, key=KEY, **options):
        opts = {"base_url": self.fake.base, "model": "tts-1", "voice": "alloy", "speed": 1.0, "instructions": True, "timeout_s": 5, **options}
        env = {k: v for k, v in os.environ.items() if k not in ("VS_REMOTE_KEY", "VS_REMOTE_BASE_URL")}
        if key:
            env["VS_REMOTE_KEY"] = key
        c = WorkerClient([sys.executable, str(PLUGIN / "worker.py")], protocol=1, name="Speech service (HTTP)", log_path=str(self.log),
                         env=env, load_params={"weights": {}, "cache": str(self.dir), "tmp": str(self.dir), "options": opts},
                         watch_idle=False, cancel_grace_s=5.0)
        self.clients.append(c)
        return c

    def test_speaks_with_a_preset_and_the_key(self):
        c = self.client()
        out = self.dir / "a.wav"
        r = c.run("speak/1", [speak_item(out, direction={"style_text": "calm", "mood": {"primary": "sad"}, "strength": 0.5})])
        it = r["items"][0]
        self.assertTrue(it["ok"], it)
        self.assertEqual(it["audio"]["sample_rate"], RATE)
        self.assertGreater(it["audio"]["dur"], 0.2)
        with wave.open(str(out)) as w:
            self.assertEqual(w.getframerate(), RATE)
        self.assertEqual(it["lowering"]["applied"], ["style_text"])
        self.assertEqual(sorted(it["lowering"]["dropped"]), ["mood", "strength"])
        self.assertEqual(it["lowering"]["native"]["host"], self.fake.host)
        self.assertEqual(it["flags"], ["remote"])
        req = self.fake.requests[-1]
        self.assertEqual(req["path"], "/v1/audio/speech")
        self.assertEqual(req["headers"]["Authorization"], f"Bearer {KEY}")
        self.assertEqual(req["body"], {"model": "tts-1", "input": "Hello there.", "voice": "alloy", "response_format": "wav", "speed": 1.0,
                                       "instructions": "calm"})
        self.assertEqual(c.settings["host"], self.fake.host)
        self.assertNotIn(KEY, json.dumps(c.settings))

    def test_preset_and_speed_from_the_item_and_instructions_dropped_when_not_taken(self):
        c = self.client(instructions=False)
        r = c.run("speak/1", [speak_item(self.dir / "b.wav", direction={"style_text": "warm", "x": {"generic.http-speech": {"voice": "nova", "speed": 9}}})])
        it = r["items"][0]
        self.assertTrue(it["ok"], it)
        self.assertIn("style_text", it["lowering"]["dropped"])
        body = self.fake.requests[-1]["body"]
        self.assertEqual((body["voice"], body["speed"]), ("nova", 4.0))
        self.assertNotIn("instructions", body)

    def test_streamed_wav_lengths_are_measured(self):
        self.fake.mode["streamed"] = True
        c = self.client()
        out = self.dir / "s.wav"
        it = c.run("speak/1", [speak_item(out, text="abc")])["items"][0]
        self.assertTrue(it["ok"], it)
        with wave.open(str(out)) as w:
            self.assertAlmostEqual(w.getnframes() / w.getframerate(), it["audio"]["dur"], places=3)
        self.assertAlmostEqual(it["audio"]["dur"], 0.23, places=2)

    def test_not_wav_is_one_sentence(self):
        self.fake.mode["body"] = b"ID3 this is an mp3"
        it = self.client().run("speak/1", [speak_item(self.dir / "m.wav")])["items"][0]
        self.assertFalse(it["ok"])
        self.assertEqual(it["error"]["message"], f"The speech service at {self.fake.host} did not send WAV audio.")
        self.assertFalse((self.dir / "m.wav").exists())

    def test_a_clone_is_answered_with_a_sentence(self):
        ref = {"audio": str(self.dir / "ref.wav"), "text": "a clip"}
        c = self.client()
        r = c.run("speak/1", [speak_item(self.dir / "c.wav", voice={"refs": [ref]}), speak_item(self.dir / "d.wav", key="k2")])
        bad, good = r["items"]
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"]["code"], "unsupported")
        self.assertEqual(bad["error"]["message"], "This speech service speaks only in its own preset voices; it cannot clone a voice from a clip.")
        self.assertTrue(good["ok"])
        self.assertEqual(len(self.fake.requests), 1)  # the clone was never sent
        # clips beside a named preset: the clips are dropped, and said so
        it = c.run("speak/1", [speak_item(self.dir / "e.wav", voice={"refs": [ref]}, direction={"x": {"generic.http-speech": {"voice": "echo"}}})])["items"][0]
        self.assertTrue(it["ok"])
        self.assertIn("voice.refs", it["lowering"]["dropped"])

    def test_http_error_is_one_plain_sentence_without_the_body(self):
        self.fake.mode["status"] = 401
        it = self.client().run("speak/1", [speak_item(self.dir / "x.wav")])["items"][0]
        self.assertFalse(it["ok"])
        msg = it["error"]["message"]
        self.assertEqual(msg, f"The speech service at {self.fake.host} did not accept the key (HTTP 401).")
        self.assertNotIn(KEY, json.dumps(it))
        self.fake.mode["status"] = 503
        it = self.client().run("speak/1", [speak_item(self.dir / "y.wav")])["items"][0]
        self.assertEqual(it["error"]["message"], f"The speech service at {self.fake.host} had a problem and made nothing (HTTP 503).")
        self.assertEqual(len(self.fake.requests), 2)  # an HTTP error is not retried

    def test_time_out(self):
        self.fake.mode["sleep"] = 2.0
        t0 = time.time()
        it = self.client(timeout_s=0.5).run("speak/1", [speak_item(self.dir / "t.wav")])["items"][0]
        self.assertLess(time.time() - t0, 10)
        self.assertFalse(it["ok"])
        self.assertEqual(it["error"]["message"], f"The speech service at {self.fake.host} did not answer within 0.5 seconds.")
        self.assertEqual(len(self.fake.requests), 1)

    def test_one_retry_on_a_connection_error(self):
        self.fake.mode["drop"] = 1
        it = self.client().run("speak/1", [speak_item(self.dir / "r.wav")])["items"][0]
        self.assertTrue(it["ok"], it)
        self.assertEqual(len(self.fake.requests), 2)
        self.fake.mode["drop"] = 2
        it = self.client().run("speak/1", [speak_item(self.dir / "r2.wav")])["items"][0]
        self.assertFalse(it["ok"])
        self.assertEqual(it["error"]["message"], f"The speech service at {self.fake.host} could not be reached.")
        self.assertEqual(len(self.fake.requests), 4)  # one retry, not more

    def test_nothing_listening(self):
        c = self.client(base_url="http://127.0.0.1:9/v1")  # the discard port: nothing answers there
        it = c.run("speak/1", [speak_item(self.dir / "n.wav")])["items"][0]
        self.assertFalse(it["ok"])
        self.assertEqual(it["error"]["message"], "The speech service at 127.0.0.1:9 could not be reached.")

    def test_cancel_while_waiting_for_the_service(self):
        self.fake.mode["sleep"] = 3.0
        c = self.client(timeout_s=30)
        c.start()
        threading.Timer(0.5, c.cancel).start()
        t0 = time.time()
        with self.assertRaises(protocol.Cancelled):
            c.run("speak/1", [speak_item(self.dir / "z.wav")])
        self.assertLess(time.time() - t0, 2.5)  # answered before the service did
        self.fake.mode["sleep"] = 0.0
        it = c.run("speak/1", [speak_item(self.dir / "z2.wav")])["items"][0]  # and it serves the next run
        self.assertTrue(it["ok"], it)

    def test_unconfigured_does_not_load(self):
        c = WorkerClient([sys.executable, str(PLUGIN / "worker.py")], protocol=1, name="Speech service (HTTP)", log_path=str(self.log),
                         env={k: v for k, v in os.environ.items() if k != "VS_REMOTE_BASE_URL"},
                         load_params={"weights": {}, "cache": str(self.dir), "tmp": str(self.dir), "options": {}}, watch_idle=False)
        self.clients.append(c)
        with self.assertRaises(Exception) as cm:
            c.run("speak/1", [speak_item(self.dir / "u.wav")])
        self.assertIn("This plugin is not set up", str(cm.exception))
        self.assertEqual(self.fake.requests, [])

    def test_key_not_in_the_log(self):
        self.fake.mode["status"] = 403
        c = self.client()
        c.run("speak/1", [speak_item(self.dir / "l.wav")])
        self.fake.mode["status"] = 200
        c.run("speak/1", [speak_item(self.dir / "l2.wav")])
        c.close()
        self.assertTrue(self.log.exists())
        self.assertNotIn(KEY, self.log.read_text(errors="replace"))


class ConformanceTest(unittest.TestCase):
    """The kit (sdk/conformance) on the plugin, its worker pointed at the fake endpoint through VS_REMOTE_BASE_URL.

    Every check applies and must pass except `dropped`: the kit's item for it carries a reference clip (a clone), which
    this plugin refuses on purpose. `cancel` is tolerated too: its fifty items also carry a clip and fail at once, so the
    run may be over before the cancel arrives (it usually passes). Cancel is checked against the service above."""

    NOT_APPLICABLE = {"dropped", "cancel"}

    def test_kit(self):
        sys.path.insert(0, str(ROOT / "sdk" / "conformance"))
        try:
            import vs_conformance
        finally:
            sys.path.remove(str(ROOT / "sdk" / "conformance"))
        fake = FakeSpeech()
        try:
            with mock.patch.dict(os.environ, {"VS_REMOTE_BASE_URL": fake.base, "VS_REMOTE_KEY": KEY}):
                report = vs_conformance.run(PLUGIN, timeout=30, load_timeout=30)
        finally:
            fake.close()
        bad = [c for c in report.ordered() if c.ok is False and c.name not in self.NOT_APPLICABLE]
        self.assertEqual(bad, [], report.text())
        passed = {c.name for c in report.ordered() if c.ok}
        for name in ("manifest", "describe", "describe_matches_manifest", "run_before_load", "load", "golden", "outputs", "invalid",
                     "unsupported_op", "item_failure", "serves_after_cancel", "shutdown", "exits_on_stdin_close", "stdout_clean", "schema"):
            self.assertIn(name, passed, report.text())
        self.assertTrue(fake.requests)
        self.assertTrue(all(r["headers"].get("Authorization") == f"Bearer {KEY}" for r in fake.requests))


if __name__ == "__main__":
    unittest.main()
