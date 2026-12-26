"""kakapo mcp-audio: the studio's typed operations as Model Context Protocol tools for an outside agent, run on
local models by default with no studio running.

    kakapo mcp-audio [--allow DIR ...] [--session NAME] [--keep-loaded] [--allow-remote HOST ...]

Hosted models require both a permitted host for this session and a model named in the call. Automatic selection is local.

JSON-RPC 2.0 over stdio, one message per line (initialize, notifications/initialized, ping, tools/list, tools/call),
answered with the framing of mcp_server.py, which serves the running studio's projects instead.

The tools are made from the operations, not written one by one: for every operation in ops/ (speak_1.json,
transcribe_1.json, ...) that a ready plugin serves here, one tool named after the operation. Its input schema is the
operation's own item schema with its $refs written out, less the request key (the server's), with `out` optional (a
new file in the session folder when left out), plus `model` (the ids of the ready plugins that serve it; default: the
one select.choose picks for what the call asks) and `options` (the [op.options] the plugins declare). A plugin added
later is a new choice, and a new operation a new tool, on the next tools/list, with no change here. What the server
knows of the contracts is their conventions, not their fields: a path is a `$defs/path`; the output field is `out`;
`lang`, `direction` and `voice.refs` say what a call needs when a model is chosen (select.py's needs).

Three tools are the studio's own: list_models, verify (the words heard, the character or word error rate, the voice
similarity, the mood scores and a plain verdict) and join (takes in order, with gaps, into one wav).

Files: every path a call reads or writes must be inside the session folder (<workspace>/mcp-audio/<session>) or a
folder given with --allow; anything else is refused in one sentence. Results name files by path; no audio is returned.

Long calls: with a progressToken in the call's _meta, notifications/progress are sent while the worker runs. One
heavy model is kept loaded at a time (another plugin's worker is stopped before a different one starts) unless
--keep-loaded. Workers are stopped when stdin closes. stdout carries protocol messages only: everything else the
process or its libraries print goes to stderr."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

from kakapo import __version__
from kakapo.mcp_server import INTERNAL_ERROR, INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND, PARSE_ERROR, PROTOCOL_VERSIONS, error, ok

OPS_DIR = Path(__file__).resolve().parent / "ops"
OWN = ("list_models", "verify", "join")
# verify's thresholds: the studio's own where it has them
WORDS_FLAG = 0.25        # books.CHECK_FLAG: a line whose recognised text differs by more than this is flagged
VOICE_SIM = 0.75         # casting/design.CLONE_SIM: CAM++ cosine a neutral clip of a voice must reach
VOICE_SIM_MOOD = 0.70    # casting/design.MOOD_SIM: and a clip in a mood
MOOD_RISE = 0.15         # not the studio's: how far above the reference's own score the asked mood must rise when it is not the top label
MOOD_NAMES = {"fear": "fearful", "surprise": "surprised", "disgust": "disgusted", "calm": "neutral"}  # speak/1's names -> MERaLiON-SER's labels


class Refused(Exception):
    """A call that cannot be made as asked: told to the agent as a tool result with isError, in one sentence."""


class BadArguments(Exception):
    """Arguments that do not fit the tool's schema: a JSON-RPC error (-32602)."""


# ---------------------------------------------------------------- the operations as tools

def operations(ops_dir=OPS_DIR) -> dict:
    """{op name: (contract, schema)} for every operation file with an item schema; the highest version of each name."""
    out = {}
    for f in sorted(Path(ops_dir).glob("*_*.json")):
        try:
            schema = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        contract = schema.get("title") or ""
        if "/" not in contract or "item" not in schema.get("$defs", {}):
            continue
        name, version = contract.split("/", 1)
        if name not in out or int(version) > int(out[name][0].split("/")[1]):
            out[name] = (contract, schema)
    return out


def inline(node, defs, seen=()):
    """A schema node with every local $ref written out (a client need not resolve them); a $ref to itself stops."""
    if isinstance(node, list):
        return [inline(x, defs, seen) for x in node]
    if not isinstance(node, dict):
        return node
    out = {}
    if "$ref" in node:
        name = node["$ref"].rsplit("/", 1)[-1]
        if name in defs and name not in seen:
            out.update(inline(defs[name], defs, seen + (name,)))
    for k, v in node.items():
        if k == "$ref":
            continue
        if k == "properties":
            continue
        out[k] = inline(v, defs, seen) if k in ("items", "additionalProperties", "anyOf", "oneOf", "allOf", "propertyNames") else v
    if "properties" in node:
        out["properties"] = {k: inline(v, defs, seen) for k, v in node["properties"].items()}
    return out


def first_sentence(text: str) -> str:
    text = re.sub(r"\s*(One item of run\.params\.items.*|CONTRACTS\.md section \d+\.?)", "", text or "").strip()
    m = re.match(r"(.+?[.;])(\s|$)", text)
    return (m.group(1) if m else text).rstrip(";") + ("" if (m.group(1) if m else text).endswith(".") else ".")


