#!/usr/bin/env python3
"""Inventory Studio editor bindings and require a reviewed route or a reason for each.

Run from any directory. Only source templates are read. A binding is a stable
handler or control identity, not a source line, CSS selector or localized label.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import tomllib
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STUDIO = Path("src/kakapo/studio")
EVENT = "click|change|input|submit|dblclick|contextmenu"
WEB = Path("frontend/src")


def _ident(expr):
    """Keep literal action selectors and parameter names, not arguments identifying a row."""
    expr = expr.strip().replace("?.", ".")
    if expr.startswith("("):
        expr = expr[1:].strip()
    if expr.startswith("if "):
        expr = expr.split(") ", 1)[-1].lstrip("{ ")
    if expr.startswith("$("):
        key = re.match(r"""\$\(['"]([\w-]+)['"]\)""", expr)
        return "#" + key[1] if key else "formatField"
    if expr.startswith("${"):
        return "dynamic." + _ident(expr[2:])
    match = re.match(r"([\w$.]+)\s*(?:\(\s*)?", expr)
    if not match:
        return "unresolved"
    name = match[1]
    if name in {"api.update", "production.updateTrack", "pjClipSet", "bookPatch"}:
        fields = re.findall(r"(?:\{|,)\s*([a-zA-Z_]\w*)\s*:", expr)
        return name + "." + ".".join(field for field in fields if field not in {"chapters", "n"})
    if name == "bookPause":
        return name + (".stop" if "true" in expr else ".pause")
    if name in {"listenDecision", "select"}:
        literal = re.search(r",\s*'([\w-]+)'", expr)
    else:
        literal = re.match(r"""['"]([\w-]+)['"]""", expr[match.end():])
    return name + ("." + literal[1] if literal else "")


def vue(component, text):
    """Count declarative editor events, including both arms of conditional controls."""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    for field in re.findall(r"""\bv-model(?:[.:-]\w+)*\s*=\s*['"]([^'"]+)['"]""", text):
        yield component + ".model." + field
    for match in re.finditer(rf"""(?:@|v-on:)(?:{EVENT}|blur|toggle|keydown\.enter)(?:\.\w+)*\s*=\s*(['"])(.*?)\1""", text, re.S):
        expr = match[2].strip()
        # Explicit mode switches and fixed-argument variants from one shared handler.
        choice = re.fullmatch(r"""(scope|output)\s*=\s*['"]?(\w+)['"]?""", expr)
        variant = re.fullmatch(r"(start|check)\((true|item)\)", expr)
        if choice or variant:
            yield ".".join((component, *(choice or variant).groups()))
            continue
        # A ternary in a method's arguments is one control. A button that
        # switches between Generate and Cancel represents two actions.
        conditional = re.fullmatch(r"[^()?]+\s+\?\s+(.+?)\s+:\s+(.+)", expr, re.S)
        if conditional and " = " in expr.split("?")[0]:
            conditional = None
        for arm in conditional.groups() if conditional else (expr,):
            yield f"{component}.{_ident(arm.split(' && ')[-1])}"


def legacy(module, text):
    """DOM listeners, generated HTML attributes and delegated context commands."""
    text = re.sub(r"<!--.*?-->|(?m:^\s*//[^\n]*)", "", text, flags=re.S)
    listener = rf"""(?:on(?:{EVENT})\s*=(?!\s*null)|addEventListener\(\s*["'](?:{EVENT})["'])"""
    for match in re.finditer(rf"""(?:(?:\$|document\.getElementById)\(\s*["']([\w-]+)["']\s*\)|([\w$]+))\.{listener}""", text):
        if match[1]:
            key = "#" + match[1]
            if match[1] == "lines":  # Shared host for script input and context menus
                key += "." + re.search(EVENT, match[0])[0]
            yield key
        else:
            yield f"{module}.{match[2]}"
    for match in re.finditer(rf"""\s+on(?:{EVENT})\s*=\s*(['"])(.*?)\1""", text, re.S):
        expr = match[2]
        if expr.startswith("exMenuClose();"):
            expr = expr.split(";", 1)[1]
        yield _ident(expr)
    for command in re.findall(r'["\x27](book\w+|recastAll)\(\)["\x27]', text):
        yield command
    for command in re.findall(r"""\bdata-do=['"]([\w-]+)['"]""", text):
        yield "menu." + command


def native(text):
    """Mac menu selectors, commands forwarded to the webview and SwiftUI Finder buttons."""
    for match in re.finditer(r'(?=\b(item|page)\(\s*"([^"]+)"\s*,\s*([^\n]+))', text):
        code = re.split(r"//|\b(?:sep|item|page)\(", match[3])[0]
        handler = re.search(r'press\("([\w-]+)"\)|#selector\(([\w.]+)|Selector\(\("(\w+)', code)
        key = next(filter(None, handler.groups())) if handler else re.sub(r"\W", "", match[2])
        yield "mac." + key
    for match in re.finditer(r'\bButton\s*(?:\([^{}]*?\)\s*)?\{\s*([\w.]+)', text):
        yield "finder." + match[1].removeprefix("editor.")
    for service in re.findall(r"@objc\((\w+):userData:error:\)", text):
        yield "finder." + service


def finder_api(text):
    """The Finder request API also has operations without dedicated Swift buttons."""
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                        and getattr(dec.func.value, "id", None) == "api" and dec.func.attr in {"get", "post", "delete", "put", "patch"}):
                    yield "files." + node.name


