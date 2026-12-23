"""run_code: a short Python program the model writes, run in the OS sandbox with Studio's read tools as a library.

The program sees the conversation's read tools (and its read-only inspections) as functions of a ``studio``
module. Each call comes back here and runs through Dialogue.observe: the same guards, user hooks, scope and
locks as a call the model makes directly. A refusal raises ``studio.ToolRefused`` inside the program. Proposals,
apply, export, delete, ask_user, the stage list and job control are never exposed: a program cannot change a
project or approve anything.

Audio goes by handle. ``studio.audio("clip:c1")`` (or a handle from list/read, or a ``draft:`` handle from an
earlier program) writes that audio into an input folder the program can read but never write, and returns its
file name. WAV files the program writes to ``out/`` become draft audio (``draft:<key>@<rev>``) after format,
length and sample-rate checks; nothing is placed on a timeline until the model proposes it (``place`` takes a
draft handle) and the user approves.

The host never follows a path the program controls: inputs are written into a folder outside the program's
writable area, with O_EXCL|O_NOFOLLOW, and outputs are opened through the out/ folder's descriptor with
O_NOFOLLOW, checked to be single-link regular files, and copied to a host-only folder before anything parses them.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from dataclasses import replace
from pathlib import Path

from pydantic import ValidationError

from kakapo import budgets, cancellation
from kakapo.project.artifacts import DEFAULT_LICENCE
from kakapo.project.store import hidden
from kakapo.runtime import code_runner, sandbox

from . import agent, guards, handles, results, views

OUTPUT = 8000
VALUE = 8000
MAX_ASSETS = 8
MAX_SECONDS = 600.0
MAX_INPUT_SECONDS = 1200.0
MAX_ASSET_BYTES = 256 * 1024 ** 2
RATES = (8000, 192000)
OP = "run_code"

_UNAVAILABLE = ("Programs can only read and make draft audio. Proposals, applying, exporting and deleting stay "
                "with the conversation and the user's approval.")
_PATHS = re.compile(r"(?<![\w.])/(?:Users|home|private|var|tmp|opt|Volumes|Library|System|usr|Applications|etc|nix|root)"
                    r"(?:/[^\s'\"<>]*)?")


def offered(model):
    """Offer run_code only when the model's profile declares code ability and this platform can confine it."""
    return bool(getattr(model, "writes_code", False)) and sandbox.available()[0]