def option_schema(plugins, contract) -> dict:
    """Keep each provider's constraints together, including incompatible names and ranges."""
    from kakapo.runtime import model_options

    choices = []
    for plugin in plugins:
        fields = model_options.schema(plugin, contract)["properties"]
        props = {name: {k: v for k, v in meta.items() if k in ("type", "default", "minimum", "maximum", "enum")}
                 for name, meta in fields.items()}
        choices.append(dict(title=plugin.id, type="object", properties=props, additionalProperties=False))
    return {"type": "object", "description": "Overrides for this run. Use the settings of the selected model.",
            "anyOf": choices}


def tool_for(name, contract, schema, plugins, default=None, hosts=None) -> dict:
    """The MCP tool of one operation, from its item schema and the plugins that serve it."""
    defs = schema.get("$defs", {})
    item = inline(defs["item"], defs)
    props = {k: v for k, v in item.get("properties", {}).items() if k != "key"}
    required = [k for k in item.get("required", []) if k not in ("key", "out")]
    if "out" in props:
        props["out"] = {**props["out"], "description": (props["out"].get("description", "") + " Where to write: inside the session folder or an allowed one; "
                                                        "default a new file in the session folder.").strip()}
    ids = [p.id for p in plugins]
    props["model"] = {"type": "string", "enum": ids, "description": "Which model makes it" + (f"; default: the one the studio picks for what is asked (now {default})." if default else ".")}
    props["options"] = option_schema(plugins, contract)
    heavy = max((p.variant.memory_gb for p in plugins if p.variant), default=0)
    audio_out = "out" in props
    where = f"Runs {contract} on this computer with one of: {', '.join(ids)}."
    if hosts:
        destinations = ", ".join(f"{pid} sends input to {host}" for pid, host in hosts.items())
        where = f"Runs {contract}. Automatic selection is local. Hosted models require an explicit model choice. {destinations}."
    desc = (f"{first_sentence(schema.get('description', ''))} {where} "
            f"Returns the model's result as the {contract} contract gives it" + (", with each file named by its path (no audio bytes)" if audio_out else "") + ". "
            f"Time: the first call loads the model (up to about {heavy:g} GB of memory, often 10 to 60 s); later calls take seconds, more for long audio.")
    return {"name": name, "title": contract, "description": desc,
            "inputSchema": {"type": "object", "properties": props, "required": required, "additionalProperties": False}}


