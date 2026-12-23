"""kakapo mcp-audio (agent_tools.py): the operations as MCP tools, over real pipes, with stand-in plugins (no model)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import wave
from pathlib import Path

from kakapo import agent_tools as at

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / "tests" / "plugins"


def tone(path, secs=1.0, sr=22050):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"\1\0" * int(secs * sr))
    return str(path)


class Client:
    """An MCP client over the server's stdin and stdout, as an agent's host would be."""

    def __init__(self, bundled, session, ws, allow=None):
        env = {**os.environ, "KAKAPO_WORKSPACE": ws, "PYTHONPATH": f"{ROOT / 'src'}{os.pathsep}{ROOT}", "KAKAPO_BACKEND": "mlx"}
        cmd = [sys.executable, str(ROOT / "tests" / "agent_tools_host.py"), bundled, session] + (["--allow", allow] if allow else [])
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env, bufsize=1)
        self.n, self.answers, self.progress = 0, {}, []
        self.cond = threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            msg = json.loads(line)  # every line on stdout is a protocol message
            with self.cond:
                if msg.get("method") == "notifications/progress":
                    self.progress.append(msg["params"])
                else:
                    self.answers[msg.get("id")] = msg
                self.cond.notify_all()

    def send(self, msg):
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def request(self, method, params=None, timeout=30):
        self.n += 1
        i = self.n
        self.send({"jsonrpc": "2.0", "id": i, "method": method, **({"params": params} if params is not None else {})})
        with self.cond:
            if not self.cond.wait_for(lambda: i in self.answers, timeout):
                raise AssertionError(f"no answer to {method}")
            return self.answers.pop(i)

    def call(self, name, args, **meta):
        p = {"name": name, "arguments": args}
        if meta:
            p["_meta"] = meta
        return self.request("tools/call", p)

    def close(self):
        self.proc.stdin.close()
        return self.proc.wait(timeout=30)


class AgentTools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = os.path.realpath(self.tmp.name)
        self.bundled = Path(self.ws) / "bundled"
        for name in ("test.tone", "test.transcribe", "test.enhance"):
            shutil.copytree(PLUGINS / name, self.bundled / name)
        self.session = str(Path(self.ws) / "session")
        self.other = Path(self.ws) / "mine"
        self.other.mkdir()
        self.c = Client(str(self.bundled), self.session, self.ws, allow=str(self.other))
        r = self.c.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}})
        self.init = r["result"]
        self.c.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def tearDown(self):
        if self.c.proc.poll() is None:
            self.c.close()
        self.tmp.cleanup()

    def tools(self):
        return {t["name"]: t for t in self.c.request("tools/list")["result"]["tools"]}

    def test_initialize_answers_the_clients_version_when_it_is_one_served(self):
        self.assertEqual(self.init["protocolVersion"], "2025-06-18")
        self.assertIn("tools", self.init["capabilities"])
        self.assertEqual(self.c.request("initialize", {"protocolVersion": "2024-11-05"})["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(self.c.request("initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(self.c.request("ping")["result"], {})
        self.assertEqual(self.c.request("resources/list")["error"]["code"], -32601)

    def test_one_tool_per_served_operation_plus_the_studios_three(self):
        t = self.tools()
        self.assertEqual(sorted(t), ["enhance", "join", "list_models", "speak", "transcribe", "verify"])  # no plugin here serves separate, chat, ...
        for tool in t.values():
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertTrue(tool["description"])

    def test_a_tools_schema_follows_its_operations_item_schema(self):
        op = json.loads((ROOT / "src/kakapo/ops/speak_1.json").read_text())["$defs"]["item"]
        s = self.tools()["speak"]["inputSchema"]
        self.assertEqual(set(s["properties"]) - {"model", "options"}, set(op["properties"]) - {"key"})
        self.assertEqual(sorted(s["required"]), ["lang", "text"])  # key is the server's, out is optional
        self.assertEqual(s["properties"]["model"]["enum"], ["test.tone"])
        self.assertNotIn("$ref", json.dumps(s))  # written out for clients that do not resolve references
        self.assertEqual(s["properties"]["voice"]["properties"]["refs"]["items"]["required"], ["audio"])

    def test_a_call_runs_the_operation_and_names_its_file_in_the_session_folder(self):
        r = self.c.call("speak", {"text": "slow hello there", "lang": "en"}, progressToken="tok")["result"]
        self.assertFalse(r["isError"], r)
        got = r["structuredContent"]
        self.assertEqual(got["model"], "test.tone")
        self.assertTrue(got["audio"]["uri"].startswith(os.path.realpath(self.session)))
        self.assertTrue(os.path.isfile(got["audio"]["uri"]))
        self.assertNotIn("key", got)
        self.assertTrue(self.c.progress and all(p["progressToken"] == "tok" for p in self.c.progress))
        values = [p["progress"] for p in self.c.progress]
        self.assertEqual(values, sorted(set(values)))  # increasing, as the protocol asks
        # a path in a folder given with --allow is used as given
        r = self.c.call("enhance", {"audio": got["audio"]["uri"], "out": str(self.other / "clean.wav")})["result"]
        self.assertFalse(r["isError"], r)

    def test_an_added_plugin_is_a_choice_with_no_code(self):
        self.assertEqual(self.tools()["speak"]["inputSchema"]["properties"]["model"]["enum"], ["test.tone"])
        dest = self.bundled / "test.tone2"
        shutil.copytree(PLUGINS / "test.tone", dest)
        toml = dest / "plugin.toml"
        toml.write_text(toml.read_text().replace('id = "test.tone"', 'id = "test.tone2"').replace('name = "Test Tone"', 'name = "Test Tone 2"'))
        self.assertEqual(self.tools()["speak"]["inputSchema"]["properties"]["model"]["enum"], ["test.tone", "test.tone2"])
        r = self.c.call("speak", {"text": "hi", "lang": "en", "model": "test.tone2"})["result"]
        self.assertEqual(r["structuredContent"]["model"], "test.tone2")

    def test_a_path_outside_the_allowed_folders_is_refused(self):
        r = self.c.call("enhance", {"audio": "/etc/hosts"})["result"]
        self.assertTrue(r["isError"])
        self.assertIn("outside the folders this server may use", r["content"][0]["text"])
        r = self.c.call("speak", {"text": "hi", "lang": "en", "out": "/tmp/../etc/x.wav"})["result"]
        self.assertTrue(r["isError"])
        r = self.c.call("join", {"takes": ["relative.wav"]})["result"]
        self.assertIn("not an absolute path", r["content"][0]["text"])

    def test_unknown_tools_and_bad_arguments_are_protocol_errors(self):
        e = self.c.call("make_coffee", {})["error"]
        self.assertEqual((e["code"], e["message"]), (-32602, "Unknown tool: make_coffee"))
        e = self.c.call("speak", {"text": 5, "lang": "en"})["error"]
        self.assertEqual(e["code"], -32602)
        self.assertIn("arguments.text must be string", e["message"])
        e = self.c.call("speak", {"text": "hi"})["error"]
        self.assertIn("arguments.lang is missing", e["message"])
        e = self.c.call("speak", {"text": "hi", "lang": "en", "colour": "red"})["error"]
        self.assertIn("not a field", e["message"])
        e = self.c.call("speak", {"text": "hi", "lang": "en", "model": "someone.else"})["error"]
        self.assertIn("must be one of", e["message"])
        r = self.c.call("speak", {"text": "fail this", "lang": "en"})["result"]  # the model's own failure: a tool error in a sentence
        self.assertTrue(r["isError"])
        self.assertIn("could not do it", r["content"][0]["text"])
        self.assertEqual(list(Path(self.session).glob("speak_*.wav")), [])

    def test_join_and_list_models_and_the_workers_stop_when_stdin_closes(self):
        a, b = tone(Path(self.session) / "a.wav", 1.0), tone(self.other / "b.wav", 0.5)
        r = self.c.call("join", {"takes": [a, b], "gap_s": 0.5})["result"]["structuredContent"]
        self.assertAlmostEqual(r["dur"], 2.0, places=2)
        self.assertTrue(r["audio"].startswith(os.path.realpath(self.session)))
        m = self.c.call("list_models", {})["result"]["structuredContent"]
        self.assertEqual({x["id"] for x in m["models"]}, {"test.tone", "test.transcribe", "test.enhance"})
        self.assertTrue(all(x["ready"] and x["runs_here"] for x in m["models"]))
        self.c.call("speak", {"text": "hello", "lang": "en"})
        self.assertEqual(self.c.close(), 0)


class SessionPolicy(unittest.TestCase):
    def test_reserved_outputs_do_not_collide_in_a_reused_session(self):
        with tempfile.TemporaryDirectory() as d:
            first = Path(d) / "speak_001.wav"
            first.write_bytes(b"keep")
            a, b = at.Places(d), at.Places(d)
            paths = [a.new("speak"), a.new("speak"), b.new("speak")]
            self.assertEqual(len(set(paths)), 3)
            self.assertEqual(first.read_bytes(), b"keep")

    def test_hosted_speech_requires_a_named_model_and_an_allowed_destination(self):
        from kakapo.runtime import registry

        with tempfile.TemporaryDirectory() as d:
            config = Path(d) / "work/remote.json"
            config.parent.mkdir()
            pid = "generic.http-speech"
            config.write_text(json.dumps({"plugins": {pid: {"base_url": "https://speech.example:8123/v1"}}}))
            reg = registry.load(workspace=d)
            args = dict(workspace=d, registry_fn=lambda: reg, ready_fn=lambda p: p.id == pid)
            places = at.Places(Path(d) / "output")
            local = at.Session(places, **args)
            self.assertFalse(local.serving("speak/1"))
            self.assertNotIn(pid, json.dumps(at.Tools(local).list_models()))
            with self.assertRaises(at.Refused):
                local.choose("speak/1", model=pid)
            allowed = at.Session(places, allow_remote=["speech.example:8123"], **args)
            self.assertIn("speech.example:8123", next(t for t in at.Tools(allowed).list() if t["name"] == "speak")["description"])
            with self.assertRaises(at.Refused):
                allowed.choose("speak/1")
            plugin, reason = allowed.choose("speak/1", model=pid)
            self.assertIn("speech.example:8123", reason)
            config.write_text(json.dumps({"plugins": {pid: {"base_url": "https://other.example/v1"}}}))
            with self.assertRaises(at.Refused):
                allowed.run(plugin, "speak/1", [])


class Verdicts(unittest.TestCase):
    def test_the_words_the_voice_and_the_mood(self):
        rate, unit, diffs = at.error_rate("Then who left the lantern burning?", "It is only the wind.", "en")
        v = at.verdict("Then who left the lantern burning?", "It is only the wind.", rate, unit, diffs, sim=0.81)
        self.assertEqual(v["verdict"], "fail")
        self.assertIn('the words differ: heard "It is only the wind."', v["reasons"][0])
        rate, unit, diffs = at.error_rate("My grandmother used to leave it there for my father.", "My grandfather used to leave it there for my father.", "en")
        self.assertEqual((unit, diffs), ("words", ['"grandfather" for "grandmother"']))
        v = at.verdict("", "", rate, unit, diffs, sim=0.8)
        self.assertEqual(v["verdict"], "check")
        v = at.verdict("", "", 0.0, "words", [], sim=0.5)
        self.assertEqual(v["verdict"], "fail")
        self.assertIn("the voice is not the reference's (similarity 0.50, needs 0.75)", v["reasons"])
        v = at.verdict("", "", 0.0, "words", [], sim=0.72, mood="angry", scores={"neutral": 0.7, "angry": 0.1}, ref_scores={"angry": 0.08})
        self.assertEqual(v["verdict"], "check")  # 0.72 passes the mood clip's 0.70; the mood is a reason to look, not a failure
        self.assertIn("the mood asked for was angry, the take is heard as neutral", v["reasons"][0])
        v = at.verdict("", "", 0.0, "words", [], mood="fear", scores={"neutral": 0.5, "fearful": 0.4}, ref_scores={"fearful": 0.1})
        self.assertEqual(v["verdict"], "pass")  # risen well above the voice's usual delivery

    def test_paths_are_found_from_the_schema(self):
        schema = json.loads((ROOT / "src/kakapo/ops/separate_1.json").read_text())
        item = {"audio": "/a.wav", "stems": ["speech"], "out": {"speech": "/b.wav"}}
        self.assertEqual(sorted(at.path_fields(item, schema["$defs"]["item"], schema["$defs"])), [("audio", "/a.wav", False), ("out.speech", "/b.wav", True)])


if __name__ == "__main__":
    unittest.main()