class _Bridge:
    """Answer one program's tool calls through the conversation's own pipeline."""

    def __init__(self, chat, scratch, inputs):
        self.chat, self.scratch, self.input_dir = chat, scratch, inputs
        self.inputs = []
        interface = chat.loop.turn.tools if chat.loop else None
        self.tools, self.inspections = {}, None
        for tool in getattr(interface, "tools", ()):
            if isinstance(tool, agent.Tool) and issubclass(tool.arguments, agent.Query) \
                    and tool.arguments.effect == "read":
                self.tools[tool.name] = tool
            elif type(tool).__name__ == "Inspections":
                self.inspections = tool

    def menu(self):
        items = [dict(name=name, doc=tool.summary) for name, tool in self.tools.items()]
        if self.inspections:
            items += [dict(name=name, doc=spec.purpose) for name, spec in self.inspections.operations.items()
                      if name not in self.tools]
        items.append(dict(name="audio", doc="Write the audio of a handle (clip:<id>, a clip or asset handle from "
                                            "list/read, or a draft: handle) into the read-only input folder and "
                                            "return its file name, length and sample rate. A clip handle reads "
                                            "the take its view chooses; pass view: saved with a saved handle."))
        return items

    def __call__(self, name, args):
        if name == "audio":
            return self.audio(args)
        try:
            if name in self.tools:
                query = self.tools[name].validate(args)
            elif self.inspections and name in self.inspections.operations:
                query = self.inspections.validate(dict(args, op=name))
            else:
                raise code_runner.Refusal("unavailable_tool", _UNAVAILABLE)
        except (ValidationError, ValueError, agent.UnavailableTool) as ex:
            if isinstance(ex, code_runner.Refusal):
                raise
            raise code_runner.Refusal("invalid_arguments", "Check the tool's arguments.") from None
        out = []
        for read in query.reads():
            try:
                facts = self.chat.nested(read)
            except code_runner.Refusal:
                raise
            except Exception:  # noqa: BLE001 - a fault in a read is the program's refusal, with a public reason only
                raise code_runner.Refusal("failed", "This read failed. Nothing changed.") from None
            if results.failed(facts):
                raise code_runner.Refusal(facts.get("code", "refused"), facts.get("reason", ""),
                                          {k: v for k, v in facts.items() if k not in ("query", "status", "code", "reason")})
            out.append({k: v for k, v in facts.items() if k != "query"})
        return out[0] if len(out) == 1 else out

    def audio(self, args):
        handle = args.get("handle")
        if not isinstance(handle, str) or not handle or len(handle) > 120:
            raise code_runner.Refusal("invalid_arguments", "Pass handle, such as clip:c1.")
        verdict = guards.run("before_call", self.chat.hook_event(tool_name="assistant_run_code_audio",
                                                                 tool_input=dict(handle=handle)), recording=self.chat)
        if verdict.block:
            raise code_runner.Refusal("blocked_by_hook", verdict.block)
        name = args.get("view") or views.DRAFT
        if name not in views.NAMES:
            raise code_runner.Refusal("invalid_arguments", "view is draft or saved.")
        store = self.chat.studio.workflow.plans.store
        key, note = self._key(handle, store, name)
        try:
            import soundfile

            data, rate = soundfile.read(str(store.artifacts.path(key)), dtype="float32", always_2d=True)
        except Exception:  # noqa: BLE001 - an unreadable take is a refusal, not a crash
            raise code_runner.Refusal("unreadable_audio", "This audio cannot be read.") from None
        if len(data) / rate > MAX_INPUT_SECONDS:
            raise code_runner.Refusal("too_long", f"Programs read at most {int(MAX_INPUT_SECONDS)} seconds of audio.")
        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", handle)[:60] + f"_{len(self.inputs) + 1}.wav"
        # The input folder is outside the program's writable area; O_EXCL|O_NOFOLLOW refuses anything planted.
        fd = os.open(os.path.join(self.input_dir, stem), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as f:
            soundfile.write(f, data, rate, subtype="FLOAT", format="WAV")
        self.inputs.append(key)
        out = dict(file=os.path.relpath(os.path.join(self.input_dir, stem), self.scratch),
                   seconds=round(len(data) / rate, 3), sample_rate=int(rate), channels=int(data.shape[1]))
        if note:
            out["note"] = note
        return out

    def _key(self, handle, store, name=views.DRAFT):
        """The storage key behind a handle the program may read, and the view's note on that handle, if any.

        Reading audio is a read: a clip or take handle from another revision or view reads the same object
        as the requested view shows it now (views.View.admit).
        """
        if "@" in handle:
            try:
                parsed = handles.parse(handle, ("clip", "asset", "draft"))
            except ValueError as ex:
                feedback = getattr(ex, "feedback", None) or {}
                raise code_runner.Refusal(feedback.get("code") or "unknown_handle",
                                          feedback.get("reason") or "Use a handle returned by list or read.") from None
            if parsed.kind == "draft":
                return self._draft(parsed, store), None
            from .primitives import resolve

            try:
                # The same view as the reads: a pending draft's after-state unless the program asks for saved.
                view = views.timeline(self.chat, name)
                note = view.admit(parsed)
                clip = resolve(view.project, parsed, view)
            except (AttributeError, KeyError, ValueError) as ex:
                feedback = getattr(ex, "feedback", None) or {}
                raise code_runner.Refusal(feedback.get("code") or "unknown_handle",
                                          feedback.get("reason") or "Use a handle returned by list or read.") from None
            if parsed.kind == "asset":
                return clip.takes[int(parsed.id.rpartition(".")[2]) - 1], note
            if not clip.take:
                raise code_runner.Refusal("unknown_handle", "That clip has no audio a program may read.")
            return clip.take, note
        kind, _, ident = handle.partition(":")
        if kind == "draft":
            return self._draft(handles.Handle("draft", ident, ident[:8]), store), None
        if kind != "clip":
            ident = handle
        try:
            project = views.timeline(self.chat, name).project
            clip = project.clip(ident)
            track = project.track(clip.track)
        except (AttributeError, KeyError, ValueError):
            raise code_runner.Refusal("unknown_handle", "No clip with that handle in the selected project.") from None
        if hidden(track) or not clip.take:
            raise code_runner.Refusal("unknown_handle", "That clip has no audio a program may read.")
        return clip.take, None

    @staticmethod
    def _draft(handle, store):
        key = handle.id
        if handle.revision == key[:8] and store.artifacts.exists(key) and store.artifacts.record(key).get("op") == OP:
            return key
        raise code_runner.Refusal("unknown_handle", "No draft audio has that handle.")


def _redact(value, scratch, base=None):
    """Host paths out of every string in a value, keys included, however deeply nested."""
    if isinstance(value, dict):
        return {_redact(k, scratch, base): _redact(v, scratch, base) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v, scratch, base) for v in value]
    if not isinstance(value, str):
        return value
    text = value.replace(scratch + "/", "").replace(scratch, ".")
    if base:
        text = text.replace(base + "/", "").replace(base, ".")
    return _PATHS.sub("<path>", text)