def own_tools() -> list:
    path = {"type": "string", "description": "An absolute path inside the session folder or an allowed one."}
    take = {"type": "object", "properties": {
        "audio": {**path, "description": "The take to check (a wav or any audio file); " + path["description"]},
        "text": {"type": "string", "description": "What the take should say."},
        "lang": {"type": "string", "description": "The language (BCP-47, e.g. en, zh); default: guessed from the text."},
        "reference": {**path, "description": "The voice it should be in: a clip of that voice. Optional; without it the voice is not checked."},
        "mood": {"type": "string", "description": "The mood asked for (neutral, happy, sad, angry, fear, surprise, disgust, calm). Optional."}},
        "required": ["audio", "text"], "additionalProperties": False}
    return [
        {"name": "list_models", "title": "Models here",
         "description": "List the models (plugins) this computer has: what each serves, whether it is ready, whether it runs here, and its licence in a phrase. Instant.",
         "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
        {"name": "verify", "title": "Check takes",
         "description": "Listen to takes and say whether each is right: the words heard and how far they are from the text, how close the voice is to a reference, "
                        "the mood scores, and a verdict (pass, check, fail) with reasons an agent can act on. Use it before saying a take is done. "
                        "Time: loads a speech recogniser and a mood model on first use (20 to 60 s), then a few seconds per take.",
         "inputSchema": {"type": "object", "properties": {"takes": {"type": "array", "minItems": 1, "items": take, "description": "One or more takes to check."}},
                         "required": ["takes"], "additionalProperties": False}},
        {"name": "join", "title": "Join takes",
         "description": "Join takes in order into one wav, with silence between them. Returns the file's path and length. Instant.",
         "inputSchema": {"type": "object", "properties": {
             "takes": {"type": "array", "minItems": 1, "items": path, "description": "The takes, in order."},
             "gap_s": {"anyOf": [{"type": "number", "minimum": 0}, {"type": "array", "items": {"type": "number", "minimum": 0}}],
                       "description": "Seconds of silence between takes: one number for every gap, or one per gap. Default 0.3."},
             "out": {**path, "description": "Where to write the wav; default a new file in the session folder."}},
             "required": ["takes"], "additionalProperties": False}},
    ]


# ---------------------------------------------------------------- a small validator (the keywords the op schemas use)

def problems(x, s, p="arguments") -> list:
    """What does not fit schema `s` (already inlined), as short phrases; empty when it fits."""
    if not isinstance(s, dict) or not s:
        return []
    errs = []
    t = s.get("type")
    kinds = {"string": str, "number": (int, float), "integer": int, "boolean": bool, "object": dict, "array": list, "null": type(None)}
    if t is not None:
        ts = t if isinstance(t, list) else [t]
        if not any(isinstance(x, kinds[k]) and not (k in ("number", "integer") and isinstance(x, bool)) for k in ts if k in kinds):
            return [f"{p} must be {' or '.join(ts)}"]
    if "const" in s and x != s["const"]:
        errs.append(f"{p} must be {s['const']!r}")
    if "enum" in s and x not in s["enum"]:
        errs.append(f"{p} must be one of {', '.join(map(str, s['enum']))}")
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        for k, bad in (("minimum", x < s.get("minimum", x)), ("maximum", x > s.get("maximum", x)),
                       ("exclusiveMinimum", "exclusiveMinimum" in s and x <= s["exclusiveMinimum"]), ("exclusiveMaximum", "exclusiveMaximum" in s and x >= s["exclusiveMaximum"])):
            if bad:
                errs.append(f"{p} is out of range ({k} {s[k]})")
    if isinstance(x, str):
        if len(x) < s.get("minLength", 0):
            errs.append(f"{p} is too short")
        if "pattern" in s and not re.search(s["pattern"], x):
            errs.append(f"{p} {x[:40]!r} is not in the expected form")
    if isinstance(x, list):
        if len(x) < s.get("minItems", 0):
            errs.append(f"{p} needs at least {s['minItems']} item(s)")
        for i, v in enumerate(x):
            errs += problems(v, s.get("items"), f"{p}[{i}]")
    if isinstance(x, dict):
        errs += [f"{p}.{k} is missing" for k in s.get("required", []) if k not in x]
        props = s.get("properties", {})
        for k, v in x.items():
            if k in props:
                errs += problems(v, props[k], f"{p}.{k}")
            elif s.get("additionalProperties") is False:
                errs.append(f"{p}.{k} is not a field of this tool")
            elif isinstance(s.get("additionalProperties"), dict):
                errs += problems(v, s["additionalProperties"], f"{p}.{k}")
    for key in ("anyOf", "oneOf"):
        if key in s and not any(not problems(x, sub, p) for sub in s[key]):
            errs.append(f"{p} fits none of the allowed forms")
    return errs


# ---------------------------------------------------------------- paths

def path_fields(value, node, defs, field="", out=False):
    """(field, value, is_output) for every value the schema node says is a path ($defs/path); `out` fields are outputs."""
    if not isinstance(node, dict):
        return
    if node.get("$ref", "").endswith("/path"):
        if isinstance(value, str):
            yield field, value, out
        return
    if "$ref" in node:
        yield from path_fields(value, defs.get(node["$ref"].rsplit("/", 1)[-1], {}), defs, field, out)
    if isinstance(value, dict):
        props = node.get("properties", {})
        for k, v in value.items():
            sub = props.get(k, node.get("additionalProperties"))
            yield from path_fields(v, sub, defs, f"{field}.{k}" if field else k, out or (not field and k == "out"))
    elif isinstance(value, list) and isinstance(node.get("items"), dict):
        for i, v in enumerate(value):
            yield from path_fields(v, node["items"], defs, f"{field}[{i}]", out)
    for key in ("anyOf", "oneOf"):
        for sub in node.get(key, []):
            yield from path_fields(value, sub, defs, field, out)


class Places:
    """The folders a call may read and write: the session folder and the --allow folders."""

    def __init__(self, session, allow=()):
        self.session = Path(session).resolve()
        self.session.mkdir(parents=True, exist_ok=True)
        self.roots = [self.session] + [Path(a).expanduser().resolve() for a in allow]
        self.n = 0
        self._lock = threading.Lock()

    def check(self, path, must_exist=False, field="path") -> str:
        p = str(path)
        if p.startswith("file://"):
            p = p[7:]
        if not os.path.isabs(p):
            raise Refused(f"The {field} {path!r} is not an absolute path; give the full path, inside {self.session} or an allowed folder.")
        r = Path(p).resolve()
        if not any(r == root or root in r.parents for root in self.roots):
            raise Refused(f"The {field} {p} is outside the folders this server may use ({', '.join(map(str, self.roots))}); "
                          "put the file in one of them, or start the server with --allow for its folder.")
        if must_exist and not r.is_file():
            raise Refused(f"There is no file at {r} (the {field}).")
        return str(r)

    def new(self, stem, ext="wav") -> str:
        with self._lock:
            while True:
                self.n += 1
                path = self.session / f"{stem}_{self.n:03d}.{ext}"
                if path.parent != self.session:
                    raise Refused("A generated output name must be a single filename.")
                try:
                    path.touch(exist_ok=False)  # reserve across processes sharing a named session
                except FileExistsError:
                    continue
                return str(path)


# ---------------------------------------------------------------- verify's measures (pure)

def words(text) -> list:
    return re.findall(r"[a-z0-9']+", (text or "").lower().replace("’", "'"))


def is_han(text) -> bool:
    letters = re.sub(r"[\W_\d]", "", text or "")
    return bool(letters) and len(re.findall(r"[一-鿿]", letters)) >= 0.5 * len(letters)


def error_rate(text, heard, lang) -> tuple:
    """(rate, unit, what differs): character error rate by sound for Chinese (the studio's line check), word error rate otherwise."""
    import difflib

    if (lang or "").split("-")[0] in ("zh", "yue", "ja") or (not lang and is_han(text)):
        from kakapo.speech_models import sound_error_rate

        return sound_error_rate(text, heard), "characters", []
    a, b = words(text), words(heard)
    m = difflib.SequenceMatcher(None, a, b, autojunk=False)
    edits = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in m.get_opcodes() if tag != "equal")
    diffs = []
    for tag, i1, i2, j1, j2 in m.get_opcodes():
        if tag == "replace":
            diffs.append(f"\"{' '.join(b[j1:j2])}\" for \"{' '.join(a[i1:i2])}\"")
        elif tag == "delete":
            diffs.append(f"\"{' '.join(a[i1:i2])}\" missing")
        elif tag == "insert":
            diffs.append(f"\"{' '.join(b[j1:j2])}\" added")
    return edits / max(len(a), 1), "words", diffs


