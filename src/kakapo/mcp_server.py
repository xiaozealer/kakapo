"""kakapo mcp: the studio's projects, intents, plans and jobs as tools another program can call (Model Context Protocol).

    kakapo mcp [--url http://127.0.0.1:8770]
    kakapo mcp --context '{"workspace":"timeline","project":"p-123456","clip":"c1"}'

With --context the session is restricted to approval-only proposals for that exact selection, and a few read tools.
Without it legacy project tools remain available, alongside proposals for the Studio workspace. propose_book_workflow
proposes a workflow run for any book: like every studio_ tool, it only waits for the user's approval in Studio.

JSON-RPC 2.0 over stdio, one message per line, as the protocol's stdio transport says: initialize,
notifications/initialized, ping, tools/list and tools/call. Every tool talks to a running studio over its HTTP API on this
computer (start it with `kakapo studio`); nothing here loads a model or touches a project's files itself. Standard
library only. Nothing but protocol messages is written to stdout; notes go to stderr.

Tools that change the project or write a file (run_plan, export_project) say so in their descriptions, so a client can
ask its user first. plan_intent runs nothing: it returns the plan and its preview, to be shown and approved."""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid

from kakapo import __version__, mcp_actions
from kakapo.mcp_actions import ToolError

DEFAULT_URL = "http://127.0.0.1:8770"
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")  # newest first; the client's is echoed when it is one of these
TIMEOUT = 120

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# ---------------------------------------------------------------- talking to the studio

class Studio:
    def __init__(self, url: str):
        self.url = url.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # the studio is on this computer: never via a proxy
        self.local = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def not_running(self) -> str:
        return f"The studio is not running at {self.url}; start it with `kakapo studio` and try again."

    def request(self, method: str, path: str, body=None, data: bytes | None = None, content_type: str | None = None):
        headers = {"Accept": "application/json"}
        if body is not None:
            data, content_type = json.dumps(body).encode(), "application/json"
        if content_type:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        try:
            opener = self.local if path.startswith("/api/actions/") else self.opener
            with opener.open(req, timeout=3 if path == "/api/actions/list" else TIMEOUT) as r:
                raw = r.read()
        except urllib.error.HTTPError as ex:
            raw = ex.read()
            try:
                detail = json.loads(raw).get("detail")
            except Exception:
                detail = None
            if isinstance(detail, list):  # FastAPI's validation errors
                detail = "; ".join(str(d.get("msg", d)) if isinstance(d, dict) else str(d) for d in detail)
            raise ToolError(str(detail) if detail else f"The studio answered {ex.code} {ex.reason}.") from None
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as ex:
            reason = getattr(ex, "reason", ex)
            if isinstance(reason, TimeoutError) or isinstance(ex, TimeoutError):
                raise ToolError(f"The studio at {self.url} did not answer in time.") from None
            raise ToolError(self.not_running()) from None
        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except ValueError:
            raise ToolError("The studio's answer was not JSON; is something else running at " + self.url + "?") from None

    def upload(self, path: str, fields: dict) -> tuple[bytes, str]:
        boundary = "vs-" + uuid.uuid4().hex
        parts = []
        for k, v in fields.items():
            if v is None:
                continue
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        name = os.path.basename(path).replace('"', "")
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        with open(path, "rb") as f:
            content = f.read()
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                     f"Content-Type: {ctype}\r\n\r\n".encode() + content + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def q(s) -> str:
    return urllib.parse.quote(str(s), safe="")


# ---------------------------------------------------------------- the tools

def _s(desc, **extra):
    return {"type": "string", "description": desc, **extra}


