"""The plugin guide stays true (docs/PLUGINS.md): every manifest and [[op]] example it marks passes the manifest's rules,
every item and result it marks fits its operation's schema, every operation has its section, and every `kakapo`
command and flag it names exists.

The marks are on the fence: ```toml manifest (a whole plugin.toml), ```toml op (one [[op]] table, checked inside the
smallest manifest), ```json item <op> and ```json result <op> (a result as run_item returns it: `ok` and `key` are
the shim's)."""
import argparse
import importlib
import json
import re
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from kakapo import cli
from kakapo.runtime import manifest as mf
from kakapo.runtime import manifest_rules as rules

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
GUIDE = DOCS / "PLUGINS.md"
SCHEMAS = ROOT / "sdk" / "conformance" / "vs_conformance" / "schemas"
if str(ROOT / "sdk" / "conformance") not in sys.path:
    sys.path.insert(0, str(ROOT / "sdk" / "conformance"))
schema = importlib.import_module("vs_conformance.schema")

# Commands the guide may name before they exist (another branch is building them): none now. A command named here is
# not checked; test_the_arriving_commands_are_listed_in_one_place fails once it exists.
ARRIVING: dict = {}

# The smallest manifest, without its [[op]]: an [[op]] example is checked inside it.
BASE = """\
[plugin]
id = "me.docs"
name = "Docs"
version = "1.0.0"
code_licence = "MIT"
[about]
en = "An example."
zh = "示例。"
[licence]
weights = "none"
commercial_use = "yes"
outputs = "unrestricted"
[[variant]]
backend = "cpu"
python = "3.11"
memory_gb = 0.1
"""

FENCE = re.compile(r"^[ \t]*```([^\n`]*)\n(.*?)^[ \t]*```[ \t]*$", re.M | re.S)


def blocks(text=None):
    """(info words, body) of each fenced block of the guide."""
    text = GUIDE.read_text(encoding="utf-8") if text is None else text
    return [(m.group(1).split(), m.group(2)) for m in FENCE.finditer(text)]


def marked(kind, mark):
    return [(info, body) for info, body in blocks() if info[:2] == [kind, mark]]


def operations():
    return sorted(f.stem.replace("_1", "/1") for f in SCHEMAS.glob("*_1.json") if f.stem != "protocol_1")


# ----- manifests and [[op]] examples -----

def test_the_guide_marks_manifests_and_op_examples():
    assert len(marked("toml", "manifest")) >= 2
    assert len(marked("toml", "op")) >= len(operations())


@pytest.mark.parametrize("n", range(len(marked("toml", "manifest"))))
def test_a_manifest_in_the_guide_passes_the_rules(n, tmp_path):
    _, body = marked("toml", "manifest")[n]
    m, errors = rules.check(mf.tomllib.loads(body), tmp_path / "plugin.toml", trusted=False)
    assert errors == [], f"manifest example {n}:\n{body}\n{[str(e) for e in errors]}"


@pytest.mark.parametrize("n", range(len(marked("toml", "op"))))
def test_an_op_example_in_the_guide_passes_the_rules(n, tmp_path):
    _, body = marked("toml", "op")[n]
    m, errors = rules.check(mf.tomllib.loads(BASE + "\n" + body), tmp_path / "plugin.toml", trusted=False)
    assert errors == [], f"[[op]] example {n}:\n{body}\n{[str(e) for e in errors]}"
    assert len(m.ops) == 1


def test_every_operation_has_its_section_with_an_op_an_item_and_a_result():
    ops = operations()
    with_op = {mf.tomllib.loads(BASE + "\n" + body)["op"][0]["contract"] for _, body in marked("toml", "op")}
    items = {info[2] for info, _ in marked("json", "item")}
    results = {info[2] for info, _ in marked("json", "result")}
    text = GUIDE.read_text(encoding="utf-8")
    for op in ops:
        assert op in with_op, f"no ```toml op example of {op}"
        assert op in items, f"no ```json item {op}"
        assert op in results, f"no ```json result {op}"
        assert re.search(rf"^### {re.escape(op)}$", text, re.M), f"no section ### {op}"
        assert f"(#{op.replace('/', '')})" in text, f"the operations table does not link {op}"


# ----- items and results -----

@pytest.mark.parametrize("kind", ["item", "result"])
def test_items_and_results_in_the_guide_fit_their_schemas(kind):
    found = marked("json", kind)
    assert found
    for info, body in found:
        assert len(info) == 3, f"```json {kind} needs its operation: {info}"
        op = info[2]
        s = schema.op_schema(op)
        assert s is not None, f"no schema for {op}"
        value = json.loads(body)
        if kind == "result":  # as run_item returns it: the shim adds ok and key
            value = {"ok": True, "key": "k", **value}
        errors = schema.validate(value, s, f"#/$defs/{kind}")
        assert errors == [], f"{op} {kind}: {errors}\n{body}"


def test_the_checks_find_a_wrong_example(tmp_path):
    _, errors = rules.check(mf.tomllib.loads(BASE + '[[op]]\ncontract = "score_quality/1"\nmeasure = "x"\n'), tmp_path / "plugin.toml")
    assert errors  # no scale
    _, errors = rules.check(mf.tomllib.loads(BASE + '[[op]]\ncontract = "speak/1"\nuntimmed = true\n'), tmp_path / "plugin.toml")
    assert errors  # a key [[op]] does not have
    assert schema.validate({"key": "q"}, schema.op_schema("score_quality/1"), "#/$defs/item")
    assert schema.validate({"ok": True, "key": "q", "score": "high"}, schema.op_schema("score_quality/1"), "#/$defs/result")