def verdict(text, heard, rate, unit, diffs, sim=None, mood=None, scores=None, ref_scores=None) -> dict:
    """The verdict on one take: pass, check (look at it: the reasons say what) or fail (make it again), with reasons."""
    fail, check, good = [], [], []
    shown = f"{rate:.0%} of the {unit} different"
    if rate > WORDS_FLAG:
        fail.append(f"the words differ: heard \"{heard}\" ({shown})")
    elif diffs or rate > 0:
        check.append(f"the words nearly match ({shown}): " + ("; ".join(diffs[:4]) if diffs else f"heard \"{heard}\""))
    else:
        good.append("the words match")
    if sim is not None:
        need = VOICE_SIM_MOOD if mood and MOOD_NAMES.get(mood, mood) != "neutral" else VOICE_SIM
        if sim < need:
            fail.append(f"the voice is not the reference's (similarity {sim:.2f}, needs {need:.2f})")
        else:
            good.append(f"the voice matches the reference ({sim:.2f})")
    if mood and scores:
        want = MOOD_NAMES.get(mood, mood)
        top = max(scores, key=scores.get)
        base = (ref_scores or {}).get(want)
        if want not in scores:
            check.append(f"the mood {mood!r} cannot be measured (the mood model hears {', '.join(scores)})")
        elif top == want or (base is not None and scores[want] - base >= MOOD_RISE):
            good.append(f"the mood is heard as {want} ({scores[want]:.2f})")
        else:
            than = f", the reference {base:.2f}" if base is not None else ""
            check.append(f"the mood asked for was {mood}, the take is heard as {top} ({top} {scores[top]:.2f}, {want} {scores[want]:.2f}{than})")
    v = "fail" if fail else "check" if check else "pass"
    nxt = {"fail": "Make it again (another seed, or fix the text or the voice) and verify the new take.",
           "check": "Listen or make another take if the difference matters; the words and voice are within the studio's limits.",
           "pass": "Done."}[v]
    return {"verdict": v, "reasons": fail + check + good, "next": nxt}


# ---------------------------------------------------------------- the server

class Session:
    """What the tools run on: the registry, which plugins are ready, the worker pool, the folders."""

    def __init__(self, places, registry_fn=None, ready_fn=None, pool=None, one_model=True, workspace=None, scorer=None, allow_remote=()):
        from kakapo import config

        self.allow_remote = {host.lower() for host in allow_remote}
        self.places = places
        self.workspace = workspace or config.workspace()
        self._registry_fn = registry_fn
        self._ready_fn = ready_fn
        self._pool = pool
        self.one_model = one_model
        self.run_lock = threading.RLock()
        self._scorer = scorer
        self.registry = None
        self.ready = {}
        self.refresh()

    def refresh(self):
        """Read the plugins again: a plugin added since is a new choice, a new operation a new tool."""
        if self._registry_fn:
            self.registry = self._registry_fn()
        else:
            from kakapo.runtime import registry as rg

            self.registry = rg.load(workspace=self.workspace)
        self.ready = {p.id: self._is_ready(p) for p in self.registry.plugins()}

    def remote_host(self, plugin):
        from kakapo.runtime import remote_config

        host = remote_config.status(self.workspace, plugin)["host"]
        return host if host and host.lower() in self.allow_remote else None

    def _is_ready(self, p) -> bool:
        if p.remote and not self.remote_host(p):
            return False
        if self._ready_fn:
            return bool(self._ready_fn(p))
        from kakapo.runtime import setup as su

        try:
            return bool(su.state(p, self.workspace, discover=False).get("ready"))
        except Exception:
            return False

    def state(self, p) -> dict:
        from kakapo.runtime import setup as su

        try:
            return su.state(p, self.workspace)
        except Exception as ex:
            return {"ready": self.ready.get(p.id, False), "next": {"en": str(ex)}}

    @property
    def pool(self):
        if self._pool is None:
            from kakapo.runtime.pool import Pool

            self._pool = Pool(workspace=self.workspace)
        return self._pool

    def serving(self, contract) -> list:
        return [p for p in self.registry.plugins() if p.variant is not None and self.ready.get(p.id) and p.manifest.serves(contract)
                and (not p.remote or self.remote_host(p))]

    def choose(self, contract, needs=(), model=None):
        """The plugin to run: the one asked for, else the one select.choose picks among the ready ones; and why."""
        plugins = self.serving(contract)
        if model:
            hit = next((p for p in plugins if p.id == model), None)
            if hit is None:
                raise Refused(f"{model} is not a ready model for {contract} here; choose one of: {', '.join(p.id for p in plugins) or 'none'}.")
            if hit.remote:
                return hit, f"Sending input to {self.remote_host(hit)} for {hit.name}, as asked."
            return hit, f"Using {hit.name}, as asked."
        from kakapo import config
        from kakapo.runtime import select

        plugins = [p for p in plugins if not p.remote]
        c = select.choose(contract, needs, plugins, "personal", config.backend(), None, None, {p.id for p in plugins})
        if not c:
            raise Refused(c.reason["en"])
        return c.plugin, c.reason["en"]

    def run(self, plugin, contract, items, options=None, progress=None, cancelled=None):
        """One run on the plugin's worker; with one_model, the other workers are stopped first. progress(frac, stage) while it runs."""
        with self.run_lock:
            if plugin.remote and not self.remote_host(plugin):
                raise Refused("This session does not allow the model's current remote host.")
            po = self.pool
            if self.one_model:
                from kakapo.runtime.pool import slot_of

                for slot, other in list(po.plugins.items()):
                    if slot != slot_of(plugin):
                        po.stop(other)
            done = threading.Event()
            box = {}

            def go():
                try:
                    box["r"] = po.run(plugin, contract, items, options=options)
                except BaseException as ex:  # noqa: BLE001 - handed to the caller's thread
                    box["e"] = ex
                finally:
                    done.set()

            threading.Thread(target=go, daemon=True).start()
            while not done.wait(0.5):
                if cancelled is not None and cancelled.is_set():
                    po.cancel(plugin)
                if progress:
                    pr = po.progress(plugin)
                    if pr:
                        progress(float(pr.get("frac") or 0.0), str(pr.get("stage") or ""))
            if "e" in box:
                raise box["e"]
            return box["r"]

    def scorer(self):
        if self._scorer is None:
            from kakapo.speech_models import Scorer

            self._scorer = Scorer(asr=False)
        return self._scorer

    def stop(self):
        if self._pool is not None:
            self._pool.stop_all()