PROJECT = _s("The project's id, as list_projects gives it.")
BOOK = _s("The book's id, as list_books gives it.")
TOOLS = [
    {"name": "list_projects", "description": "List the studio's projects with their ids, names, kinds and lengths.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "get_project", "description": "Get one project: its tracks and clips, with each clip's start and length in seconds.",
     "inputSchema": {"type": "object", "properties": {"project": PROJECT}, "required": ["project"], "additionalProperties": False}},
    {"name": "create_project", "description": "Create a new, empty project and return it.",
     "inputSchema": {"type": "object", "properties": {"name": _s("The project's name."),
                                                      "kind": _s("What the project is for.", enum=["general", "audiobook"], default="general")},
                     "required": ["name"], "additionalProperties": False}},
    {"name": "import_audio", "description": "Import an audio or video file from this computer into a project (adds a clip; a video becomes the project's reference).",
     "inputSchema": {"type": "object", "properties": {"project": PROJECT, "path": _s("The file's absolute path on this computer."),
                                                      "track": _s("The id of the track to put the clip on; a new track when left out."),
                                                      "start_s": {"type": "number", "minimum": 0, "description": "Where the clip starts, in seconds."}},
                     "required": ["project", "path"], "additionalProperties": False}},
    {"name": "list_intents", "description": "List the tasks the studio can do for a project (and a clip), with the parameters each takes.",
     "inputSchema": {"type": "object", "properties": {"project": PROJECT, "clip": _s("A clip id, to list only the tasks that apply to it.")},
                     "required": ["project"], "additionalProperties": False}},
    {"name": "plan_intent", "description": "Plan a task and return the plan with a plain-language preview of each step; this runs nothing.",
     "inputSchema": {"type": "object", "properties": {"project": PROJECT, "intent": _s("The task's id, as list_intents gives it."),
                                                      "clip": _s("The clip the task works on, when it needs one."),
                                                      "params": {"type": "object", "description": "The task's parameters by name.", "additionalProperties": True}},
                     "required": ["project", "intent"], "additionalProperties": False}},
    {"name": "run_plan", "description": "Run a plan exactly as plan_intent returned it; this changes the project (new clips, takes or tracks), so ask the user first. Returns the job id.",
     "inputSchema": {"type": "object", "properties": {"project": PROJECT,
                                                      "plan": {"description": "What plan_intent returned: the whole answer or its plan list.",
                                                               "anyOf": [{"type": "object"}, {"type": "array", "items": {"type": "object"}}]}},
                     "required": ["project", "plan"], "additionalProperties": False}},
    {"name": "job_status", "description": "Get a job's state and progress, step by step.",
     "inputSchema": {"type": "object", "properties": {"job": _s("The job id run_plan returned.")}, "required": ["job"], "additionalProperties": False}},
    {"name": "cancel_job", "description": "Stop a job that is queued or running, and return its state.",
     "inputSchema": {"type": "object", "properties": {"job": _s("The job id run_plan returned.")}, "required": ["job"], "additionalProperties": False}},
    {"name": "licence_report", "description": "Report which models made each part of a project and what their licences allow.",
     "inputSchema": {"type": "object", "properties": {"project": PROJECT}, "required": ["project"], "additionalProperties": False}},
    {"name": "export_project", "description": "Mix the project down and write it to an audio file on this computer, so ask the user first; returns the file's path.",
     "inputSchema": {"type": "object", "properties": {"project": PROJECT, "format": _s("The file format.", enum=["wav", "mp3"], default="wav"),
                                                      "channels": {"type": "integer", "enum": [1, 2], "description": "1 for mono, 2 for stereo."}},
                     "required": ["project"], "additionalProperties": False}},
    {"name": "list_books", "description": "List the studio's books with their ids, titles, authors and chapter counts.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "get_book", "description": "List one book's chapters: numbers, titles, whether they are included, and recording progress.",
     "inputSchema": {"type": "object", "properties": {"book": BOOK}, "required": ["book"], "additionalProperties": False}},
    {"name": "propose_book_workflow",
     "description": "Propose an installed book workflow for chapters of a book. Nothing runs until the user approves it in Studio.",
     "inputSchema": {"type": "object", "properties": {
         "book": BOOK, "message": mcp_actions.MESSAGE,
         "mode": _s("preview: only the opening of one chapter. produce: complete the chapters.", enum=["preview", "produce"]),
         "workflow": _s("The workflow's plugin id, as studio_list_plugins gives it. Optional when only one is installed."),
         "chapters": {"type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 1, "maxItems": 100,
                      "description": "Included chapter numbers in reading order. Leave out with whole_book."},
         "whole_book": {"type": "boolean", "default": False, "description": "Produce every included chapter instead of a list."},
         "brief": _s("The user's own creative direction, if they gave any.", maxLength=1000),
         "layers": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 3,
                    "description": "Backing layers from the workflow's list. All of them when left out."}},
         "required": ["book", "message", "mode"], "additionalProperties": False}},
]
NAMES = {t["name"] for t in TOOLS}


def need(args, key, kind=str):
    v = args.get(key)
    if v is None or (kind is str and (not isinstance(v, str) or not v.strip())):
        raise ToolError(f"Give the {key}.")
    if not isinstance(v, kind):
        raise ToolError(f"The {key} is not the right kind of value.")
    return v


