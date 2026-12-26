"""kakapo mcp (mcp_server.py) driven as a subprocess over stdio, against a small fake studio served from the test."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PROJECT = {"id": "p-1", "name": "Interview", "kind": "general", "tracks": [], "clips": {}, "duration_s": 0.0}
PLAN = {"plan": [{"op": "separate/1", "clip": "c1", "args": {"stems": ["speech", "music"]}}],
        "preview": [{"what": {"en": "Split the speech from the music", "zh": "把人声和音乐分开"}, "op": "separate/1"}], "runnable": True}
JOB = {"id": "j-1", "project": "p-1", "state": "running", "frac": 0.5, "steps": []}


class FakeStudio(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def answer(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        if self.headers.get("Content-Type", "").startswith("application/json"):
            return json.loads(raw)
        return raw

    def do_GET(self):
        u = urlparse(self.path)
        self.seen.append(("GET", u.path, parse_qs(u.query)))
        if u.path == "/api/projects":
            return self.answer(200, [{"id": "p-1", "name": "Interview", "kind": "general", "updated": "now", "duration_s": 0.0}])
        if u.path == "/api/projects/p-1":
            return self.answer(200, PROJECT)
        if u.path == "/api/intents":
            return self.answer(200, [{"id": "remove-music", "title": {"en": "Remove the Music", "zh": "去掉音乐"}, "params": []}])
        if u.path == "/api/jobs/j-1":
            return self.answer(200, JOB)
        if u.path == "/api/projects/p-1/licence":
            return self.answer(200, {"report": [], "summary": {"en": "Every part may be used commercially."}})
        return self.answer(404, {"detail": f"There is no project {u.path.rsplit('/', 1)[-1]}."})

    def do_POST(self):
        u = urlparse(self.path)
        body = self.body()
        self.seen.append(("POST", u.path, body if isinstance(body, dict) else {"bytes": len(body), "ctype": self.headers.get("Content-Type"),
                                                                             "raw": body[:2000]}))
        if u.path == "/api/projects":
            return self.answer(200, {**PROJECT, "name": body["name"], "kind": body["kind"]})
        if u.path == "/api/projects/p-1/import":
            return self.answer(200, {"clip": {"id": "c1"}, "artifact": {"key": "k" * 64}})
        if u.path == "/api/projects/p-1/intents/remove-music/plan":
            return self.answer(200, PLAN)
        if u.path == "/api/projects/p-1/run":
            return self.answer(200, {"job": "j-1"})
        if u.path == "/api/jobs/j-1/cancel":
            return self.answer(200, {**JOB, "state": "cancelled"})
        if u.path == "/api/projects/p-1/export":
            return self.answer(409, {"detail": "This project uses a model whose licence does not allow commercial use.", "findings": []})
        return self.answer(404, {"detail": "Not found."})


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class MCP:
    """The server as a subprocess; send() writes one line, recv() reads one."""

    def __init__(self, url):
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([os.path.join(ROOT, "src"), ROOT])}
        self.p = subprocess.Popen([sys.executable, "-m", "kakapo.mcp_server", "--url", url], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, text=True, encoding="utf-8")
        self.timer = threading.Timer(60, self.p.kill)  # a hung server fails the test instead of hanging it
        self.timer.start()
        self.n = 0

    def send_raw(self, line):
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()

    def recv(self):
        line = self.p.stdout.readline()
        assert line, "the server closed its output"
        return json.loads(line)

    def request(self, method, params=None):
        self.n += 1
        msg = {"jsonrpc": "2.0", "id": self.n, "method": method}
        if params is not None:
            msg["params"] = params
        self.send_raw(json.dumps(msg))
        r = self.recv()
        assert r.get("id") == self.n, r
        return r

    def notify(self, method, params=None):
        self.send_raw(json.dumps({"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})}))

    def tool(self, name, args=None):
        r = self.request("tools/call", {"name": name, "arguments": args or {}})
        res = r["result"]
        text = res["content"][0]["text"]
        return res["isError"], (text if res["isError"] else json.loads(text))

    def close(self):
        self.timer.cancel()
        try:
            self.p.stdin.close()
            self.p.wait(10)
        finally:
            if self.p.poll() is None:
                self.p.kill()
            self.p.stdout.close()
            self.p.stderr.close()


class MCPServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeStudio)
        cls.url = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        FakeStudio.seen.clear()
        self.mcp = MCP(self.url)
        self.addCleanup(self.mcp.close)

    def handshake(self):
        r = self.mcp.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}})
        self.mcp.notify("notifications/initialized")
        return r

    def test_handshake_ping_and_tools_list(self):
        r = self.handshake()["result"]
        self.assertEqual(r["protocolVersion"], "2025-06-18")
        self.assertEqual(r["serverInfo"]["name"], "kakapo")
        self.assertIn("tools", r["capabilities"])
        self.assertEqual(self.mcp.request("ping")["result"], {})
        tools = {t["name"]: t for t in self.mcp.request("tools/list")["result"]["tools"]}
        self.assertEqual(set(tools), {"list_projects", "get_project", "create_project", "import_audio", "list_intents", "plan_intent",
                                      "run_plan", "job_status", "cancel_job", "licence_report", "export_project",
                                      "list_books", "get_book", "propose_book_workflow"})
        for t in tools.values():
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertTrue(t["description"].endswith("."))
        self.assertIn("changes the project", tools["run_plan"]["description"])
        self.assertIn("write", tools["export_project"]["description"])
        self.assertIn("runs nothing", tools["plan_intent"]["description"])

    def test_an_unknown_protocol_version_gets_ours(self):
        r = self.mcp.request("initialize", {"protocolVersion": "1999-01-01", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
        self.assertEqual(r["result"]["protocolVersion"], "2025-06-18")
        r = self.mcp.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
        self.assertEqual(r["result"]["protocolVersion"], "2024-11-05")

    def test_each_tool(self):
        self.handshake()
        m = self.mcp
        self.assertEqual(m.tool("list_projects")[1][0]["id"], "p-1")
        self.assertEqual(m.tool("get_project", {"project": "p-1"})[1]["name"], "Interview")
        self.assertEqual(m.tool("create_project", {"name": "New one"})[1]["name"], "New one")
        self.assertEqual(FakeStudio.seen[-1], ("POST", "/api/projects", {"name": "New one", "kind": "general"}))

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "talk.wav")
            with open(path, "wb") as f:
                f.write(b"RIFF" + b"\0" * 100)
            err, out = m.tool("import_audio", {"project": "p-1", "path": path, "start_s": 2.5})
        self.assertFalse(err, out)
        self.assertEqual(out["clip"]["id"], "c1")
        method, where, seen = FakeStudio.seen[-1]
        self.assertEqual(where, "/api/projects/p-1/import")
        self.assertTrue(seen["ctype"].startswith("multipart/form-data; boundary="))
        self.assertIn(b'name="file"; filename="talk.wav"', seen["raw"])
        self.assertIn(b'name="start_s"\r\n\r\n2.5', seen["raw"])

        self.assertEqual(m.tool("list_intents", {"project": "p-1", "clip": "c1"})[1][0]["id"], "remove-music")
        self.assertEqual(FakeStudio.seen[-1], ("GET", "/api/intents", {"project": ["p-1"], "clip": ["c1"]}))

        err, plan = m.tool("plan_intent", {"project": "p-1", "intent": "remove-music", "clip": "c1", "params": {}})
        self.assertEqual(plan, PLAN)
        self.assertEqual(FakeStudio.seen[-1][2], {"params": {}, "clip": "c1"})
        self.assertEqual(m.tool("run_plan", {"project": "p-1", "plan": plan})[1], {"job": "j-1"})
        self.assertEqual(FakeStudio.seen[-1], ("POST", "/api/projects/p-1/run", {"plan": PLAN["plan"]}))
        self.assertEqual(m.tool("run_plan", {"project": "p-1", "plan": PLAN["plan"]})[1], {"job": "j-1"})  # the list alone too

        self.assertEqual(m.tool("job_status", {"job": "j-1"})[1]["state"], "running")
        self.assertEqual(m.tool("cancel_job", {"job": "j-1"})[1]["state"], "cancelled")
        self.assertIn("summary", m.tool("licence_report", {"project": "p-1"})[1])

    def test_studio_errors_are_tool_errors(self):
        self.handshake()
        err, text = self.mcp.tool("export_project", {"project": "p-1", "format": "mp3"})
        self.assertTrue(err)
        self.assertEqual(text, "This project uses a model whose licence does not allow commercial use.")
        self.assertEqual(FakeStudio.seen[-1][2], {"format": "mp3"})
        err, text = self.mcp.tool("get_project", {"project": "p-404"})
        self.assertEqual((err, text), (True, "There is no project p-404."))
        err, text = self.mcp.tool("import_audio", {"project": "p-1", "path": "/nonexistent/x.wav"})
        self.assertEqual((err, text), (True, "There is no file at /nonexistent/x.wav."))
        err, text = self.mcp.tool("get_project", {})
        self.assertEqual((err, text), (True, "Give the project."))
        err, text = self.mcp.tool("run_plan", {"project": "p-1", "plan": {**PLAN, "runnable": False}})
        self.assertTrue(err)
        self.assertIn("cannot run", text)
        self.assertNotIn(("POST", "/api/projects/p-1/run"), [s[:2] for s in FakeStudio.seen])

    def test_malformed_requests(self):
        self.handshake()
        m = self.mcp
        m.send_raw("{this is not json")
        r = m.recv()
        self.assertEqual((r["id"], r["error"]["code"]), (None, -32700))
        m.send_raw(json.dumps({"jsonrpc": "2.0", "id": 7}))
        self.assertEqual(m.recv()["error"]["code"], -32600)
        m.send_raw(json.dumps({"id": 8, "method": "ping"}))  # no jsonrpc
        self.assertEqual(m.recv()["error"]["code"], -32600)
        self.assertEqual(m.request("resources/list")["error"]["code"], -32601)
        self.assertEqual(m.request("tools/call", {"name": "bake_bread", "arguments": {}})["error"]["code"], -32602)
        self.assertEqual(m.request("tools/call", {"name": "get_project", "arguments": [1]})["error"]["code"], -32602)
        m.notify("notifications/cancelled", {"requestId": 3})  # no answer to a notification
        self.assertEqual(m.request("ping")["result"], {})  # the next answer is the ping's: the session goes on


class NotRunningTest(unittest.TestCase):
    def test_every_tool_says_the_studio_is_not_running(self):
        url = f"http://127.0.0.1:{free_port()}"
        mcp = MCP(url)
        self.addCleanup(mcp.close)
        mcp.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
        mcp.notify("notifications/initialized")
        args = {"list_projects": {}, "get_project": {"project": "p"}, "create_project": {"name": "x"}, "import_audio": {"project": "p", "path": __file__},
                "list_intents": {"project": "p"}, "plan_intent": {"project": "p", "intent": "i"}, "run_plan": {"project": "p", "plan": PLAN},
                "job_status": {"job": "j"}, "cancel_job": {"job": "j"}, "licence_report": {"project": "p"}, "export_project": {"project": "p"}}
        for name, a in args.items():
            with self.subTest(tool=name):
                err, text = mcp.tool(name, a)
                self.assertTrue(err)
                self.assertEqual(text, f"The studio is not running at {url}; start it with `kakapo studio` and try again.")


if __name__ == "__main__":
    unittest.main()
