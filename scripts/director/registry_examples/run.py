"""Verify Studio's tool boundary on a pinned release with no model or downloads."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from examples import HERE, blocked_prompts, function_report, publish, read_rows


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def environment(tree):
    env = {key: value for key, value in os.environ.items() if not key.startswith(
        ("KAKAPO_", "STUDIO_CASE_", "PYTEST_", "PYTHONPATH", "PYTHONHOME", "PYTHONOPTIMIZE"))}
    env["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), env["PATH"]])
    env.update(PYTHONPATH=os.pathsep.join(str(tree / folder) for folder in ("src", ".", "sdk", "sdk/conformance")),
               PYTHONDONTWRITEBYTECODE="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", HF_HUB_OFFLINE="1")
    return env


def capture_controls(root, tree, target, browser):
    # Keep the disposable Studio, its built UI, and Python API on the same
    # release. The browser test and its fixture are part of the replay harness.
    frontend = tree / "frontend"
    local = root / "frontend"
    if (frontend / "package-lock.json").read_bytes() != (local / "package-lock.json").read_bytes():
        raise ValueError("Use a checkout with the same frontend lockfile and run npm ci there.")
    (frontend / "node_modules").symlink_to(local / "node_modules", target_is_directory=True)
    for name in ("registryControls.e2e.ts", "reviewFixture.ts"):
        source = local / "tests" / name
        (frontend / "tests" / name).write_bytes(source.read_bytes())
    env = environment(tree)
    env["STUDIO_CASE_CONTROLS"] = str(target)
    if port := os.getenv("KAKAPO_E2E_PORT"):
        env["KAKAPO_E2E_PORT"] = port
    subprocess.run(["npm", "run", "e2e", "--", "tests/registryControls.e2e.ts", "--project=" + browser,
                    "--output=" + str(target.parent / "browser")], cwd=frontend, env=env, check=True)
    if not target.exists():
        raise ValueError("The editor did not supply controls.")


def release(root, revision, scratch):
    version = git("rev-parse", "--verify", "--end-of-options", revision + "^{commit}")
    tree = scratch / "release"
    archive = scratch / "source.tar"
    subprocess.run(["git", "archive", "--format=tar", "--output=" + str(archive), version], cwd=root, check=True)
    with tarfile.open(archive) as tar:
        tar.extractall(tree, filter="data")
    return version, tree


def replay(root, args, scratch):
    version, tree = release(root, args.revision, scratch)
    rows = scratch / "rows.jsonl"
    env = environment(tree)
    env["STUDIO_CASE_ROWS"] = str(rows)
    if args.functions:
        if not (tree / "scripts/assistant_benchmark/model_server.py").is_file():
            raise ValueError("Choose a revision with the assistant benchmark for function replay")
        env["STUDIO_CASE_FUNCTIONS"] = args.functions
        if args.functions != "default":
            env["KAKAPO_TOOL_DISCOVERY"] = args.functions
    target = scratch / "editor.json"
    capture_controls(root, tree, target, args.browser)
    env["STUDIO_CASE_CONTROLS"] = str(target)
    inventory = json.loads(subprocess.check_output(
        [sys.executable, "scripts/audit_editor_actions.py", "--json", "--check"], cwd=tree, env=env))
    cases = sorted((HERE / "cases").glob("*_cases.py"))
    subprocess.run([sys.executable, "-m", "pytest", "-c", str(tree / "pyproject.toml"), "-q", "-p", "no:cacheprovider",
                    "--tb=short", *map(str, cases)],
                   cwd=tree, env=env, check=True)
    draft = scratch / "export"
    draft.mkdir()
    report = publish(read_rows(rows), draft, version, inventory, blocked_prompts(args.exclude))
    if args.functions:
        report["native"] = function_report(read_rows(rows), args.functions)
    if args.output:
        if args.output.exists() or args.output.is_symlink():
            raise FileExistsError(args.output)
        draft.rename(args.output)
    print(json.dumps(report, indent=2, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default="HEAD", help="trusted Studio commit or tag to replay using git archive")
    parser.add_argument("--browser", choices=["chrome", "webkit"], default="webkit")
    parser.add_argument("--output", type=Path, help="new local directory outside Git. Without this option only run the checks")
    parser.add_argument("--exclude", type=Path, action="append", default=[], help="read a prior JSONL draft for prompt deduplication")
    parser.add_argument("--functions", choices=["default", "selection", "on", "off"],
                        help="also exercise the native function menu and search, using the specified discovery mode")
    args = parser.parse_args()
    if args.functions and args.output:
        parser.error("--functions is a diagnostic for a recent revision, incompatible with --output")
    root = Path(git("rev-parse", "--show-toplevel")).resolve()
    if args.output:
        args.output = args.output.expanduser().absolute()
        if args.output.exists() or args.output.is_symlink() or args.output.resolve().is_relative_to(root):
            parser.error("Choose an unused output directory outside the checkout.")
        args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="studio-replay-", dir=args.output.parent if args.output else None) as temp:
        replay(root, args, Path(temp))


if __name__ == "__main__":
    main()