def _book(studio, bid):
    b = studio.request("GET", f"/api/books/{q(bid)}")
    return {"id": b.get("id"), "title": b.get("title"), "author": b.get("author"),
            "chapters": [{**{k: c.get(k) for k in ("n", "title", "include")}, "state": (c.get("progress") or {}).get("state")}
                         for c in b.get("chapters") or ()]}


def _propose_workflow(studio, args):
    """The scoped proposal for a book the client names. Studio checks every value again and holds the approval."""
    bid, chapters, whole = need(args, "book"), args.get("chapters"), args.get("whole_book") is True
    if whole == bool(chapters):
        raise ToolError("Give the chapters or set whole_book, not both.")
    if whole:
        chapters = [c["n"] for c in _book(studio, bid)["chapters"] if c["include"]]
    if not isinstance(chapters, list) or not chapters or not all(type(n) is int for n in chapters):
        raise ToolError("Give the chapters as numbers.")
    context = {"workspace": "script", "book": bid, "chapter": chapters[0]}
    where = f"chapter {chapters[0]} of this book"
    if whole or len(chapters) > 1:
        context["enhance"] = "book"
        where += " with the scope set to the entire book"
    asked = {k: v for k, v in args.items() if k != "book" and v is not None}
    return mcp_actions.Proposals(studio, context, where).call(mcp_actions.RUN, asked)


def call_tool(studio: Studio, name: str, args: dict):
    if name == "list_books":
        return {"books": [{k: b.get(k) for k in ("id", "title", "author", "chapters")}
                          for b in studio.request("GET", "/api/books").get("books") or ()]}
    if name == "get_book":
        return _book(studio, need(args, "book"))
    if name == "propose_book_workflow":
        return _propose_workflow(studio, args)
    if name == "list_projects":
        return studio.request("GET", "/api/projects")
    if name == "get_project":
        return studio.request("GET", f"/api/projects/{q(need(args, 'project'))}")
    if name == "create_project":
        return studio.request("POST", "/api/projects", {"name": need(args, "name"), "kind": args.get("kind") or "general"})
    if name == "import_audio":
        pid = need(args, "project")
        path = os.path.abspath(os.path.expanduser(need(args, "path")))
        if not os.path.isfile(path):
            raise ToolError(f"There is no file at {path}.")
        start = args.get("start_s")
        data, ctype = studio.upload(path, {"track": args.get("track"), "start_s": None if start is None else str(start)})
        return studio.request("POST", f"/api/projects/{q(pid)}/import", data=data, content_type=ctype)
    if name == "list_intents":
        query = {"project": need(args, "project")}
        if args.get("clip"):
            query["clip"] = args["clip"]
        return studio.request("GET", "/api/intents?" + urllib.parse.urlencode(query))
    if name == "plan_intent":
        pid, intent = need(args, "project"), need(args, "intent")
        params = args.get("params") or {}
        if not isinstance(params, dict):
            raise ToolError("The params are an object of values by name.")
        body = {"params": params}
        if args.get("clip"):
            body["clip"] = args["clip"]
        return studio.request("POST", f"/api/projects/{q(pid)}/intents/{q(intent)}/plan", body)
    if name == "run_plan":
        pid, plan = need(args, "project"), args.get("plan")
        if isinstance(plan, dict):
            if plan.get("runnable") is False:
                raise ToolError("This plan cannot run yet: its preview says which model is missing.")
            plan = plan.get("plan")
        if not isinstance(plan, list) or not plan:
            raise ToolError("Give the plan as plan_intent returned it.")
        return studio.request("POST", f"/api/projects/{q(pid)}/run", {"plan": plan})
    if name == "job_status":
        return studio.request("GET", f"/api/jobs/{q(need(args, 'job'))}")
    if name == "cancel_job":
        return studio.request("POST", f"/api/jobs/{q(need(args, 'job'))}/cancel")
    if name == "licence_report":
        return studio.request("GET", f"/api/projects/{q(need(args, 'project'))}/licence")
    if name == "export_project":
        body = {"format": args.get("format") or "wav"}
        if args.get("channels") is not None:
            body["channels"] = args["channels"]
        return studio.request("POST", f"/api/projects/{q(need(args, 'project'))}/export", body)
    raise KeyError(name)


# ---------------------------------------------------------------- the protocol

def text_result(value, error=False) -> dict:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1)
    return {"content": [{"type": "text", "text": text}], "isError": bool(error)}


