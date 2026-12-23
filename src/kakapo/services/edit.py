"""The host's side of editing a line's recording (as services/speak.py is of speech): the chapter's line editor through
an edit_speech/1 plugin's worker.

    editor = EditService(root, pool=pool, registry=registry)   # the studio gives it the pool of its speech and plan jobs
    editor.available                                           # a plugin for the line editor is installed here
    editor.edit(path, text, ops, enhance, options, job=..., instructions=..., speaker_audio=...)

The plugin is found in the registry, never by name: one that is protocol 1, serves edit_speech/1, has a variant here and
declares in its [op.options] every option the line editor sends (EDITOR_OPTIONS: the model's settings, instructions
written by hand, clean-up, the voice's clips). It runs in the pool the studio's plan jobs use, in the speech engine's GPU
lane, so a project's Change the Words step and the chapter's Edit are made by one worker, and a line is never generated
and edited at once. Nothing falls back to another path: when no plugin is installed the page is told so (NOT_INSTALLED),
and when its worker does not start the edit fails with START_FAILED.

What stays in the host: checking the edits and the instruction they make (speech_edit.py, which reads the plugin's own
lowering.py, so the page shows what the worker will give the model), the source's checks (in the workspace, at most
40 s), the line's voice clips that speaker guidance keeps (server.py), and the edit cache: studio/cache/edits/ed_<key>.wav
with ed_<key>.json beside it, keyed by the source file, its words, the instruction, the settings and the variant's
precision, as before. One edit is one run of one item: the item has the line's words, its edits and the seed; the run's
options have the model's settings and, when given, the instructions written by hand, the clean-up and the voice's clips.
The worker makes the passes itself.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading

import soundfile as sf

from kakapo import speech_edit
from kakapo.runtime import protocol

OP = "edit_speech/1"
PREFIX = "ed_"  # this path's files in the edit cache (marking.py names them dots.tts-edit's)
MAX_SOURCE_S = 40.0  # the makers' playground edits at most 40 s at once
SETTINGS = ("num_steps", "guidance_scale", "speaker_scale", "use_xvector", "ode_method")
EDITOR_OPTIONS = (*SETTINGS, "instructions", "enhance", "speaker_audio")
# the sentences the page has always shown when the editing model is not installed, or did not start
NOT_INSTALLED = "the editing model (dots.tts.edit) is not installed: set KAKAPO_DOTS_PYTHON"
START_FAILED = "the editing model did not start, see {log}"
# the environment variables a variant's own precision is read from (part of the cache key: another precision, another take)
PRECISION = {"mlx": ("KAKAPO_DOTS_MLX_DTYPE", "float32"), "cuda": ("KAKAPO_DOTS_PRECISION", "bfloat16")}


class Cancelled(Exception):
    """The edit was stopped."""


class NotInstalled(RuntimeError):
    """No plugin for the line editor is installed here (NOT_INSTALLED)."""


class EditService:
    model_name = "dots.tts.edit"

    def __init__(self, root, pool=None, registry=None, gpu_lock=None, installed=None, idle_unload_s=None):
        """root: the workspace. pool: the worker pool (default one of its own, whose GPU lane is gpu_lock). registry: the
        plugin registry, or a function returning the current one (default the workspace's). installed(plugin) -> whether
        its environment and weights are here (default runtime/setup.state). idle_unload_s: unload the worker after this
        many seconds without an edit (default KAKAPO_EDIT_IDLE_UNLOAD_S, 600)."""
        self.root = str(root)
        self.cache = os.path.join(self.root, "studio/cache/edits")
        self._pool, self._gpu_lock = pool, gpu_lock
        self._registry = registry
        self._installed = installed
        self.idle_unload_s = float(os.environ.get("KAKAPO_EDIT_IDLE_UNLOAD_S") or 600) if idle_unload_s is None else idle_unload_s
        self.counts = {"edits": 0, "cancelled": 0}
        self._secs_per_unit = None  # seconds per (second of source x step): the estimate behind the progress bar
        self._busy = False
        self._lock = threading.Lock()  # one edit at a time, as the page makes them
        self._stop = threading.Event()

    # ---------------- which plugin
    @property
    def registry(self):
        if callable(self._registry):
            return self._registry()
        if self._registry is None:
            from kakapo.runtime import registry

            self._registry = registry.load(workspace=self.root)
        return self._registry

    @property
    def pool(self):
        if self._pool is None:
            from kakapo.runtime.pool import Pool

            self._pool = Pool(workspace=self.root, gpu_lock=self._gpu_lock)
        return self._pool

    def plugin(self):
        """The plugin that makes the line editor's edits here, or None."""
        for p in self.registry.plugins():
            o = p.manifest.op(OP) if p.manifest.serves(OP) else None
            if o is not None and p.manifest.protocol == 1 and p.variant is not None and all(k in o.options for k in EDITOR_OPTIONS):
                return p
        return None

    def installed(self, p) -> bool:
        if self._installed is not None:
            return bool(self._installed(p))
        from kakapo.runtime import setup

        try:
            return bool(setup.state(p, self.root).get("installed"))
        except Exception:
            return False

    @property
    def available(self):
        p = self.plugin()
        return p is not None and self.installed(p)

    def takes(self, name, p=None):
        """Whether the plugin's variant here takes the run option `name` (an option may name the variants that take it)."""
        p = p or self.plugin()
        if p is None:
            return False
        spec = p.manifest.op(OP).options.get(name)
        return spec is not None and p.variant.name in spec.get("variants", [p.variant.name])

    # ---------------- the worker, as the old engine's was shown and controlled
    def _client(self, p=None):
        from kakapo.runtime.pool import slot_of

        p = p or self.plugin()
        return self.pool.clients.get(slot_of(p)) if p is not None and self._pool is not None else None

    def sync(self, p):
        c = self.pool.client(p)
        c.idle_unload_s = self.idle_unload_s
        return c

    @property
    def loaded(self):
        c = self._client()
        return bool(c is not None and c.loaded)

    @property
    def progress(self):
        """The edit being made: {job, frac, stage, started, expected_s}, or None."""
        c = self._client() if self._busy else None
        return c.progress if c is not None else None

    def status(self):
        from kakapo.runtime.worker import default_stats

        c = self._client()
        st = c.status() if c is not None else {**default_stats(), "loaded": False, "busy": False, "idle_s": 0}
        return {**st, **self.counts, "available": self.available, "busy": self._busy or bool(st.get("busy"))}

    def cancel(self):
        """Stop the edit being made. False when nothing is being edited."""
        if not self._busy:
            return False
        self._stop.set()
        p = self.plugin()
        if p is not None:
            self.pool.cancel(p)
        return True

    def unload(self):
        """Free the editing model's memory now (waits for the edit being made); it loads again on the next edit."""
        c = self._client()
        if c is not None:
            c.unload()

    def close(self):
        p = self.plugin() if self._pool is not None else None
        if p is not None:
            self.pool.stop(p)

    # ---------------- editing
    def _tag(self, p):
        """What, besides the request, makes another take of the same edit: the variant and its precision."""
        name, default = PRECISION.get(p.variant.backend, ("", ""))
        return [p.variant.backend, (os.environ.get(name) or default).lower()] if name else [p.variant.backend]

    def edit(self, source, text, ops, enhance=False, opts=None, job=None, use_cache=True, instructions=None, speaker_audio=None):
        """Edit the recording `source` (a wav of the words `text`) as the operations say, or as `instructions` written by
        hand say (one per pass). Returns {"path", "dur", "secs", "cached", "instruction" (one line per pass), "passes",
        "target_text", "use_xvector", "ops", "options"}. speech_edit.EditError when the edits are not possible, Cancelled
        when stopped, NotInstalled when no plugin is installed, RuntimeError when the model failed or did not start.
        speaker_audio: recordings of the voice whose mean voice print speaker guidance steers toward (only a variant
        that takes them; default: the source's own)."""
        c = speech_edit.compile_code(text, instructions) if instructions else speech_edit.compile_edit(text, ops, enhance)
        o = speech_edit.options(opts)
        source = os.path.realpath(os.path.join(self.root, source))
        if not os.path.isfile(source):
            raise speech_edit.EditError("the line's recording is gone; generate it again")
        dur = sf.info(source).duration
        if dur > MAX_SOURCE_S:
            raise speech_edit.EditError(f"the recording is {dur:.0f} s; the editing model takes at most {MAX_SOURCE_S:.0f} s")
        p = self.plugin()
        if p is None or not self.installed(p):
            raise NotInstalled(NOT_INSTALLED)
        from kakapo.runtime import model_options

        defaults = model_options.resolve(self.root, p, OP)
        if defaults:
            o = speech_edit.options({**defaults, **(opts or {})})
            if not instructions and defaults.get("enhance") and not enhance:
                c = speech_edit.compile_edit(text, ops, True)
        st = os.stat(source)
        spk = sorted(os.path.realpath(os.path.join(self.root, x)) for x in (speaker_audio or [])) if self.takes("speaker_audio", p) else []
        key = hashlib.sha1(json.dumps([source, st.st_size, st.st_mtime_ns, text, c["instruction"], o, *self._tag(p), *([spk] if spk else [])],
                                      ensure_ascii=False).encode()).hexdigest()[:16]
        os.makedirs(self.cache, exist_ok=True)
        out = os.path.join(self.cache, f"{PREFIX}{key}.wav")
        meta = out[:-4] + ".json"
        base = {"instruction": c["instruction"], "ops": c["ops"], "options": o, "passes": len(c["passes"])}
        if use_cache and os.path.exists(out) and os.path.exists(meta):
            with open(meta) as f:
                m = json.load(f)
            return {**base, "path": out, "dur": sf.info(out).duration, "secs": 0.0, "cached": True,
                    "target_text": m.get("target_text", c["target_text"]), "use_xvector": m.get("use_xvector")}
        item = {"key": key, "audio": source, "text": text, "edits": c["ops"], "seed": o["seed"], "out": out}
        run = {k: o[k] for k in SETTINGS}
        if instructions:
            run["instructions"] = [x["instruction"] for x in c["passes"]]  # as written: the worker runs them, not the edits
        elif enhance:
            run["enhance"] = True
        if spk:
            run["speaker_audio"] = spk
        units = dur * o["num_steps"]
        got, secs = self._run(p, item, run, units, job)
        self.counts["edits"] += 1
        per = secs / max(units, 1e-6)
        self._secs_per_unit = per if self._secs_per_unit is None else 0.7 * self._secs_per_unit + 0.3 * per
        native = (got.get("lowering") or {}).get("native") or {}
        target, used = got.get("said") or c["target_text"], native.get("use_xvector")
        with open(meta, "w") as f:
            json.dump({"target_text": target, "use_xvector": used, **base}, f, ensure_ascii=False)
        return {**base, "path": out, "dur": round(float(got["audio"]["dur"]), 2), "secs": round(secs, 2), "cached": False,
                "target_text": target, "use_xvector": used}

    def _run(self, p, item, run, units, job):
        """One run of one item on the plugin's worker, in the GPU lane: (the item's result, the run's seconds)."""
        try:
            c = self.sync(p)
        except RuntimeError:  # its environment is not set up
            raise NotInstalled(NOT_INSTALLED) from None
        was_loaded, loads = c.loaded, c.stats.get("loads", 0)
        expected = units * self._secs_per_unit if self._secs_per_unit else None
        try:
            with self._lock:
                self._stop.clear()
                self._busy = True
                try:
                    r = self.pool.run(p, OP, [item], options=run, job=job, should_stop=self._stop.is_set, expected=expected)
                finally:
                    self._busy = False
        except protocol.Cancelled:
            self.counts["cancelled"] += 1
            raise Cancelled("edit stopped") from None
        except (RuntimeError, protocol.WorkerError) as ex:
            c = self._client(p)
            if not was_loaded and not isinstance(ex, protocol.OutOfMemory) and (c is None or c.stats.get("loads", 0) == loads):
                raise RuntimeError(START_FAILED.format(log=self.pool.log_path)) from None  # it never started or loaded
            raise RuntimeError(str(ex) or "the edit failed") from None
        got = (r.get("items") or [{}])[0]
        if not got.get("ok"):
            err = got.get("error") or {}
            if err.get("code") == "invalid":
                raise speech_edit.EditError(err.get("message") or "the edit is not possible")
            raise RuntimeError(err.get("message") or "the edit failed")
        return got, float(r.get("secs") or 0.0)