def needs_of(item) -> list:
    """What a call asks for, as select.choose's needs (the contracts' conventions: lang, direction, voice.refs)."""
    needs = []
    if isinstance(item.get("lang"), str):
        needs.append("lang:" + item["lang"].split("-")[0])
    d = item.get("direction")
    if isinstance(d, dict):
        needs += [k for k, v in d.items() if k != "x" and v not in (None, "", [], {})]
    if isinstance(item.get("voice"), dict) and item["voice"].get("refs"):
        needs.append("voice:clone")
    return needs


class Tools:
    def __init__(self, session: Session):
        self.s = session
        self.counter = 0

    def list(self) -> list:
        self.s.refresh()
        out = []
        for name, (contract, schema) in operations().items():
            plugins = self.s.serving(contract)
            if not plugins:
                continue
            try:
                default = self.s.choose(contract)[0].id
            except Refused:
                default = None
            hosts = {p.id: self.s.remote_host(p) for p in plugins if p.remote}
            out.append(tool_for(name, contract, schema, plugins, default, hosts))
        return own_tools() + out

    def call(self, name, args, progress=None, cancelled=None):
        if name == "list_models":
            return self.list_models()
        if name == "verify":
            return self.verify(args, progress, cancelled)
        if name == "join":
            return self.join(args)
        ops = operations()
        contract, schema = ops[name]
        return self.op(name, contract, schema, args, progress, cancelled)

    # ---------------- the operations
    def op(self, name, contract, schema, args, progress=None, cancelled=None):
        args = dict(args)
        model, options = args.pop("model", None), args.pop("options", {})
        defs = schema.get("$defs", {})
        item = {"key": f"{name}-{int(time.time() * 1000)}", **args}
        out_spec = inline(defs["item"], defs).get("properties", {}).get("out")
        for field, value, is_out in list(path_fields(item, defs["item"], defs)):
            checked = self.s.places.check(value, must_exist=not is_out, field=field)
            set_at(item, field, checked)
        plugin, why = self.s.choose(contract, needs_of(item), model)
        from kakapo.runtime import model_options

        try:
            explicit = model_options.validate(plugin, contract, options)
            options = model_options.resolve(self.s.workspace, plugin, contract, overrides=explicit)
        except ValueError:
            raise BadArguments(f"Check the settings for {plugin.id} in {name}.") from None
        reserved = []
        if out_spec is not None and "out" not in item:
            out = item["out"] = self.default_out(name, out_spec, item, defs)
            reserved = list(out.values()) if isinstance(out, dict) else [out]
        t = time.time()
        try:
            r = self.s.run(plugin, contract, [item], options=options, progress=progress, cancelled=cancelled)
        finally:
            for path in reserved:
                try:
                    if os.stat(path).st_size == 0:  # release unused reservations, never a caller's own file
                        os.unlink(path)
                except FileNotFoundError:
                    pass
        got = (r.get("items") or [{}])[0]
        got.pop("key", None)
        result = {"model": plugin.id, "why": why, "secs": round(time.time() - t, 1), **got}
        if got.get("ok") is False:
            e = got.get("error") or {}
            raise Refused(f"{plugin.name} could not do it ({e.get('code', 'failed')}): {e.get('message', '')}".strip())
        return result

    def default_out(self, name, out_spec, item, defs):
        if out_spec.get("type") == "object" and "propertyNames" in out_spec:
            # one path per name: the names are those listed in the item's array whose items are the same kind (separate/1's stems)
            raw_items = defs["item"].get("properties", {})
            kind = defs["item"]["properties"]["out"].get("propertyNames", {}).get("$ref")
            for k, spec in raw_items.items():
                if spec.get("type") == "array" and spec.get("items", {}).get("$ref") == kind and isinstance(item.get(k), list):
                    return {n: self.s.places.new(f"{name}_{n}") for n in item[k]}
            raise BadArguments("Give `out`: one path per output name.")
        return self.s.places.new(name)

    # ---------------- the studio's own
    def list_models(self):
        self.s.refresh()
        from kakapo.runtime import model_options

        rows = []
        for p in self.s.registry.plugins():
            if p.remote and not self.s.remote_host(p):
                continue
            st = self.s.state(p)
            lic = p.manifest.licence
            phrase = f"{lic.weights}; commercial use {lic.commercial_use}; outputs {lic.outputs}"
            options = {op: schema for op in p.ops
                       if (schema := model_options.schema(p, op))["properties"]}
            if flow := getattr(p.manifest, "book_workflow", None):  # data for Studio's own queue: nothing here can run it
                rows.append({"id": p.id, "name": p.name, "serves": [], "options": {}, "ready": True, "runs_here": False, "licence": phrase,
                             "memory_gb": None, "workflow": {"steps": list(flow.steps), "layers": list(flow.layers), "preview_lines": flow.preview_lines},
                             "state": "A book workflow. Run it in Studio, or propose it with kakapo mcp."})
                continue
            rows.append({"id": p.id, "name": p.name, "serves": p.ops, "options": options, "ready": bool(self.s.ready.get(p.id)),
                         **({"host": self.s.remote_host(p)} if p.remote else {}),
                         "runs_here": p.variant is not None and p.variant.backend != "remote", "licence": phrase,
                         "memory_gb": p.variant.memory_gb if p.variant else None,
                         "state": (st.get("next") or {}).get("en", "")})
        rows.sort(key=lambda r: (not r["ready"], r["id"]))
        return {"models": rows, "session": str(self.s.places.session), "allowed": [str(r) for r in self.s.places.roots]}

    def verify(self, args, progress=None, cancelled=None):
        takes = []
        for i, t in enumerate(args["takes"]):
            t = dict(t)
            t["audio"] = self.s.places.check(t["audio"], must_exist=True, field=f"takes[{i}].audio")
            if t.get("reference"):
                t["reference"] = self.s.places.check(t["reference"], must_exist=True, field=f"takes[{i}].reference")
            t["lang"] = t.get("lang") or ("zh" if is_han(t["text"]) else "en")
            takes.append(t)
        out = [{"audio": t["audio"]} for t in takes]
        notes = []
        step = lambda frac, stage: progress and progress(frac, stage)
        # 1. the words: the recogniser the studio picks for each language
        for lang in sorted({t["lang"] for t in takes}):
            group = [i for i, t in enumerate(takes) if t["lang"] == lang]
            asr, _ = self.s.choose("transcribe/1", [f"lang:{lang.split('-')[0]}"])
            step(0.05, f"hearing the words ({asr.name})")
            r = self.s.run(asr, "transcribe/1", [{"key": f"t{i}", "audio": takes[i]["audio"], "lang": lang.split("-")[0], "words": False} for i in group],
                           progress=lambda f, s: step(0.05 + 0.4 * f, s), cancelled=cancelled)
            for i, got in zip(group, r.get("items") or []):
                heard = " ".join(seg.get("text", "").strip() for seg in got.get("segments") or []).strip() if got.get("ok") else None
                out[i]["heard"] = heard
                out[i]["asr"] = asr.id
                if heard is None:
                    out[i]["error"] = (got.get("error") or {}).get("message", "the recogniser failed")
        # 2. the mood: the take's scores, and the reference's (the voice's usual delivery, which the mood model hears as a mood too)
        moods = [i for i, t in enumerate(takes) if t.get("mood")]
        if moods:
            try:
                ser, _ = self.s.choose("emotion/1")
                files = sorted({takes[i]["audio"] for i in moods} | {takes[i]["reference"] for i in moods if takes[i].get("reference")})
                step(0.5, f"hearing the mood ({ser.name})")
                r = self.s.run(ser, "emotion/1", [{"key": f"e{n}", "audio": f} for n, f in enumerate(files)], progress=lambda f, s: step(0.5 + 0.3 * f, s), cancelled=cancelled)
                score = {f: got.get("scores") for f, got in zip(files, r.get("items") or [])}
                for i in moods:
                    out[i]["mood_scores"] = score.get(takes[i]["audio"])
                    out[i]["reference_mood_scores"] = score.get(takes[i].get("reference"))
            except Refused as ex:
                notes.append(f"The mood was not checked: {ex}")
        # 3. the voice: CAM++ voice prints (speech_models.Scorer; no operation serves them yet)
        refs = [i for i, t in enumerate(takes) if t.get("reference")]
        if refs:
            step(0.85, "comparing the voices (CAM++)")
            try:
                with self.s.run_lock:
                    sc = self.s.scorer()
                    emb = {}
                    for f in {takes[i]["audio"] for i in refs} | {takes[i]["reference"] for i in refs}:
                        emb[f] = sc.emb(f)
                for i in refs:
                    out[i]["similarity"] = round(float(emb[takes[i]["audio"]] @ emb[takes[i]["reference"]]), 3)
            except Exception as ex:  # noqa: BLE001 - the voice is then not checked, and the result says so
                notes.append(f"The voice was not checked: CAM++ could not run here ({type(ex).__name__}: {ex}).")
        for i, t in enumerate(takes):
            o = out[i]
            if o.get("heard") is None:
                o.update(verdict="fail", reasons=[f"the take could not be heard: {o.get('error', 'no words')}"], next="Check the file plays; make it again.")
                continue
            rate, unit, diffs = error_rate(t["text"], o["heard"], t["lang"])
            o["error_rate"], o["error_unit"] = round(rate, 3), unit
            o.update(verdict(t["text"], o["heard"], rate, unit, diffs, o.get("similarity"), t.get("mood"), o.get("mood_scores"), o.get("reference_mood_scores")))
        res = {"takes": out, "passed": sum(o["verdict"] == "pass" for o in out), "to_check": sum(o["verdict"] == "check" for o in out),
               "failed": sum(o["verdict"] == "fail" for o in out)}
        if notes:
            res["notes"] = notes
        return res

    def join(self, args):
        import numpy as np
        import soundfile as sf

        files = [self.s.places.check(p, must_exist=True, field=f"takes[{i}]") for i, p in enumerate(args["takes"])]
        gap = args.get("gap_s", 0.3)
        gaps = list(gap) if isinstance(gap, list) else [gap] * (len(files) - 1)
        if len(gaps) != len(files) - 1:
            raise Refused(f"Give one gap per pair of takes: {len(files) - 1} for {len(files)} takes, or one number.")
        out = self.s.places.check(args["out"], field="out") if args.get("out") else None
        parts, rate = [], None
        for i, f in enumerate(files):
            y, sr = sf.read(f, dtype="float32", always_2d=True)
            y = y.mean(axis=1)
            if rate is None:
                rate = sr
            elif sr != rate:
                import librosa

                y = librosa.resample(y, orig_sr=sr, target_sr=rate)
            parts.append(y)
            if i < len(gaps):
                parts.append(np.zeros(int(round(gaps[i] * rate)), dtype="float32"))
        y = np.concatenate(parts)
        out = out or self.s.places.new("join")
        from kakapo.storage import atomic_output

        with atomic_output(out, suffix=".wav") as tmp:
            sf.write(tmp, y, rate)
        return {"audio": out, "dur": round(len(y) / rate, 2), "sample_rate": rate, "takes": len(files)}