class Server:
    def __init__(self, studio: Studio, context=None):
        self.studio = studio
        self.scoped = context is not None
        self.proposals = mcp_actions.Proposals(studio, context)

    def handle(self, msg):
        """The response to one message (a dict), or None for a notification."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            mid = msg.get("id") if isinstance(msg, dict) and isinstance(msg.get("id"), (str, int)) else None
            if isinstance(msg, dict) and "method" not in msg and ("result" in msg or "error" in msg):
                return None  # a response to something we never asked: nothing to answer
            return error(mid, INVALID_REQUEST, "Invalid request: a JSON-RPC 2.0 request has jsonrpc \"2.0\" and a method.")
        method, params = msg["method"], msg.get("params")
        notification = "id" not in msg
        mid = msg.get("id")
        if params is not None and not isinstance(params, dict):
            return None if notification else error(mid, INVALID_PARAMS, "The params must be an object.")
        params = params or {}
        if notification:
            return None  # notifications/initialized, notifications/cancelled and the rest need no answer
        try:
            if method == "initialize":
                asked = params.get("protocolVersion")
                version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
                instructions = ("studio_ tools read public facts or propose changes. The user must inspect and approve every change inside Studio. "
                                "studio_list_plugins finds installed plugins; studio_search_plugin_marketplace goes online, so use it only when asked.")
                if not self.scoped:
                    instructions += (" Plan legacy tasks with plan_intent and show the user the preview before run_plan. "
                                     "run_plan and export_project change the project or write a file.")
                return ok(mid, {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                                "serverInfo": {"name": "kakapo", "title": "Kakapo", "version": __version__},
                                "instructions": instructions})
            if method == "ping":
                return ok(mid, {})
            if method == "tools/list":
                return ok(mid, {"tools": ([] if self.scoped else TOOLS) + self.proposals.tools()})
            if method == "tools/call":
                name, args = params.get("name"), params.get("arguments", {})
                if not isinstance(name, str) or (not name.startswith("studio_") and (self.scoped or name not in NAMES)):
                    return error(mid, INVALID_PARAMS, "Unknown tool.")
                if not isinstance(args, dict):
                    return error(mid, INVALID_PARAMS, "The arguments must be an object.")
                try:
                    result = self.proposals.call(name, args) if name.startswith("studio_") else call_tool(self.studio, name, args)
                    return ok(mid, text_result(result))
                except ToolError as ex:
                    return ok(mid, text_result(str(ex), error=True))
            return error(mid, METHOD_NOT_FOUND, f"Method not found: {method}")
        except Exception as ex:  # a bug here must not end the session
            print(f"kakapo mcp: {method} failed: {ex!r}", file=sys.stderr, flush=True)
            return error(mid, INTERNAL_ERROR, "Internal error.")

    def handle_line(self, line: str):
        """The response to one line of input (a dict, a list for a batch, or None)."""
        try:
            msg = json.loads(line)
        except ValueError:
            return error(None, PARSE_ERROR, "Parse error: the line is not JSON.")
        if isinstance(msg, list):  # a batch (2025-03-26); answered element by element
            if not msg:
                return error(None, INVALID_REQUEST, "Invalid request: an empty batch.")
            out = [r for r in (self.handle(m) for m in msg) if r is not None]
            return out or None
        return self.handle(msg)

    def serve(self, stdin=None, stdout=None):
        stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
        for line in stdin:
            if not line.strip():
                continue
            reply = self.handle_line(line)
            if reply is not None:
                stdout.write(json.dumps(reply, ensure_ascii=False, separators=(",", ":")) + "\n")
                stdout.flush()


def ok(mid, result):
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def error(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kakapo mcp", description="The studio as Model Context Protocol tools over stdio, for an outside agent.")
    ap.add_argument("--url", default=os.environ.get("KAKAPO_URL", DEFAULT_URL), help=f"the running studio (default {DEFAULT_URL})")
    ap.add_argument("--context", metavar="JSON",
                    help='Restrict this session to in-app proposals for a fixed selection, e.g. {"workspace":"voices"}.')
    a = ap.parse_args(argv)
    if a.context is not None:
        if not mcp_actions.local(a.url):
            ap.error("--context requires a local Studio on localhost or 127.0.0.1")
        try:
            a.context = mcp_actions.parse_context(a.context)
        except ValueError:
            ap.error("--context must be a JSON object containing only Studio selection fields")
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    target = a.url if mcp_actions.local(a.url) else "the configured endpoint"
    print(f"kakapo mcp: serving tools for the studio at {target}", file=sys.stderr, flush=True)
    try:
        Server(Studio(a.url), context=a.context).serve()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
