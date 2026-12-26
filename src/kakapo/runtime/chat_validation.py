"""Check a downloaded chat checkpoint's metadata before its weights: in the Python of the runtime it will run on (its
isolated environment, else Studio's own), in a process of its own, offline.

    check(folder, runtime) -> {"status": "ok", "runtime", "library": "transformers 5.27.1" | None,
                               "config": {"checked": bool, "changes": [{"path", "from", "to"}]},
                               "parser": "verified" | "not_applicable"}

It raises ValueError, with a short reason and no paths, when the model would not load: its config.json fails the
installed library's own check even after the lossless fits config_preflight makes at every load, the tokenizer does
not load, or kakapo.response_parser.validate(tokenizer) refuses it. `folder` needs config.json and the tokenizer's
files only; nothing in it is changed, no weights are read and no repository code runs (the library's own classes build
the config; trust_remote_code stays off)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

TIMEOUT = 180
NOTE = "VS-CHAT-VALIDATION "  # marks the answer line: a library may print to stdout too


def check(folder, runtime, *, timeout=TIMEOUT, python=None) -> dict:
    """See the module docstring. `python`: the interpreter to check in (default: the runtime's, as a load would use)."""
    from kakapo import config
    from kakapo.runtime import chat_runtimes

    folder = Path(folder).resolve()
    if python is None:
        python = chat_runtimes.worker_python(runtime, folder) or sys.executable  # NeedsSetup is a ValueError
    env = {k: v for k, v in config.child_env().items() if k != "PYTHONHOME"}
    env.update(PYTHONPATH=str(config.PACKAGE_PARENT), HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
               PYTHONNOUSERSITE="1", KAKAPO_CHAT_RUNTIME=str(runtime))
    request = json.dumps({"folder": str(folder), "runtime": runtime})
    try:
        done = subprocess.run([str(python), "-P", "-B", "-m", "kakapo.runtime.chat_validation"], input=request,
                              capture_output=True, text=True, timeout=timeout, env=env, cwd=tempfile.gettempdir())
    except subprocess.TimeoutExpired:
        raise ValueError("Checking this model's configuration took too long.") from None
    except OSError:
        raise ValueError(f"Cannot start {runtime} to check this model. Set it up again in Settings → Runtimes.") from None
    answer = next((line[len(NOTE):] for line in reversed(done.stdout.splitlines()) if line.startswith(NOTE)), None)
    try:
        answer = json.loads(answer) if answer else None
    except ValueError:
        answer = None
    if done.returncode or not isinstance(answer, dict):
        raise ValueError(f"{runtime} could not check this model (exit {done.returncode}).")
    if not answer.get("ok"):
        raise ValueError(str(answer.get("error") or "This model did not pass its check.")[:300])
    return {"status": "ok", "runtime": runtime, **{k: answer[k] for k in ("library", "config", "parser")}}


# --- in the runtime's process ------------------------------------------------------------------------------------------

def inspect(folder, runtime) -> dict:
    """The check itself, in the process it runs in. Failures raise ValueError with the reason."""
    from kakapo.runtime import config_preflight as pre

    folder = Path(folder)
    try:
        cfg = pre.read(folder)
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise ValueError("The model's config.json cannot be read.") from None
    if cfg.get("model_file"):
        raise ValueError("Choose a model with a built-in architecture. Custom model code is disabled.")
    found = pre.library()
    report = {"library": f"transformers {found[0]}" if found else None, "config": {"checked": False, "changes": []},
              "parser": "unchecked"}
    fitted, changes = cfg, []
    if found:
        fitted, changes = pre.normalize(cfg, found[1])
        why = pre.validate(fitted, found[1])
        if why:
            raise ValueError(f"Transformers {found[0]} cannot read this model's configuration: {why}")
        report["config"] = {"checked": why is not None, "changes": changes}
    overlay = pre.Overlay(folder, fitted) if changes else None
    try:
        tokenizer = _tokenizer(overlay.path if overlay else folder, fitted, runtime)
        report["parser"] = _parser(tokenizer)
    finally:
        if overlay is not None:
            overlay.cleanup()
    return report


def _tokenizer(folder, cfg, runtime):
    from kakapo import llm_builtin
    from kakapo.runtime import chat_runtimes, config_preflight

    try:
        return llm_builtin._tokenizer(folder, cfg, chat_runtimes.for_loader(runtime))
    except Exception as exc:
        raise ValueError(f"The tokenizer does not load: {config_preflight.short(exc)}") from None


def _parser(tokenizer):
    from kakapo import response_parser

    try:
        return "verified" if response_parser.validate(tokenizer) else "not_applicable"
    except ValueError as exc:
        raise ValueError(f"The model's replies cannot be read: {str(exc)[:200]}") from None


def main():
    out = sys.stdout
    sys.stdout = sys.stderr  # whatever a library prints stays off the answer's line
    try:
        request = json.loads(sys.stdin.read() or "{}")
        answer = {"ok": True, **inspect(request["folder"], request["runtime"])}
    except ValueError as exc:
        answer = {"ok": False, "error": str(exc)[:300]}
    except Exception as exc:
        from kakapo.runtime import config_preflight

        answer = {"ok": False, "error": f"The check failed: {config_preflight.short(exc)}"}
    out.write(NOTE + json.dumps(answer) + "\n")
    out.flush()


if __name__ == "__main__":
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    main()