def set_at(obj, field, value):
    """Set a value at a dotted/indexed field path such as voice.refs[0].audio."""
    parts = re.findall(r"[^.\[\]]+|\[\d+\]", field)
    for k in parts[:-1]:
        obj = obj[int(k[1:-1])] if k.startswith("[") else obj[k]
    k = parts[-1]
    if k.startswith("["):
        obj[int(k[1:-1])] = value
    else:
        obj[k] = value


def text_result(value, error=False) -> dict:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1)
    r = {"content": [{"type": "text", "text": text}], "isError": bool(error)}
    if isinstance(value, dict) and not error:
        r["structuredContent"] = value
    return r


class Server:
    """The protocol: requests in on one stream, answers and notifications out on another; a tool call runs on a thread of
    its own, so ping and cancellation are answered while it runs."""

    def __init__(self, tools: Tools, out=None):
        self.tools = tools
        self.out = out or sys.stdout
        self.wlock = threading.Lock()
        self.calls = {}  # request id -> threading.Event (set: cancelled)
        self.threads = []
        self.tool_list = None

    def send(self, msg):
        with self.wlock:
            self.out.write(json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n")
            self.out.flush()

    def handle(self, msg):
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            if isinstance(msg, dict) and "method" not in msg and ("result" in msg or "error" in msg):
                return None
            mid = msg.get("id") if isinstance(msg, dict) and isinstance(msg.get("id"), (str, int)) else None
            return error(mid, INVALID_REQUEST, "Invalid request: a JSON-RPC 2.0 request has jsonrpc \"2.0\" and a method.")
        method, params, mid = msg["method"], msg.get("params"), msg.get("id")
        if params is not None and not isinstance(params, dict):
            return None if "id" not in msg else error(mid, INVALID_PARAMS, "The params must be an object.")
        params = params or {}
        if "id" not in msg:
            if method == "notifications/cancelled":
                ev = self.calls.get(params.get("requestId"))
                if ev is not None:
                    ev.set()
            return None
        try:
            if method == "initialize":
                asked = params.get("protocolVersion")
                version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
                s = self.tools.s.places
                hosts = ", ".join(sorted(self.tools.s.allow_remote))
                policy = f"Named models may send input to {hosts}." if hosts else "Only local models are allowed."
                return ok(mid, {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                                "serverInfo": {"name": "kakapo-audio", "title": "Kakapo audio tools", "version": __version__},
                                "instructions": f"{policy} Files are named by absolute path and must be inside {s.session} "
                                                f"(the session folder; outputs go there by default) or {', '.join(map(str, s.roots[1:])) or 'no other folder'}. "
                                                "After making a take, call verify on it before saying it is done; make it again when the verdict is fail."})
            if method == "ping":
                return ok(mid, {})
            if method == "tools/list":
                self.tool_list = self.tools.list()
                return ok(mid, {"tools": self.tool_list})
            if method == "tools/call":
                return self.call(mid, params)
            return error(mid, METHOD_NOT_FOUND, f"Method not found: {method}")
        except Exception as ex:  # noqa: BLE001 - a bug here must not end the session
            print(f"kakapo mcp-audio: {method} failed: {ex!r}", file=sys.stderr, flush=True)
            return error(mid, INTERNAL_ERROR, "Internal error.")

    def call(self, mid, params):
        name, args = params.get("name"), params.get("arguments") or {}
        tools = self.tool_list or self.tools.list()
        tool = next((t for t in tools if t["name"] == name), None)
        if tool is None:
            self.tool_list = tools = self.tools.list()  # a plugin added since the last list
            tool = next((t for t in tools if t["name"] == name), None)
        if tool is None:
            return error(mid, INVALID_PARAMS, f"Unknown tool: {name}")
        if not isinstance(args, dict):
            return error(mid, INVALID_PARAMS, "The arguments must be an object.")
        bad = problems(args, tool["inputSchema"])
        if bad:
            return error(mid, INVALID_PARAMS, f"Bad arguments for {name}: " + "; ".join(bad[:6]))
        token = (params.get("_meta") or {}).get("progressToken")
        cancelled = threading.Event()
        self.calls[mid] = cancelled
        last = {"p": -1.0, "stage": None}

        def progress(frac, stage):
            if token is None:
                return
            p = round(min(max(frac, 0.0), 0.999) * 100, 1)
            if p <= last["p"] and stage == last["stage"]:
                return
            p = max(p, round(last["p"] + 0.1, 1))
            last.update(p=p, stage=stage)
            self.send({"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progressToken": token, "progress": p, "total": 100, "message": stage}})

        def work():
            try:
                result = text_result(self.tools.call(name, args, progress, cancelled))
            except (Refused, BadArguments) as ex:
                result = text_result(str(ex), error=True)
            except Exception as ex:  # noqa: BLE001 - a failed run is the tool's error, told in a sentence
                print(f"kakapo mcp-audio: {name} failed: {ex!r}", file=sys.stderr, flush=True)
                result = text_result(f"{name} failed: {ex}" if str(ex) else f"{name} failed ({type(ex).__name__}).", error=True)
            finally:
                self.calls.pop(mid, None)
            if not cancelled.is_set():  # a cancelled request is not answered (the protocol's rule)
                self.send(ok(mid, result))

        th = threading.Thread(target=work, daemon=True)
        self.threads.append(th)
        th.start()
        return None

    def serve(self, stdin=None):
        stdin = stdin or sys.stdin
        for line in stdin:
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                self.send(error(None, PARSE_ERROR, "Parse error: the line is not JSON."))
                continue
            for m in (msg if isinstance(msg, list) else [msg]):
                reply = self.handle(m)
                if reply is not None:
                    self.send(reply)
        for th in self.threads:  # stdin closed: let calls being made finish, then stop the workers
            th.join(timeout=600)
        self.tools.s.stop()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kakapo mcp-audio", description="The studio's operations as audio tools for an outside agent (Model Context Protocol over stdio).")
    ap.add_argument("--allow", action="append", default=[], help="a folder the tools may also read and write (repeatable)")
    ap.add_argument("--allow-remote", action="append", default=[], metavar="HOST", help="permit explicitly named models at this host (include port if configured, repeatable)")
    ap.add_argument("--session", default=None, help="the session folder's name under <workspace>/mcp-audio (default: the date and time)")
    ap.add_argument("--keep-loaded", action="store_true", help="keep every model loaded once used (default: one heavy model at a time)")
    a = ap.parse_args(argv)
    proto = os.fdopen(os.dup(1), "w", encoding="utf-8")  # the protocol's stream; fd 1 becomes stderr, so nothing else can write on it
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    sys.stdin.reconfigure(encoding="utf-8")
    from kakapo import config

    folder = config.workspace() / "mcp-audio" / (a.session or time.strftime("%Y%m%d-%H%M%S"))
    places = Places(folder, a.allow)
    print(f"kakapo mcp-audio: session folder {places.session}; allowed {', '.join(map(str, places.roots[1:])) or 'nothing else'}", file=sys.stderr, flush=True)
    session = Session(places, one_model=not a.keep_loaded, allow_remote=a.allow_remote)
    try:
        Server(Tools(session), proto).serve()
    except KeyboardInterrupt:
        session.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