def _licence(store, inputs):
    """Outputs are no freer than the audio they were made from."""
    records = [store.artifacts.record(k).get("licence") or DEFAULT_LICENCE for k in dict.fromkeys(inputs)]
    if not records:
        return dict(DEFAULT_LICENCE)
    outputs = next((r.get("outputs") for r in records if r.get("outputs") != "unrestricted"), "unrestricted")
    commercial = "yes" if all(r.get("commercial_use") == "yes" for r in records) else "no"
    return dict(outputs=outputs, commercial_use=commercial)


def _copy_out(folder_fd, name, host):
    """Copy one out/ file to a host-only folder without following links. None when it is not a plain file."""
    import stat

    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder_fd)
    except OSError:
        return None, "Only WAV files in out/ become draft assets."
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(src.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return None, "Only WAV files in out/ become draft assets."
        if info.st_size > MAX_ASSET_BYTES:
            return None, "The file is too large."
        copy = os.path.join(host, f"{len(os.listdir(host))}.wav")
        with open(copy, "xb") as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)
            if dst.tell() > MAX_ASSET_BYTES:
                return None, "The file is too large."
    return copy, None


def _collect(scratch, store, inputs, host):
    """Draft audio from out/: plain WAV files that pass the checks. Others are listed with a reason.

    Runs after the program has stopped. The folder is opened with O_NOFOLLOW and every file through its
    descriptor, so a link the program planted is refused rather than followed; checks read a host-only copy.
    """
    import numpy as np
    import soundfile

    assets, rejected = [], []
    try:
        folder_fd = os.open(os.path.join(scratch, "out"), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return assets, rejected
    try:
        names = sorted(os.listdir(folder_fd))[:64]
        for raw in names:
            name = raw[:80]
            if not raw.lower().endswith(".wav"):
                rejected.append(dict(file=name, reason="Only WAV files in out/ become draft assets."))
                continue
            if len(assets) >= MAX_ASSETS:
                rejected.append(dict(file=name, reason=f"At most {MAX_ASSETS} assets per program."))
                continue
            path, reason = _copy_out(folder_fd, raw, host)
            if path is None:
                rejected.append(dict(file=name, reason=reason))
                continue
            asset = _check(path, name, store, inputs, np, soundfile)
            (assets if "handle" in asset else rejected).append(asset)
    finally:
        os.close(folder_fd)
    return assets, rejected


def _check(path, name, store, inputs, np, soundfile):
    """Draft audio from one host-side copy, or a rejection with a reason."""
    try:
        meta = soundfile.info(str(path))
        seconds = meta.frames / meta.samplerate if meta.samplerate else 0
        if meta.format != "WAV" or not 1 <= meta.channels <= 2 or not RATES[0] <= meta.samplerate <= RATES[1]:
            raise ValueError("Use a mono or stereo WAV between 8 and 192 kHz.")
        if not 0.01 <= seconds <= MAX_SECONDS:
            raise ValueError(f"Audio must last between 0.01 and {int(MAX_SECONDS)} seconds.")
        data, _ = soundfile.read(str(path), dtype="float32")
        if not np.isfinite(data).all():
            raise ValueError("The audio has non-finite samples.")
    except (RuntimeError, ValueError, OSError, soundfile.LibsndfileError) as ex:
        reason = str(ex) if isinstance(ex, ValueError) and not isinstance(ex, soundfile.LibsndfileError) else \
            "The file is not a readable WAV."
        return dict(file=name, reason=reason)
    key = store.artifacts.put(Path(path), ext="wav", name=f"run_code {name}", origin="made", op=OP,
                              inputs=list(dict.fromkeys(inputs)), licence=_licence(store, inputs))
    return dict(handle=handles.draft(key), file="out/" + name, seconds=round(seconds, 3),
                sample_rate=int(meta.samplerate), channels=int(meta.channels))


def _scratch(store):
    """A fresh folder for one program, in the draft area: never the studio folder itself.

    It holds work/ (the program's only writable folder), in/ (inputs the host writes; the program may read them)
    and host/ (copies the host checks; the program cannot see it).
    """
    workspace = getattr(store, "workspace", None)
    root = Path(workspace, "studio", "drafts", "run_code") if workspace else Path(tempfile.gettempdir(), "kakapo-run-code")
    root.mkdir(parents=True, exist_ok=True)
    return os.path.realpath(tempfile.mkdtemp(prefix="p-", dir=root))


def _value(value, scratch, base=None):
    value = _redact(value, scratch, base)
    text = json.dumps(value, ensure_ascii=False)
    if len(text) <= VALUE:
        return value
    return dict(truncated=True, preview=text[:VALUE])


def run(chat, query, *, budget=None):
    """Run the model's program and return one result for the model. Never raises for the program's own faults."""
    ok, reason = sandbox.available()
    if not ok:
        return results.ToolResult(results.REFUSED, "sandbox_unavailable", reason).public()
    try:
        budgets.require("code_s")
    except budgets.BudgetExceeded as exc:
        return results.from_exception(exc).public()
    store = chat.studio.workflow.plans.store
    base = _scratch(store)
    scratch, inputs, host = (os.path.join(base, name) for name in ("work", "in", "host"))
    for folder in (scratch, inputs, host):
        os.mkdir(folder, 0o700)
    bridge = _Bridge(chat, scratch, inputs)
    budget = budget or code_runner.Budget(output=OUTPUT)
    if (left := budgets.remaining("code_s")) is not None and left < budget.limits.wall_s:
        # The program also stops when the conversation's program time runs out.
        budget = replace(budget, limits=replace(budget.limits, wall_s=max(1.0, left)))
    try:
        Path(scratch, "out").mkdir()
        outcome = code_runner.run(query.code, scratch, bridge.menu(), bridge, budget=budget,
                                  cancel=cancellation.current(), readonly=(inputs,))
        assets, rejected = _collect(scratch, store, bridge.inputs, host) if outcome.status == "ok" else ([], [])
    except RuntimeError as ex:  # the platform cannot confine it after all
        return results.ToolResult(results.REFUSED, "sandbox_unavailable", _redact(str(ex)[:200], scratch, base)).public()
    except Exception as ex:  # noqa: BLE001 - never let a host fault escape the turn
        print(f"run_code stopped ({type(ex).__name__}).", flush=True)
        return results.ToolResult(results.FAILED, "worker_error", "The program's worker stopped unexpectedly.").public()
    finally:
        # rmtree removes links without following them.
        shutil.rmtree(base, ignore_errors=True)
    budgets.charge("code_s", outcome.seconds)
    common = dict(calls=outcome.calls, seconds=outcome.seconds)
    if outcome.status == "ok":
        facts = dict(status=results.OK, value=_value(outcome.value, scratch, base),
                     stdout=_redact(outcome.stdout, scratch, base), stderr=_redact(outcome.stderr, scratch, base),
                     truncated=outcome.truncated, assets=assets, **common)
        if rejected:
            facts["rejected_files"] = rejected
    elif outcome.status == "error":
        facts = results.ToolResult(results.FAILED, "program_error", f"The program raised {outcome.error_type}.", dict(
            type=outcome.error_type, traceback=_redact(outcome.traceback, scratch, base),
            stdout=_redact(outcome.stdout, scratch, base), stderr=_redact(outcome.stderr, scratch, base),
            **common)).public()
    elif outcome.status in ("limit", "cancelled"):
        limit = outcome.limit
        sentence = {"time": f"The program ran longer than {budget.limits.wall_s:g} seconds.",
                    "cpu": f"The program used more than {budget.limits.cpu_s} seconds of processor time.",
                    "memory": f"The program used more than {budget.limits.memory_bytes // 1024 ** 2} MB of memory.",
                    "calls": f"The program called tools more than {budget.calls} times.",
                    "output": "The program sent too much data to Studio.",
                    "disk": f"The program wrote more than {budget.limits.disk_bytes // 1024 ** 2} MB of files.",
                    "cancelled": "The program was stopped."}.get(limit, "The program was stopped by a limit.")
        facts = results.ToolResult(results.FAILED, "cancelled" if limit == "cancelled" else f"{limit}_limit",
                                   sentence, common).public()
    else:
        facts = results.ToolResult(results.FAILED, "worker_error", "The program's worker stopped unexpectedly.",
                                   common).public()
    chat.event("code/run", status=facts["status"], code=facts.get("code", ""), program=query.code[:4000],
               calls=outcome.calls, seconds=outcome.seconds, assets=[a["handle"] for a in facts.get("assets", ())])
    return facts