def test_a_result_example_keeps_its_own_promises():
    """What the kit checks beyond the schema, on the guide's results: a vector of its dim, an emotion score per label."""
    results = {info[2]: json.loads(body) for info, body in marked("json", "result")}
    v = results["embed_speaker/1"]
    assert v["dim"] == len(v["vector"])
    assert set(results["emotion/1"]["scores"]) == {"neutral", "happy", "sad", "angry", "fearful", "disgusted", "surprised"}


# ----- commands and flags -----

class _Caught(Exception):
    def __init__(self, parser):
        self.parser = parser


def _parser(main, argv=()):
    """The ArgumentParser a command's main() builds, caught as it starts to parse (nothing of the command runs)."""
    def catch(self, args=None, namespace=None):
        raise _Caught(self)

    parser = argparse.ArgumentParser
    with patch.object(parser, "parse_args", catch), patch.object(parser, "parse_known_args", catch):
        try:
            main(list(argv))
        except _Caught as c:
            return c.parser
    raise AssertionError(f"{main} did not parse its arguments")


def _flags(parser) -> set:
    return {s for a in parser._actions for s in a.option_strings}


def _subparsers(parser) -> dict:
    for a in parser._actions:
        if isinstance(a, argparse._SubParsersAction):
            return dict(a.choices)
    return {}


def known():
    """{command: (its flags, {subcommand: its flags})} of the commands the guide names that have flags."""
    from vs_conformance import __main__ as kit_main

    from kakapo import models
    from kakapo.runtime import plugins_cli
    from kakapo.services import steps

    out = {}
    for name, main in (("plugins", plugins_cli.main), ("steps", steps.main), ("models", models.main), ("vs_conformance", kit_main.main)):
        p = _parser(main)
        out[name] = (_flags(p), {k: _flags(v) for k, v in _subparsers(p).items()})
    return out


SPAN = re.compile(r"`([^`\n]+)`")
PLUGIN_SUBS = ("list", "check", "lock", "add", "setup", "remove", "disk", "new", "shim", "try")


def commands(text):
    """Each command line the text names, as its words: lines of fenced blocks and `code spans` that start with
    kakapo (or python -m kakapo.services.steps, or python -m vs_conformance), and spans such as
    `add --link` or `steps --set` that name a subcommand and its flags."""
    found = []
    candidates = []
    for info, body in blocks(text):
        if info[:1] in ([], ["bash"], ["sh"]):
            candidates += body.splitlines()
    candidates += SPAN.findall(text)
    for line in candidates:
        line = line.split("#")[0].replace("`", " ").strip()
        line = re.sub(r"^(PYTHONPATH=\S+ |[A-Z_]+=\S+ )+", "", line)  # variables set for the command
        words = line.replace("[", " ").replace("]", " ").split()
        if not words:
            continue
        if words[0] == "kakapo" and len(words) > 1:
            found.append(words[1:])
        elif words[:3] == ["python", "-m", "kakapo.services.steps"]:
            found.append(["steps", *words[3:]])
        elif words[:3] == ["python", "-m", "vs_conformance"]:
            found.append(["vs_conformance", *words[3:]])
        elif words[0] in PLUGIN_SUBS and len(words) > 1 and words[1].startswith("--"):
            found.append(["plugins", *words])
        elif words[0] == "steps" and len(words) > 1 and words[1].startswith("--"):
            found.append(words)
    return found


def problems(text, table):
    out = []
    for words in commands(text):
        cmd, rest = words[0], words[1:]
        if cmd in ("-h", "--help", "-V", "--version"):  # kakapo's own
            continue
        if cmd not in cli.COMMANDS and cmd not in dict(cli._worker_commands()) and cmd != "vs_conformance":
            out.append(f"kakapo {cmd}: no such command")
            continue
        if cmd not in table:
            continue  # a command named without flags the guide relies on
        flags, subs = table[cmd]
        sub = rest[0] if subs and rest and not rest[0].startswith(("-", "<")) else None
        if sub is not None and (cmd, sub) in ARRIVING:
            continue
        if subs and sub is not None and sub not in subs:
            out.append(f"kakapo {cmd} {sub}: no such subcommand")
            continue
        have = flags | (subs.get(sub, set()) if sub else set())
        for w in rest:
            if w.startswith("--"):
                flag = w.split("=")[0].rstrip(".,;:)")
                if flag not in have:
                    out.append(f"{' '.join(words)}: {flag} is not a flag of {cmd}{' ' + sub if sub else ''}")
    return out


@pytest.mark.parametrize("doc", ["PLUGINS.md", "USAGE.md"])
def test_every_command_and_flag_the_docs_name_exists(doc):
    text = (DOCS / doc).read_text(encoding="utf-8")
    assert commands(text)
    assert problems(text, known()) == []


def test_the_check_finds_a_flag_that_does_not_exist():
    table = known()
    assert problems("`kakapo plugins add x --linked`", table)
    assert problems("```\nkakapo steps --tryout quality a.wav\n```\n", table)
    assert problems("`kakapo plugin list`", table)
    assert not problems("`kakapo plugins new me.x --op speak/1 --backend mlx`", table)
    assert problems("`kakapo plugins new me.x --operation speak/1`", table)
    assert not problems("`kakapo plugins shim my-plugin --check`", table)
    assert not problems("`add --link --setup` and `check --run --variant mlx`", table)


def test_the_arriving_commands_are_listed_in_one_place():
    """A command the guide names before it exists is listed in ARRIVING alone, and taken out once it exists."""
    subs = _subparsers(_parser(importlib.import_module("kakapo.runtime.plugins_cli").main))
    for cmd, sub in ARRIVING:
        assert cmd == "plugins"
        if sub in subs:
            pytest.fail(f"`kakapo plugins {sub}` exists now: take it out of ARRIVING")
