"""Discovery for local chat folders. A successful loader probe is evidence for architecture only."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from importlib import metadata
from pathlib import Path

from kakapo import config, director_profile
from kakapo.runtime import chat_options, chat_runtimes, discovery
from kakapo.runtime import runtime_manager as manager
from kakapo.runtime.manifest_rules import current_platform


def _config(cfg):
    facts = {}
    kind = cfg.get("model_type")
    if isinstance(kind, str) and re.fullmatch(r"[\w-]{1,128}", kind):
        facts["architecture"] = discovery.fact(kind, "config")
    text = cfg.get("text_config")
    length = (text if isinstance(text, dict) else cfg).get("max_position_embeddings")
    if type(length) is int and length > 0:
        facts["context_length"] = discovery.fact(length, "config")
    return facts


def _report(subject, facts, state, key=None, by=None):
    why = None
    if state == "unsupported" and by == "probe":
        why = {"en": "This runtime version could not load the architecture or quantization in config.json.",
               "zh": "此运行时版本无法加载 config.json 中的模型架构或量化格式。"}
    return {"schema": discovery.SCHEMA, "subject": subject, "identity": key,
            "tasks": [{"op": "chat/1", "task": "llm", "state": state, "by": by, "source": "config",
                       "why": why, "auto": True, "capabilities": facts}]}


def preview(repo, revision, cfg, candidates, template):
    """Use the Hub inspection's small files only. No probing or execution here."""
    facts = _config(cfg)
    runtime = candidates[0]
    version = None
    if runtime in manager.chat_runtimes():
        state = manager.load_state()
        version = manager.active_version(runtime, state)
        if version and "architecture" in facts and manager.cached_support(runtime, version, cfg, state):
            facts["architecture"] = discovery.fact(cfg["model_type"], "runtime", "verified")
    facts["runtimes"] = discovery.fact(list(candidates), "family")
    facts["chat_template"] = discovery.fact(bool(template), "config")
    return _report({"kind": "hub", "id": repo, "name": repo, "version": revision, "source": "huggingface",
                    "family": cfg.get("model_type"), "backend": None, "variant": None,
                    "runtime": {"id": runtime, "version": version}}, facts, "expected")


def _binding(runtime, folder, state):
    if runtime == chat_runtimes.TORCH:
        python = chat_runtimes.executable(runtime, folder)
        if python is None and chat_runtimes.isolated(runtime, folder):
            return None
        where = {} if python is None else {"path": [str(p) for p in manager._site_packages(Path(python).parents[1])]}
        version = next((d.version for d in metadata.distributions(name="transformers", **where)), None)
        return {"version": version, "python": python} if version else None
    return manager.binding(runtime, folder, state) if runtime in manager.chat_runtimes() else None


def _key(snapshot, runtime, binding):
    # Include signatures of the revision marker, weights, tokenizer and template, never model data or prompts.
    if not snapshot or not binding:
        return None
    parts = (discovery.SCHEMA, current_platform(), snapshot, runtime, binding["version"], str(binding["python"]))
    return hashlib.sha256(repr(parts).encode()).hexdigest()[:24]


def option_key(folder):
    """Use the same checkpoint and installed runtime identity as actual chat observations."""
    try:
        runtime = chat_runtimes.label(folder)
        return _key(director_profile.identity(folder), runtime, _binding(runtime, folder, None))
    except (OSError, ValueError, RuntimeError):
        return None


def valid_proposal(calls, tools):
    """Only count a complete batch matching the offered tool names and argument schemas."""
    if not isinstance(calls, list) or not calls or not tools:
        return False
    try:
        from kakapo.agent_tools import problems

        offered = {t["function"]["name"]: t["function"].get("parameters", {}) for t in tools}
        for call in calls:
            fn = call["function"]
            args = fn["arguments"]
            if isinstance(args, str):
                args = json.loads(args)
            if call.get("type") != "function" or not isinstance(args, dict) or problems(args, offered[fn["name"]]):
                return False
        return True
    except Exception:
        return False  # Discovery must never interrupt a conversation.


