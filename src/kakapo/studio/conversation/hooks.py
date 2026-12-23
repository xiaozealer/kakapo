"""User hooks: the user's own commands on assistant events, in Claude Code's hooks.json format.

    {"hooks": {"PreToolUse": [{"matcher": "studio_timeline_.*",
                               "hooks": [{"type": "command", "command": "...", "timeout": 30}]}]}}

Each matching command gets the event as JSON on stdin and runs in the
workspace folder with a timeout. Exit code 2 refuses at a blocking event and
its stderr is the reason. On exit 0, JSON on stdout may refuse
({"decision": "block", "reason": ...}) or add context for the model
({"additionalContext": ...} or {"hookSpecificOutput": {"additionalContext": ...}}).
Any other failure is logged and the run continues. Hooks only tighten: no output
can approve an action, widen its scope or change its arguments.

Hooks come from two files only: the user's own file in the user configuration
folder, and studio/hooks.json in the workspace, which runs only after the user
trusts its exact content. Never from a project archive or anything the
assistant's tools can write.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
from pathlib import Path

from .guards import Verdict

DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 600
EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop",
          "RenderFinished", "JobFinished", "Applied", "Exported")
# A refusal is honoured only before something runs.
BLOCKING = {"UserPromptSubmit", "PreToolUse"}
MAX_FILE = 256 * 1024

log = logging.getLogger(__name__)


def user_dir():
    """The user's own configuration folder, outside every workspace and project."""
    if explicit := os.environ.get("KAKAPO_CONFIG_HOME"):
        return Path(explicit).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return Path(base).expanduser() / "kakapo"


def user_file():
    return user_dir() / "hooks.json"


def workspace_file(workspace):
    return Path(workspace) / "studio" / "hooks.json"


def _trust_file():
    return user_dir() / "trusted-hooks.json"


def _read(path):
    """The file's bytes, or None. Links and oversized files are never read."""
    try:
        path = Path(path)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FILE:
            return None
        return path.read_bytes()
    except OSError:
        return None


def _parse(data):
    try:
        config = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    hooks = config.get("hooks") if isinstance(config, dict) else None
    return hooks if isinstance(hooks, dict) else None


def _trusted():
    data = _read(_trust_file())
    try:
        trusted = json.loads(data.decode("utf-8")) if data else {}
    except (UnicodeDecodeError, ValueError):
        return {}
    return trusted if isinstance(trusted, dict) else {}


def _key(workspace):
    return str(Path(workspace).resolve())


def sources(workspace):
    """Every hooks file Studio would consider, whether it runs, and what it declares. For display only."""
    out = []
    for source, path in (("user", user_file()), ("workspace", workspace_file(workspace))):
        data = _read(path)
        entry = dict(source=source, path=str(path), exists=data is not None)
        if data is not None:
            entry["sha256"] = hashlib.sha256(data).hexdigest()
            hooks = _parse(data)
            entry["valid"] = hooks is not None
            entry["events"] = {name: sum(len(group.get("hooks", ())) for group in groups if isinstance(group, dict))
                               for name, groups in (hooks or {}).items() if name in EVENTS and isinstance(groups, list)}
            entry["trusted"] = source == "user" or _trusted().get(_key(workspace)) == entry["sha256"]
        out.append(entry)
    return out


def trust(workspace, sha256):
    """Trust the workspace file with exactly this content. A changed file needs trusting again."""
    data = _read(workspace_file(workspace))
    if data is None or hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError("The workspace hooks file changed or is missing. Review it again before trusting it.")
    trusted = _trusted()
    trusted[_key(workspace)] = sha256
    folder = user_dir()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = _trust_file()
    if path.is_symlink():
        raise ValueError("The trust file is a link. Remove it first.")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(trusted, indent=1), encoding="utf-8")
    tmp.replace(path)


def active(workspace):
    """(source, hooks) pairs that may run now."""
    out = []
    data = _read(user_file())
    if data is not None and (hooks := _parse(data)) is not None:
        out.append(("user", hooks))
    data = _read(workspace_file(workspace))
    if data is not None and _trusted().get(_key(workspace)) == hashlib.sha256(data).hexdigest():
        if (hooks := _parse(data)) is not None:
            out.append(("workspace", hooks))
    return out