def collect(root):
    observations = defaultdict(Counter)
    for base, glob, surface, scan in [
        (WEB, "**/*.vue", "vue", vue),
        (STUDIO / "conversation" / "files", "*.py", "finder_api", lambda _, text: finder_api(text)),
        (STUDIO / "editor", "*.js", "legacy", legacy),
        (STUDIO / "editor", "*.html", "legacy", legacy),
        (Path("scripts/mac"), "*.swift", "native", lambda _, text: native(text)),
    ]:
        for path in sorted((root / base).glob(glob)):
            for key in scan(path.stem, path.read_text(encoding="utf-8")):
                observations[key][surface] += 1
    return observations


@dataclass(frozen=True)
class Family:
    area: str
    name: str
    status: str
    route: str
    bindings: tuple[str, ...]
    companions: tuple[str, ...] = ()


def manifest(text):
    """The checked-in table groups equivalent surfaces. No catch-all rows."""
    area = ""
    for block in re.findall(r'^```actions\n(.*?)^```', text, flags=re.S | re.M):
        for line in block.splitlines():
            if not line.strip():
                continue
            if line.startswith("[") and line.endswith("]"):
                area = line[1:-1]
                continue
            spec, name, aliases = [part.strip() for part in line.split("|")]
            status, _, route = spec.partition(" ")
            if not area or not name or not aliases or status not in {"direct", "guided", "opens", "missing", "manual"}:
                raise ValueError(f"Invalid row: {line}")
            if bool(route) != (status in {"direct", "guided", "opens"}):
                raise ValueError(f"Expected a route for a direct, guided or opens row: {line}")
            first, *others = route.split() or [""]
            yield Family(area, name, status, first, tuple(aliases.split()), tuple(others))


def backend(text):
    """Collect literal tool declarations, including registry decorators."""
    def operation(value):
        return isinstance(value, ast.Call) and getattr(value.func, "id", None) == "Operation"

    def literal(key):
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            return key.value
        return None

    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values, strict=True):
                if literal(key) and operation(value):
                    yield literal(key)
        elif isinstance(node, ast.Assign) and operation(node.value):
            for target in node.targets:
                if isinstance(target, ast.Subscript) and literal(target.slice):
                    yield literal(target.slice)
        elif (isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) == "action"
              and node.args and literal(node.args[0])):
            yield literal(node.args[0])


def declarations(folder):
    """Follow catalog calls and provider registrations from the built-in registry."""
    queue, visited = ["workflows"], set()
    while queue:
        module = queue.pop()
        path = folder / (module + ".py")
        if module in visited or not path.exists():
            continue
        visited.add(module)
        text = path.read_text(encoding="utf-8")
        yield from backend(text)
        calls = set()
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.Call):
                continue
            if module == "pipeline" and isinstance(node.func, (ast.Name, ast.Attribute)):
                calls.add(ast.unparse(node.func))
            # Both registry.provider(...)(module.catalog) and a catalog that
            # composes another module.catalog(chat) keep that module reachable.
            register = isinstance(node.func, ast.Call) and getattr(node.func.func, "attr", "") == "provider"
            for ref in node.args if register else (node.func,):
                if isinstance(ref, ast.Attribute) and (register or ref.attr == "catalog") and isinstance(ref.value, ast.Name):
                    queue.append(ref.value.id)
        # Built-in plugin steps have runtime-defined names. A single-step
        # recipe is a potential route only if the pipeline provider is wired.
        if "Operation" in calls and calls & {"recipes.load", "tasks.templates"}:
            for recipe in (folder.parents[1] / "recipes").glob("*.toml"):
                for item in tomllib.loads(recipe.read_text(encoding="utf-8")).get("intent", []):
                    if len(item.get("step", [])) == 1:
                        yield item["step"][0]["op"]