@dataclass
class Evidence:
    folder_id: str
    key: str
    recorded: set = field(default_factory=set)

    def observe_reply(self, reply, tools=None, options=()):
        """A timeout or an empty completion is not evidence of a working chat model."""
        if isinstance(reply, tuple) and reply:
            reply = reply[0]
        if isinstance(reply, dict):
            calls = reply.get("tool_calls")
            if calls:
                if valid_proposal(calls, tools):
                    self.record(tool_calls=True, options=options)
                return
            reply = reply.get("content")
        if isinstance(reply, str) and reply.strip():
            self.record(tool_calls=False, options=options)

    def record(self, *, tool_calls, options=()):
        """Persist only the first confirmed use of each capability per load, outside token streaming."""
        kind = "tools" if tool_calls else "text"
        try:
            extra = set(options) - self.recorded
            if extra:
                discovery.record_observation(config.workspace(), self.folder_id, self.key, "chat/1", "reported",
                                             {"options": sorted(extra)})
                self.recorded.update(extra)
            if kind in self.recorded:
                return
            facts = {"tools": True} if tool_calls else {}
            discovery.record_observation(config.workspace(), self.folder_id, self.key, "chat/1", "run",
                                         {"capabilities": facts})
            self.recorded.update(("text", kind))
        except Exception:
            pass  # An unwritable discovery cache must not discard a completed reply.


def loaded(folder, snapshot, state):
    """Bind evidence to the worker actually loaded, never a candidate being tested for a future switch."""
    try:
        runtime = chat_runtimes.label(folder)
        chosen = _binding(runtime, folder, None)
        if not chosen:
            return None
        if state["engine"] == "worker":
            model = state["model"]
            if runtime != model.settings.get("runtime") or model.command[0] != str(chosen["python"]):
                return None
        elif chosen["python"]:
            return None
        key = _key(snapshot, runtime, chosen)
        if key:
            return Evidence("chat:" + hashlib.sha256(str(folder).encode()).hexdigest()[:24], key)
    except Exception:
        return None


def inspect(folder, state=None):
    folder = Path(folder)
    try:
        cfg = chat_runtimes.metadata(folder / "config.json")
    except (OSError, ValueError, RecursionError):
        cfg = {}
    try:
        revision = chat_runtimes.metadata(folder / ".voice-source.json").get("revision")
    except (OSError, ValueError, RecursionError):
        revision = None
    runtime = chat_runtimes.label(folder)
    state = manager.load_state() if state is None else state
    binding = _binding(runtime, folder, state)
    version = binding and binding["version"]
    key = _key(director_profile.identity(folder), runtime, binding)
    facts = _config(cfg)
    status = "expected" if "architecture" in facts and runtime else "unknown"
    by = None
    known = manager.runtime_spec(runtime).get("model_types") if runtime in manager.chat_runtimes() else None
    if known is not None and cfg.get("model_type") not in known:
        status = "unknown"  # label() may return the default loader for a new architecture.
    if version and runtime in manager.chat_runtimes():
        support = manager.cached_support(runtime, version, cfg, state)
        if support is False:
            status, by = "unsupported", "probe"
        elif support and "architecture" in facts:
            status = "expected"
            facts["architecture"] = discovery.fact(cfg["model_type"], "runtime", "verified")
    profile = chat_runtimes.profile(chat_runtimes.for_loader(runtime)) if runtime else None
    options = chat_options.fields(folder) if profile and profile.native_tools else {}
    if effort := options.get("reasoning_effort"):
        facts["reasoning_effort"] = discovery.fact(effort["enum"], "config")
    if key:
        ops = discovery.observations_for_key(config.workspace(), key)
        run = ops.get("chat/1", {}).get("run")
        if run and status != "unsupported":
            status, by = "verified", "run"
            if run.get("capabilities", {}).get("tools") is True:
                facts["tools"] = discovery.fact(True, "runtime", "verified")
    return _report({"kind": "chat-folder", "id": folder.name, "name": config.llm_label(folder), "version": revision,
                    "source": "local", "family": cfg.get("model_type"), "variant": None, "backend": config.host_backends()[0],
                    "runtime": {"id": runtime, "version": version}}, facts, status, key, by)
