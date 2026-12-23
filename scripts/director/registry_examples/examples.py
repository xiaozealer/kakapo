"""Publish only validated, model-facing decisions from the synthetic replay."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Only synthetic legacy contract fixtures use the schema-only wire format.
BASELINE = "schema-only"
SCHEMA_ONLY = {BASELINE}
SPLITS = ("train", "eval")
LANGUAGES = ("en", "zh")


def wire(obj):
    """Match assistant/1 serialization, including escaped chat template delimiters."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c").replace(">", r"\u003e")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def schema_hash(menu):
    definition = {key: menu[key] for key in ("contract", "max_steps", "actions")}
    payload = json.dumps(definition, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)
    return digest(payload.encode())


def identity(prompt):
    key = unicodedata.normalize("NFKC", prompt).casefold()
    normalized = "".join(c for c in key if c.isalnum() or c in "+-%")
    return digest(normalized.encode())


def _requests(obj):
    """Read only user-side text, including serialized native turns, from an optional prior draft."""
    if isinstance(obj, str):
        if obj.lstrip().startswith(("{", "[")):
            try:
                yield from _requests(json.loads(obj))
                return
            except ValueError:
                pass
        if obj.strip():
            yield obj
    if isinstance(obj, list):
        for element in obj:
            yield from _requests(element)
    if isinstance(obj, dict):
        if obj.get("role") in {"assistant", "system", "tool"}:
            return
        for key in ("goal", "message", "messages", "user_turns", "user", "text", "content", "prompt", "trace", "request"):
            if key in obj:
                yield from _requests(obj[key])


def blocked_prompts(files):
    return {identity(text) for path in files for obj in read_rows(path) for text in _requests(obj)}


def read_rows(path):
    with Path(path).open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def families():
    lines = (HERE / "families.txt").read_text(encoding="utf-8").splitlines()
    index = {int(k): v for k, v in (line.split(". ", 1) for line in lines)}
    if len(set(index.values())) != len(lines) or list(index) != list(range(1, len(lines) + 1)):
        raise ValueError("Duplicate or missing migration family")
    return index


def routes(answer):
    if answer.get("name") == "control":
        return {"ui." + answer["arguments"]["command"]}
    if answer.get("name") == "plan":
        return {"tool." + call["op"] for call in answer["arguments"]["steps"]}
    return set()


def function_report(rows, mode):
    """Measure discovery of scripted calls separately from reply-only turns."""
    offers, used = set(), set()
    counts = {lang: dict(requests=0, first_menu=0, lookups=0, max_lookups=0) for lang in LANGUAGES}
    for row in rows:
        offers.update(a["id"] for a in row["menu"]["actions"])
        targets = routes(row["answer"])
        if not targets:
            continue
        used.update(r.removeprefix("tool.") for r in targets if r.startswith("tool."))
        stats = counts[row["lang"]]
        searches = row["searches"]
        stats["requests"] += 1
        stats["first_menu"] += int(searches == 0)
        stats["lookups"] += searches
        stats["max_lookups"] = max(stats["max_lookups"], searches)
    return dict(mode=mode, by_language=counts, operations_without_cases=sorted(offers - used))


_CONFIDENTIAL = {"path", "filepath", "local_path", "access_token", "token", "url", "uri", "approval",
                 "ticket", "revision", "cookie", "password", "api_key", "secret", "authorization",
                 "filename", "session_token", "bearer", "credential", "credentials", "directory", "root"}
_LOCAL = re.compile(r"(?i)(?:https?://|file://|/Users/|/private/|/home/|/tmp/|/var/|/Volumes/|~/|/api/|[a-z]:\\|"
                    r"(?<!\w)[0-9a-f]{32,}(?!\w)|data:(?:audio|video|application|image)/|bearer\s+[a-z0-9._~-]{12,})")