def routes(root):
    tools = set(declarations(root / STUDIO / "conversation"))
    commands = set()
    web = root / WEB
    host_path = web / "actions/host.ts"
    host = host_path.read_text(encoding="utf-8") if host_path.exists() else ""
    # Unwired providers and examples in tests must not satisfy a registration.
    providers = re.findall(r"""import\s*\{([^}]+)}\s*from\s*['"](\./[\w-]+|\.\./api/commands)['"]""", host)
    sources = [host]
    for names, module in providers:
        if any(re.search(rf"\b{re.escape(name.strip())}\s*\(", host) for name in names.split(",") if name.strip()):
            sources.append((host_path.parent / (module + ".ts")).read_text(encoding="utf-8"))
    for text in sources:
        text = re.sub(r"(?m)^\s*//[^\n]*", "", text)
        commands.update(re.findall(r"""\b(?:menu\.set|add|bind|register)\(\s*['"]([\w-]+)['"](?=\s*,)""", text))
        for name, block in re.findall(r"const (buttons|actions)[^=]*=\s*\{([^}]+)\}", text):
            for key, value in re.findall(r"""([\w-]+):\s*['"]([\w-]+)['"]""", block):
                commands.add(key if name == "buttons" else value)
    if "dataset.studioCommand" in host:
        for path in (*web.rglob("*.vue"), *(root / STUDIO / "editor").glob("*.html")):
            text = re.sub(r"<!--.*?-->", "", path.read_text(encoding="utf-8"), flags=re.S)
            commands.update(re.findall(r"""<button\b(?:(?!</?button).)*?\bdata-studio-command=['"]([\w-]+)['"]""", text, re.S))
    if "dataset.workspace" in host:
        workspace = web / "features/production/Workspace.vue"
        commands.update("show_" + key for key in re.findall(r"""\{\s*key:\s*['"](\w+)['"],\s*icon:""", workspace.read_text(encoding="utf-8")))
    return {"tool." + key for key in tools} | {"ui." + key for key in commands}


def audit(bindings, rows, registered):
    mapped, issues = {}, []
    for family in rows:
        for route in (family.route, *family.companions):
            if route and route not in registered:
                issues.append(f"{family.name}: unknown route {route}")
        for key in family.bindings:
            if key in mapped:
                issues.append(f"Repeated binding {key} ({mapped[key].name} and {family.name})")
            if key not in bindings:
                issues.append(f"Retired or renamed binding {key} ({family.name})")
            mapped[key] = family
    for key in sorted(bindings.keys() - mapped.keys()):
        issues.append(f"Unclassified binding {key} ({', '.join(bindings[key])})")
    return issues


def inventory(root):
    rows = list(manifest((root / "docs/ACTION_INVENTORY.md").read_text(encoding="utf-8")))
    bindings = collect(root)
    issues = audit(bindings, rows, routes(root))
    totals = Counter(row.status for row in rows)
    return {
        "events": sum(sum(c.values()) for c in bindings.values()),
        "bindings": len(bindings),
        "families": len(rows),
        "eligible": len(rows) - totals["manual"],
        "counts": totals,
        "issues": issues,
        "families_by_area": [vars(row) for row in rows],
        "occurrences": bindings,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail on missing classifications or registrations")
    parser.add_argument("--json", action="store_true", help="print the full machine-readable inventory")
    args = parser.parse_args()
    data = inventory(ROOT)
    if args.json:
        print(json.dumps(data, sort_keys=True, indent=2))
    else:
        print(f"{data['events']} event bindings → {data['bindings']} unique handler keys → {data['families']} action families")
        print(f"{data['eligible']} editor families, excluding manual-only controls")
        print("   ".join(f"{name}: {count}" for name, count in sorted(data["counts"].items())))
        for row in data["families_by_area"]:
            if row["status"] == "missing":
                print(f"  {row['area']} · {row['name']}")
        for issue in data["issues"]:
            print(issue)
        if data["issues"]:
            print("Update the registered action or record an explicit reason in docs/ACTION_INVENTORY.md.")
    return int(args.check and bool(data["issues"]))


if __name__ == "__main__":
    raise SystemExit(main())