def _matches(matcher, name):
    if not matcher or matcher == "*" or name is None:
        return True
    try:
        return re.fullmatch(matcher, name) is not None
    except re.error:
        log.warning("Skipping a hook with an invalid matcher.")
        return False


def _commands(hooks, event, tool):
    for group in hooks.get(event, ()) if isinstance(hooks.get(event), list) else ():
        if not isinstance(group, dict) or not _matches(group.get("matcher"), tool):
            continue
        for hook in group.get("hooks", ()) if isinstance(group.get("hooks"), list) else ():
            if isinstance(hook, dict) and hook.get("type", "command") == "command" and isinstance(hook.get("command"), str):
                timeout = hook.get("timeout", DEFAULT_TIMEOUT)
                timeout = min(float(timeout), MAX_TIMEOUT) if isinstance(timeout, (int, float)) and timeout > 0 else DEFAULT_TIMEOUT
                yield hook["command"], timeout


def _context(output):
    found = output.get("additionalContext")
    specific = output.get("hookSpecificOutput")
    if isinstance(specific, dict) and isinstance(specific.get("additionalContext"), str):
        found = specific["additionalContext"]
    return found if isinstance(found, str) and found.strip() else None


def _run_one(command, timeout, payload, workspace):
    """(outcome, reason, context) for one command. outcome: ok, blocked or failed."""
    try:
        done = subprocess.run(command, shell=True, input=json.dumps(payload, ensure_ascii=False), capture_output=True,
                              text=True, cwd=workspace, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "failed", "timed out", None
    except OSError:
        return "failed", "could not start", None
    if done.returncode == 2:
        return "blocked", (done.stderr or "").strip()[:600] or "Blocked by a hook.", None
    if done.returncode != 0:
        return "failed", f"exit code {done.returncode}", None
    text = (done.stdout or "").strip()
    if not text:
        return "ok", "", None
    try:
        output = json.loads(text)
    except ValueError:
        # Plain output becomes context only where Claude Code does the same.
        return "ok", "", text[:4000] if payload["hook_event_name"] in ("UserPromptSubmit", "SessionStart") else None
    if not isinstance(output, dict):
        return "ok", "", None
    if output.get("decision") == "block":
        reason = output.get("reason")
        return "blocked", (reason if isinstance(reason, str) and reason.strip() else "Blocked by a hook.")[:600], _context(output)
    return "ok", "", _context(output)


# Guard points and the hook events they fire. Approved actions fire PreToolUse
# with a studio_<kind> tool name, so one matcher can cover them.
_POINT_EVENTS = {
    "prompt": "UserPromptSubmit",
    "session_start": "SessionStart",
    "before_call": "PreToolUse",
    "after_call": "PostToolUse",
    "before_action": "PreToolUse",
    "stop": "Stop",
}


def _events(point, event):
    if point != "after_action":
        return [_POINT_EVENTS[point]]
    names = ["JobFinished"]
    names.append({"render": "RenderFinished", "apply": "Applied"}.get(event.get("kind"), ""))
    if event.get("exported"):
        names.append("Exported")
    return [name for name in names if name]


def guard(point, event, recording=None):
    """The hooks guard on every point. Returns a Verdict; runs nothing when no hook matches."""
    workspace = event.get("workspace")
    if not workspace:
        return None
    configured = active(workspace)
    if not configured:
        return None
    block, context = "", []
    for name in _events(point, event):
        payload = {k: v for k, v in event.items() if k not in ("kind", "exported")}
        payload["hook_event_name"] = name
        for source, hooks in configured:
            for command, timeout in _commands(hooks, name, event.get("tool_name")):
                if recording:
                    recording.event("hook/invoked", hook_event=name, source=source, tool=event.get("tool_name"))
                outcome, reason, extra = _run_one(command, timeout, payload, workspace)
                if outcome == "blocked" and name not in BLOCKING:
                    outcome, reason = "failed", "a block is ignored after the fact"
                if recording:
                    recording.event("hook/result", hook_event=name, source=source, outcome=outcome, reason=reason[:200])
                if outcome == "failed":
                    log.warning("A %s hook from the %s file failed: %s", name, source, reason)
                if outcome == "blocked" and not block:
                    block = reason
                if extra:
                    context.append(extra)
    return Verdict(block=block, context=tuple(context))