def public(data):
    """Fail closed if a changed fixture or schema supplies local handles or personal paths."""
    if isinstance(data, dict):
        keys = {re.sub(r"([a-z])([A-Z])", r"\1_\2", key).casefold() for key in data}
        return not _CONFIDENTIAL.intersection(keys) and all(public(k) and public(v) for k, v in data.items())
    if isinstance(data, list):
        return all(public(v) for v in data)
    return not (isinstance(data, str) and _LOCAL.search(data))


def validate_decision(row, *, release=None):
    """Reject label drift even if a handler with the same name still exists."""
    tools, answer = row["frame"]["tools"], row["answer"]
    operations = tools.get("plan", {}).get("operations", {})
    specs = {item["id"]: item for item in row["menu"]["actions"]}
    if len(specs) != len(row["menu"]["actions"]) or not specs.keys() <= operations.keys():
        raise ValueError("The form and planner offer different operations")
    # Handle-based tools belong only to the model. Keep them in the frame, but
    # never accept them as labels for a case that must also work through a form.
    if extra := operations.keys() - specs.keys():
        from kakapo.studio.conversation.primitives import EFFECTS

        for name in extra:
            op = operations[name]
            effect = "read" if op.get("read_only") else "draft" if op.get("transaction") == "timeline" else None
            if release in SCHEMA_ONLY or not effect or EFFECTS.get(name) != effect:
                raise ValueError(f"Unexpected planner operation: {name}")

    def field(schema):
        # Strip only captions and null defaults on field schemas. In particular,
        # "title" and "default" can themselves be arguments in a list of records.
        result = {k: v for k, v in schema.items() if k != "title" and not (k == "default" and v is None)}
        items = result.get("items")
        if isinstance(items, dict) and "properties" in items:
            result["items"] = dict(items, properties=fields(items["properties"]))
        return result

    def fields(props):
        return {name: field(schema) for name, schema in props.items()}

    for key, spec in specs.items():
        op = operations[key]
        required = set(spec["parameters"].get("required", []))
        if release in SCHEMA_ONLY:
            wire = row.get("wire_required", {})
            if key not in wire or set(wire[key]) != required:
                raise ValueError(f"Form and decoding schema mismatch for {key}")
        if (op["purpose"] != spec["description"] or op["mode"] != spec["mode"]
                or op.get("transaction", "") != spec["transaction"]
                or op.get("requires_previous", False) != spec.get("requires_previous", False)
                or (("required" in op or release not in SCHEMA_ONLY) and set(op.get("required", [])) != required)
                or fields(op["arguments"]) != fields(spec["parameters"]["properties"])):
            raise ValueError(f"Form and planner schema mismatch for {key}")

    if answer["kind"] != "tool":
        if answer["kind"] not in {"clarify", "unavailable"} or row["confirmation"] or row["command"]:
            raise ValueError("A non-executing answer cannot request an action")
        return
    name = answer["name"]
    if name == "control":
        command = answer["arguments"]["command"]
        if (command not in tools.get("control", {}).get("commands", {}) or command != row["command"]
                or row["stage"] != "control" or row["confirmation"]):
            raise ValueError("Unexpected editor handoff")
    elif name == "plan":
        steps = answer["arguments"]["steps"]
        if not 1 <= len(steps) <= row["menu"]["max_steps"]:
            raise ValueError("Invalid number of steps")
        for index, step in enumerate(steps):
            op = operations.get(step["op"])
            if index == 0 and op and op.get("requires_previous"):
                raise ValueError("The first operation needs a previous output")
            if step["op"] not in specs or op is None or set(step) - {"op"} - op["arguments"].keys():
                raise ValueError("The model requested an unlisted operation or argument")
    else:
        raise ValueError("Unexpected decision type")


def _row(row, family, release, menu_hash):
    frame, answer = row["frame"], row["answer"]
    if not public([frame, answer, row["stage"], row["command"], family]):
        raise ValueError(f"Non-public data in {family}")
    if frame["contract"] != "assistant/1" or frame["language"] != row["lang"]:
        raise ValueError("Unexpected assistant contract or language")
    if row["lang"] not in LANGUAGES or row["split"] not in SPLITS:
        raise ValueError("Invalid split or language")
    validate_decision(row, release=release)
    return dict(id=release[:12] + "-" + identity(frame["user"])[:24], split=row["split"], lang=row["lang"],
                family=family, source="original-disposable-studio", job=frame["contract"],
                messages=[dict(role="user", content=wire(frame)), dict(role="assistant", content=wire(answer))],
                trace=dict(commit=release, registry=row["menu"]["contract"], schema_hash=menu_hash,
                           tools_sha256=digest(wire(frame["tools"]).encode()), stage=row["stage"],
                           server_approval_pending=row["confirmation"], editor_command=row["command"]))


def publish(samples, out, release, inventory, blocked):
    """Validate all records before creating an artifact. A failed export cannot leave a partial dataset."""
    index = families()
    live = {r["name"]: r for r in inventory["families_by_area"]}
    menus, seen, splits, covered = {}, set(), defaultdict(list), defaultdict(set)
    decisions, bindings = Counter(), defaultdict(set)
    if inventory["issues"]:
        raise ValueError("Resolve the registry audit before exporting.")
    for item in samples:
        menu = item["menu"]
        if set(menu) != {"contract", "max_steps", "actions", "schema_hash"}:
            raise ValueError("Non-public registry envelope")
        fingerprint = schema_hash(menu)
        if fingerprint != menu["schema_hash"] or menu["contract"] != "studio.actions/1":
            raise ValueError("Unexpected registry schema")
        if fingerprint not in menus:
            if not public(menu["actions"]):
                raise ValueError("Registry exposes private fields")
            menus[fingerprint] = menu
        key = item["family"]
        family = index[key] if isinstance(key, int) else key
        if isinstance(key, int):
            spec = live[family]
            if spec["status"] not in {"direct", "guided"} or not routes(item["answer"]).intersection(
                    {spec["route"], *spec.get("companions", [])}):
                raise ValueError(f"Label no longer maps to the registered route for {family}")
        request_id = identity(item["frame"]["user"])
        if request_id in seen or request_id in blocked:
            raise ValueError(f"Duplicate request in {family}, {item['lang']}, {item['split']}")
        seen.add(request_id)
        answer = item["answer"]
        decisions[answer.get("name", answer["kind"])] += 1
        bindings[item["split"], item["lang"]].update(routes(answer))
        covered[key].add((item["lang"], item["split"]))
        splits[item["split"]].append(_row(item, family, release, fingerprint))
    required = {(lang, split) for lang in LANGUAGES for split in SPLITS}
    missing = index.keys() - covered.keys()
    incomplete = [key for key, spans in covered.items() if spans != required]
    if missing or incomplete or not seen:
        raise ValueError(f"Incomplete bilingual replay. Missing {sorted(missing)}, partial {incomplete}")

    routed = bindings["train", "en"]
    if any(bindings[key] != routed for key in ((s, l) for s in SPLITS for l in LANGUAGES)):
        raise ValueError("The languages or splits cover different routes")
    report = dict(commit=release, contracts=["studio.actions/1", "assistant/1", "review/1"],
                  counts=inventory["counts"], migrated_families=sum(isinstance(key, int) for key in covered),
                  decisions=dict(decisions), routed_operations=sum(r.startswith("tool.") for r in routed),
                  routed_controls=sum(r.startswith("ui.") for r in routed),
                  menus=len(menus), discovered_operations=len({a["id"] for m in menus.values() for a in m["actions"]}),
                  blocked_prompt_hashes=len(blocked),
                  splits={k: dict(Counter(r["lang"] for r in rows)) for k, rows in splits.items()}, files={})
    groups = {**splits, "menus": [menus[key] for key in sorted(menus)]}
    for key, rows in groups.items():
        data = "".join(wire(row) + "\n" for row in rows).encode()
        filename = key + ".jsonl"
        (out / filename).write_bytes(data)
        report["files"][filename] = digest(data)
    (out / "manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report
