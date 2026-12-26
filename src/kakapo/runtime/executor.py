"""Running a plan of operation calls against a project (docs/design/CONTRACTS.md sections 5 and 9).

    ex = Executor(workspace, registry, pool, artifacts, store)
    job = ex.start("p-3f9a", [{"op": "separate/1", "clip": "c1", "args": {}}])
    ex.status(job)        # see status() for the shape
    ex.cancel(job)

For each step: the operation's binding (ops/bindings.py) checks it; a plugin is chosen (the step's `plugin` when given,
otherwise select.choose with the needs the binding derives, the project's licence policy, the backend, the platform, the
memory budget and what is installed) and the reason kept in English and Chinese; each item's request key is computed
(SHA-256 over the canonical JSON of the operation, the plugin id and version, the variant, the weights, the worker's
reported settings, and the item with output paths removed and every input replaced by its artifact key); a key already
in the artifact store is reused without running anything; the rest are run through the pool, each output stored with
its full record, and the binding puts the results on the timeline. A failed item marks its clip failed with the plain
sentence and the job goes on; cancel stops the running step and leaves earlier steps' results in place.

A step may build on an earlier step of the same plan (CONTRACTS.md section 9.1): wherever it expects a clip id (`clip`,
`args.clip`, `args.clips` and its items, `args.voice.refs` items) it may give {"step": n} (every clip step n touched, in
order), {"step": n, "pick": "speech"} (the clip of that stem, kind or track) or {"step": n, "pick": 2} (the third).
start() checks what can be checked before running (the shape, an earlier index, the args that need no project);
references are resolved when the step starts, and a step whose reference cannot be resolved fails with one plain
sentence while the steps that do not depend on it still run.

A result that is not audio (a transcript, a translation) is kept the same way: the binding's collect() writes it as one
JSON file, stored as an artifact under the item's request key, so the same request again runs nothing.

Jobs run on one background thread, in the order they were started. Only protocol 1 plugins are run here; the legacy
workers (protocol 0) are still driven by the studio's own engines. Nothing here knows any particular model."""
from __future__ import annotations

import copy
import hashlib
import json
import secrets
import shutil
import threading
import time
from pathlib import Path

from kakapo import budgets
from kakapo.ops import bindings as ops
from kakapo.runtime import discovery, model_options, plans, progress, protocol, recovery, select, voice_reference
from kakapo.runtime.plans import PlanError
from kakapo.runtime.pool import EnvironmentMissing, weights_identity

KEEP_JOBS = 200  # finished jobs whose status can still be asked for


def canonical(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def keyed_item(item, inputs, outputs):
    """The item as its request key sees it: "key" and every output path removed, every input path replaced by
    "artifact:<key>"."""
    outs = {str(p) for p in outputs.values()}

    def walk(x):
        if isinstance(x, dict):
            out = {}
            for k, v in x.items():
                if k == "key":
                    continue
                w = walk(v)
                if w is not _DROP:
                    out[k] = w
            return out if out or not x else _DROP
        if isinstance(x, list):
            return [w for w in (walk(v) for v in x) if w is not _DROP]
        if isinstance(x, str):
            p = ops.path_of(x)
            if p in outs:
                return _DROP
            if p in inputs:
                return f"artifact:{inputs[p]}"
        return x

    got = walk(copy.deepcopy(item))
    return {} if got is _DROP else got


_DROP = object()


def request_key(op, plugin, settings, keyed) -> str:
    v = plugin.variant
    # Keep old takes playable. Re-render requests whose model inputs or output leveling changed.
    if op == "convert_voice/1":
        settings = {"conversion_revision": 4, "settings": settings or {}}
    elif op == "speak/1" and (keyed.get("voice") or {}).get("refs"):
        settings = {"reference_revision": 1, "settings": settings or {}}
    return hashlib.sha256(canonical({"op": op, "plugin": plugin.id, "version": plugin.manifest.version,
                                     "variant": v.name if v else None, "weights": weights_identity(v),
                                     "settings": settings or {}, "item": keyed}).encode("utf-8")).hexdigest()


def output_request_key(rk, name, outputs) -> str:
    """The request key an output is indexed under: the item's own for an item with one output, "<key>#<name>" when an
    item makes several (stems), so each is found again by name."""
    return rk if len(outputs) == 1 else f"{rk}#{name}"


def error_sentence(ex, plugin_name="The model") -> str:
    """A worker's typed error as one plain sentence."""
    if isinstance(ex, protocol.Cancelled):
        return "Stopped."
    if isinstance(ex, protocol.OutOfMemory):
        return f"{plugin_name} ran out of memory."
    if isinstance(ex, protocol.WorkerError):
        msg = (ex.message or "").strip()
        if not msg or msg == ex.code:
            return {"invalid": f"{plugin_name} did not accept the request.", "unsupported": f"{plugin_name} cannot do this."}.get(
                ex.code, f"{plugin_name} could not do this.")
        return msg if msg.endswith((".", "!", "?", "。")) else msg + "."
    msg = str(ex).strip()
    return msg or f"{plugin_name} could not do this."


def plugin_view(plugin):
    return {"id": plugin.id, "name": plugin.name, "version": plugin.manifest.version,
            "variant": plugin.variant.name if plugin.variant else None}


class _Job:
    def __init__(self, jid, project_id, plan):
        self.id, self.project, self.plan = jid, project_id, plan
        self.state, self.error = "queued", None
        self.created, self.started, self.finished = time.time(), None, None
        self.current = None              # index of the step being made
        self.plugin = None               # the plugin of the step being made (for cancel and progress)
        self.stop = threading.Event()
        self.budget = None               # the assistant budget scope it was queued in (kakapo/budgets.py)
        self.voice_preview = False
        self.steps = [{"index": i, "op": (ops.binding_for(s["op"]).op if ops.binding_for(s["op"]) else s["op"]),
                       "state": "waiting", "plugin": None, "reason": None, "remote": None, "frac": 0.0, "stage": "", "cache_hit": None,
                       "items": 0, "failed_items": 0, "clips": [], "artifacts": [], "error": None, "secs": None}
                      for i, s in enumerate(plan)]


class Executor:
    def __init__(self, workspace, registry, pool, artifacts, store, choose=select.choose, policy=None, budget=None,
                 installed=None, platform=None, bindings=None, log=print, prefer=None, prefer_step=None):
        """registry: runtime.registry.Registry. pool: runtime.pool.Pool. artifacts: ArtifactStore. store: ProjectStore.
        choose: select.choose or a stand-in. policy: None (each project's own), a policy name, or policy(project) -> name.
        budget() -> GB free for models (default memory.budget_gb; None: no limit). installed() -> the ids of plugins ready
        to run (default: the setup checks used by the Models screen). platform: default this computer's.
        bindings: {op: Binding} (default ops.bindings.BINDINGS). prefer(op, installed) -> (chosen, default): the plugin ids
        the studio's own steps of op use (services.steps.for_op), passed to choose as `preferred` and `default`, so a
        timeline uses what a book does (default: neither). prefer_step(op, step) supplies this pair only when the
        caller explicitly names the studio step. It does not bypass the normal eligibility checks."""
        self.workspace = Path(workspace)
        self.registry, self.pool, self.artifacts, self.store = registry, pool, artifacts, store
        self.reload = None  # () -> Registry: set by the studio, so a plugin added while it runs is found (refresh())
        self.choose, self.policy = choose, policy
        self.budget = budget
        self.installed = installed
        if platform is None:
            from kakapo.runtime.manifest import current_platform

            platform = registry.platform or current_platform()
        self.platform = platform
        self.bindings = bindings or ops.BINDINGS
        self.log = log
        self.prefer = prefer
        self.prefer_step = prefer_step
        self.jobs = {}
        self.queue = []
        self._lock = threading.RLock()
        self._wake = threading.Condition(self._lock)
        self._thread = None

    # ---------------- bindings and plugins
    def binding(self, op):
        if op in self.bindings:
            return self.bindings[op]
        return next((b for b in self.bindings.values() if b.name == op), None)

    def candidates(self, op):
        """The plugins that may be chosen for `op`: those here that serve it and speak protocol 1."""
        return [discovery.for_selection(p, self.workspace, op) for p in self.registry.serving(op) if p.manifest.protocol == 1]

    def local_choice(self, op, needs, ready, project, *, exclude=(), step=None):
        """Read-only review and recovery respect the project's policy and never select a remote model."""
        installed = set(ready).difference(exclude)
        return self.local_proposal(op, needs, installed, project, eligible=installed, step=step)

    def local_proposal(self, op, needs, installed, project, *, eligible=None, step=None, requested=None):
        """Rank ready local workers first, then compatible setup candidates.

        For planning only. A suggestion outside installed must never be executed.
        local_choice restricts this same search to ready workers for execution.
        """
        from kakapo.runtime import setup

        if step is not None and self.prefer_step:
            chosen, default = self.prefer_step(op, step)
        else:
            chosen, default = self.prefer(op, installed) if self.prefer else (None, None)
        # Only an explicit provider may opt into a manual-only operation.
        # Keep the full capability, licence, platform and memory checks below.
        if requested:
            chosen = requested
            eligible = {requested} if eligible is None else {requested}.intersection(eligible)
        # A locally installed worker can still require a live service. Review
        # and recovery never send media through a network-at-run variant.
        candidates = [
            p for p in self.candidates(op) if (eligible is None or p.id in eligible)
            and (variant := select.local_variant(p.manifest, self.registry.backend, self.platform))
            and variant.network != "run"
            and (p.id in installed or not variant.env or setup.makes_env(p) or setup.env_ready(p, self.workspace))
        ]
        policy = self._policy(project) if project else "commercial-safe"
        return self.choose(op, needs, candidates, policy, self.registry.backend, self.platform,
                           self._budget(), installed, preferred=chosen, default=default, remote=False)

    def ready(self) -> set:
        """The ids of the plugins set up here: those a step can run with now (the others need their download first)."""
        return self._installed()

    def _installed(self):
        if self.installed is not None:
            return set(self.installed())
        from kakapo.runtime import setup
        from kakapo.runtime.pool import default_env_python

        def environment(plugin, workspace):
            if self.pool.env_python is default_env_python:
                return setup.env_ready(plugin, workspace)
            return bool(self.pool.env_python(plugin))

        out = set()
        for p in self.registry.plugins():
            if p.variant is None or p.manifest.protocol != 1:
                continue
            try:
                if setup.state(p, self.workspace, discover=False, env_check=environment)["ready"]:
                    out.add(p.id)
            except Exception:
                pass
        return out

    def _budget(self):
        if self.budget is not None:
            return self.budget()
        from kakapo import memory

        try:
            return memory.budget_gb()
        except Exception:
            return None

    def _policy(self, project):
        if self.policy is None:
            return project.policy or "personal"
        return self.policy(project) if callable(self.policy) else self.policy

    def refresh(self):
        """Read the plugins again, when the studio said how (reload): before a plan is checked or previewed."""
        if self.reload is not None:
            self.registry = self.reload()
        return self.registry

    def _remote(self, project):
        """(whether this project lets a step leave this computer, {plugin id: host} of the remote plugins set up)."""
        from kakapo.runtime import remote_config

        allowed = bool(getattr(project, "remote", False))
        try:
            return allowed, remote_config.hosts(self.workspace)
        except Exception:  # an unreadable remote.json never lets anything out
            return False, {}

    def _may_use(self, p, project):
        """StepError, with the reason in both languages, when the project's licence setting excludes plugin `p` (the
        rule the chooser applies, with the project's attestations)."""
        from kakapo.runtime import policy as licence_policy

        pol = self._policy(project)
        attested = licence_policy._attested_set(licence_policy.project_attested(project))
        if select.allowed(p.manifest, pol, attested):
            return
        en, zh = select.POLICY_WORDS.get(pol, (pol, pol))
        reason = {"en": f"{p.name} is excluded by the {en} licence setting.", "zh": f"{p.name} 被“{zh}”许可设置排除了。"}
        ex = ops.StepError(reason["en"])
        ex.reason = reason
        raise ex

    def pick(self, step, binding, project):
        """(plugin, reason {en, zh}) for a step; StepError, with the reason, when none can be used. Nothing is run: the
        plan preview asks this for steps whose references are not resolved yet."""
        name = step.get("plugin")
        if name:
            p = self.registry.get(name)
            if p is None or not p.manifest.serves(binding.op):
                raise ops.StepError(f"There is no plugin {name} that can {binding.name}.")
            if p.manifest.protocol != 1:
                raise ops.StepError(f"{p.name} is run by the studio's own engines, not in a plan.")
            self._may_use(p, project)  # naming a plugin never gets around the project's licence setting either
            remote, hosts = self._remote(project)
            v = select.variant_for(p.manifest, self.registry.backend, self.platform, remote)
            if v is None:  # naming a plugin never gets around the project's rule
                if select.remote_variant(p.manifest):
                    raise ops.StepError("This project keeps everything on this computer, and that model runs somewhere else.")
                raise ops.StepError(f"{p.name} does not run on this computer.")
            p = discovery.for_selection(p.using(v), self.workspace, binding.op)
            required = binding.requires(step) if hasattr(binding, "requires") else []
            if required and not select.supports(p, binding.op, required):
                lacks = [n.split(":", 1)[-1] for n in required if not select.supports(p, binding.op, [n])]
                raise ops.StepError(f"{p.name} cannot make {', '.join(lacks)}: choose a model that can.")
            if p.remote:
                return p, select.remote_words(p.name, hosts.get(p.id, ""))
            return p, {"en": f"Using {p.name}, as the plan asks.", "zh": f"按计划使用 {p.name}。"}
        remote, hosts = self._remote(project)
        more = {"remote": True, "hosts": hosts} if remote else {}  # only then may a step be given to a model elsewhere
        installed = self._installed()
        chosen, default = self.prefer(binding.op, installed) if self.prefer else (None, None)
        more.update({k: v for k, v in (("preferred", chosen), ("default", default)) if v})
        c = self.choose(binding.op, binding.needs(step, project), self.candidates(binding.op),
                        self._policy(project), self.registry.backend, self.platform, self._budget(), installed, **more)
        if not c:
            ex = ops.StepError(c.reason.get("en") or "No model here can do this yet.")
            ex.reason = dict(c.reason)
            raise ex
        plugin = c.plugin if hasattr(c.plugin, "manifest") else self.registry.get(getattr(c.plugin, "id", c.plugin))
        if getattr(c, "variant", None) is not None and hasattr(plugin, "using"):
            plugin = plugin.using(c.variant)
        return plugin, dict(c.reason)

    def choice(self, step, project):
        """What would run a step, chosen as a job would choose it, without running anything:
        (plugin | None, reason {en, zh} | None, missing {en, zh} | None)."""
        b = self.binding(step.get("op"))
        if b is None:
            return None, None, {"en": f"There is no operation called {step.get('op')}.", "zh": f"没有叫 {step.get('op')} 的操作。"}
        try:
            plugin, reason = self.pick(step, b, project)
            ops.validate_voice_selection(step, plugin, b.op)
        except ops.StepError as ex:
            return None, None, dict(getattr(ex, "reason", None) or {"en": str(ex), "zh": str(ex)})
        return plugin, reason, None

    # ---------------- jobs
    def start(self, project_id, plan, *, preview_store=None, voice_preview=False) -> str:
        """Check the plan (check()) and queue it as a job; returns the job id. PlanError (with an HTTP status) to
        refuse. A preview uses a private copy of the project for the entire job, including dependent steps.
        The same queue, registry, licences, artifact cache and GPU lane govern both paths."""
        self.refresh()
        self.check(project_id, plan, preview_store=preview_store)
        jid = "j-" + secrets.token_hex(4)
        job = _Job(jid, project_id, copy.deepcopy(plan))
        job.store = preview_store or self.store
        if preview_store is not None:
            job.voice_preview = voice_preview
        # The assistant's budget scope follows the job into the executor's thread (kakapo/budgets.py).
        job.budget = budgets.current()
        with self._lock:
            self.jobs[jid] = job
            self.queue.append(job)
            self._trim_jobs()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name="executor", daemon=True)
                self._thread.start()
            self._wake.notify_all()
        return jid

    def check(self, project_id, plan, *, preview_store=None):
        """The project, when the plan could be queued; PlanError (with an HTTP status) otherwise. A step is
        {op, plugin?, args?, clip?}; where a clip id is expected it may be a reference to an earlier step, whose shape
        is checked here and whose clips are known only when the step starts."""
        project = plans.validate_plan(preview_store or self.store, project_id, plan)
        for i, step in enumerate(plan, 1):
            b = self.binding(step["op"])
            if b is None:
                raise PlanError(f"Step {i}: there is no operation called {step['op']}.")
            if step.get("plugin"):
                p = self.registry.get(step["plugin"])
                if p is None or not p.manifest.serves(b.op):
                    raise PlanError(f"Step {i}: there is no plugin {step['plugin']} that can {b.name}.")
            if "options" in step:
                if not step.get("plugin"):
                    raise PlanError(f"Step {i}: choose a model before setting its options.")
                try:
                    model_options.validate(p, b.op, step["options"], workspace=self.workspace)
                except ValueError as exc:
                    raise PlanError(f"Step {i}: {exc}") from None
            try:
                if plans.references(step):
                    b.static(step)  # the rest is checked when the step starts and its references are known
                else:
                    b.validate(step, project, self.artifacts)
            except ops.StepError as ex:
                raise PlanError(f"Step {i}: {ex}") from None
        return project

    def has_unfinished_jobs(self):
        with self._lock:
            return any(not j.finished for j in self.jobs.values())

    def _trim_jobs(self):
        done = [j for j in self.jobs.values() if j.finished]
        for j in sorted(done, key=lambda j: j.finished)[:max(0, len(done) - KEEP_JOBS)]:
            self.jobs.pop(j.id, None)

    def status(self, jid):
        """A job's status, or None when there is no such job:
        {id, project, state (queued | running | done | failed | cancelled), error, created, started, finished, frac,
         current, steps: [{index, op, state (waiting | running | done | failed | cancelled), plugin {id, name, version,
         variant} | null, reason {en, zh} | null, frac, stage, cache_hit, items, failed_items, clips, artifacts, error,
         secs}]}"""
        with self._lock:
            job = self.jobs.get(jid)
            if job is None:
                return None
            steps = [dict(s) for s in job.steps]
            cur, plugin = job.current, job.plugin
        now = time.time()
        if cur is not None and plugin is not None and steps[cur]["state"] == "running":
            live = self.pool.progress(plugin)
            if live is not None and live.get("job") == job.id:
                base = steps[cur].get("_base", (0, 1))
                steps[cur]["frac"] = round((base[0] + float(live.get("frac") or 0.0)) / max(base[1], 1), 4)
                step = steps[cur]
                step["stage"] = live.get("stage") or step["stage"]
                step["progress"] = progress.current(live, now)
                step["completed_items"] = step.get("completed_items", 0) + live.get("finished_items", 0)
        for s in steps:
            s.pop("_base", None)
            since = s.pop("_started", now)
            if s["state"] == "running":
                s.setdefault("progress", progress.snapshot(s["stage"], elapsed_seconds=max(0, now - since)))
                if (s.get("items") or 0) > 1 and "completed_items" in s:
                    s["progress"] = progress.snapshot(s["stage"], completed=s["completed_items"], total=s["items"], unit="items", elapsed_seconds=max(0, now - since))
            elif s["state"] == "done":
                s["completed_items"] = s.get("items") or 0
            s["clips"], s["artifacts"] = list(s["clips"]), list(s["artifacts"])
        n = len(steps)
        frac = sum(1.0 if s["state"] in ("done", "failed", "cancelled") else s["frac"] for s in steps) / max(n, 1)
        detail = progress.snapshot(job.state, elapsed_seconds=max(0, (job.finished or now) - (job.started or job.created)))
        if n > 1:
            detail = progress.snapshot(job.state, completed=sum(s["state"] == "done" for s in steps), total=n, unit="steps", elapsed_seconds=detail["elapsed_seconds"])
        elif cur is not None and "progress" in steps[cur]:
            detail = steps[cur]["progress"]
        return {"id": job.id, "project": job.project, "progress": detail, "state": job.state, "error": job.error, "created": job.created,
                "started": job.started, "finished": job.finished, "frac": round(frac, 4), "current": cur, "steps": steps}

    def cancel(self, jid):
        """Stop a job: a queued one never runs; a running one stops its step (earlier steps' results stay). Returns its
        status, or None when there is no such job."""
        with self._lock:
            job = self.jobs.get(jid)
            if job is None:
                return None
            if job.finished:
                return self.status(jid)
            job.stop.set()
            if job in self.queue:
                self.queue.remove(job)
                job.state, job.finished = "cancelled", time.time()
                for s in job.steps:
                    s["state"] = "cancelled"
                return self.status(jid)

        def keep_cancelling():  # the run may not have reached the worker yet: try until it stops or answers
            while not job.finished:
                with self._lock:
                    p, cur = job.plugin, job.current
                    running = cur is not None and job.steps[cur]["state"] == "running"
                if running and p is not None and self.pool.cancel(p, run_id=job.id):
                    return
                time.sleep(0.05)

        threading.Thread(target=keep_cancelling, daemon=True).start()
        return self.status(jid)

    def wait(self, jid, timeout=30.0):
        """Wait for a job to finish (for tests and scripts); returns its status."""
        t0 = time.time()
        while time.time() - t0 < timeout:
            st = self.status(jid)
            if st is None or st["state"] in ("done", "failed", "cancelled"):
                return st
            time.sleep(0.02)
        return self.status(jid)

    # ---------------- the background thread
    def _loop(self):
        while True:
            with self._lock:
                while not self.queue:
                    if not self._wake.wait(timeout=5.0) and not self.queue:
                        self._thread = None
                        return
                job = self.queue.pop(0)
                job.state, job.started = "running", time.time()
            try:
                with budgets.resume(job.budget):
                    self._run_job(job)
            except Exception as ex:  # never leave a job running
                self.log(f"executor: job {job.id} stopped by an error: {ex!r}")
                with self._lock:
                    job.error = error_sentence(ex)
                    for s in job.steps:
                        if s["state"] in ("waiting", "running"):
                            s["state"] = "failed"
                            s["error"] = s["error"] or job.error
            with self._lock:
                if job.stop.is_set():
                    job.state = "cancelled"
                elif job.error or any(s["state"] == "failed" for s in job.steps):
                    job.state = "failed"
                else:
                    job.state = "done"
                job.current, job.plugin, job.finished = None, None, time.time()
                job.store = None

    def _set(self, job, i, **kw):
        with self._lock:
            job.steps[i].update(kw)

    def _run_job(self, job):
        for i, step in enumerate(job.plan):
            if job.stop.is_set():
                for s in job.steps[i:]:
                    s["state"] = "cancelled"
                return
            with self._lock:
                job.current, job.plugin = i, None
            t0 = time.time()
            self._set(job, i, state="running", stage="choosing a model", _started=t0)
            try:
                self._run_step(job, i, step)
            except protocol.Cancelled:
                self._set(job, i, state="cancelled", stage="", error="Stopped.", secs=round(time.time() - t0, 3))
                for s in job.steps[i + 1:]:
                    s["state"] = "cancelled"
                return
            except budgets.BudgetExceeded as ex:
                # The assistant's budget refused or stopped the step: its numbers stay with the step for the caller.
                self._set(job, i, state="failed", stage="", error=str(ex), budget=ex.facts(), secs=round(time.time() - t0, 3))
                for s in job.steps[i + 1:]:
                    s["state"] = "cancelled"
                return
            except protocol.WorkerError as ex:
                # A load may fail before the worker starts the first batch.
                self._set(job, i, state="failed", stage="", error=error_sentence(ex), problem=recovery.problem(ex),
                          secs=round(time.time() - t0, 3))
                continue
            except (ops.StepError, EnvironmentMissing) as ex:
                self._set(job, i, state="failed", stage="", error=str(ex), secs=round(time.time() - t0, 3),
                          **({"reason": ex.reason} if getattr(ex, "reason", None) else {}))
                continue
            except Exception as ex:
                self.log(f"executor: step {i + 1} of job {job.id} failed: {ex!r}")
                self._set(job, i, state="failed", stage="", error=error_sentence(ex), secs=round(time.time() - t0, 3))
                continue
            self._set(job, i, state="done", frac=1.0, stage="", secs=round(time.time() - t0, 3))

    def _run_step(self, job, i, step):
        b = self.binding(step["op"])
        project = job.store.load(job.project)
        refs = plans.references(step)
        if refs:
            with self._lock:
                results = {ref["step"]: dict(job.steps[ref["step"]]) for ref in refs}
            step = plans.resolve(step, results, project)
        b.validate(step, project, self.artifacts)  # the project may have changed since the plan was queued
        plugin, reason = self.pick(step, b, project)
        ops.validate_voice_selection(step, plugin, b.op)
        with self._lock:
            job.plugin = plugin
        where = {"host": self._remote(project)[1].get(plugin.id, "")} if getattr(plugin, "remote", False) else None
        self._set(job, i, plugin=plugin_view(plugin), reason=reason, remote=where, stage="starting the model")
        try:
            options = model_options.resolve(self.workspace, plugin, b.op, project=project.id, overrides=step.get("options"))
        except ValueError as exc:
            raise ops.StepError(str(exc)) from None
        settings = self.pool.settings(plugin, should_stop=job.stop.is_set)
        discovery.record_settings(plugin, self.workspace, b.op, settings)  # what the loaded model says it makes
        if job.stop.is_set():
            raise protocol.Cancelled("stopped")
        tmp_root = self.workspace / "studio" / "tmp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        tmp = Path(tmp_root) / f"{job.id}-{i}"
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            self._make(job, i, step, b, plugin, settings, project, tmp, options)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _suggest(self, job, i, step, b, plugin, project, error):
        if job.stop.is_set() or job.steps[i].get("recovery"):
            return
        code = getattr(error, "code", protocol.FAILED)
        other = None
        if code in (protocol.OUT_OF_MEMORY, protocol.UNSUPPORTED) and not step.get("plugin"):
            try:
                chosen = self.local_choice(b.op, b.needs(step, project), self.ready(), project, exclude=(plugin.id,))
                other = chosen.plugin if chosen else None
            except Exception as ex:
                self.log(f"executor: no recovery suggestion for {b.op}: {ex!r}")
        self._set(job, i, recovery=recovery.suggestion(code, alternative=other), problem=recovery.problem(error))

    @staticmethod
    def _check_reference(plugin, prep):
        """Enforce declared limits on the resolved recordings, including inputs from earlier steps."""
        import soundfile as sf

        lengths = [sf.info(ref["audio"]).duration for ref in prep.item["voice"]["refs"]]
        try:
            voice_reference.validate_ranges(plugin, "convert_voice/1", lengths)
        except ValueError as exc:
            raise ops.StepError(str(exc)) from None

    def _make(self, job, i, step, b, plugin, settings, project, tmp, options):
        startup = model_options.resolve(self.workspace, plugin, "load/1")
        ctx = ops.Context(tmp=tmp, artifacts=self.artifacts, store=job.store)
        prepared = b.prepare(step, project, ctx)
        lic = plugin.manifest.licence
        licence = {"name": plugin.name, "outputs": lic.outputs, "commercial_use": lic.commercial_use, "weights": lic.weights,
                   "verified": lic.verified, "hosted_service": lic.hosted_service,
                   "conditions": list(lic.conditions)}  # everything the licence check reads (runtime/policy.py), kept with the audio
        clips, made, failed, misses, last = [], [], 0, [], None
        for prep in prepared:
            keyed = keyed_item(prep.item, prep.inputs, prep.outputs)
            if options:
                # The exact same resolved settings go into the cache, take record and worker.
                keyed = {**keyed, "model_options": options}
            if startup:
                keyed = {**keyed, "load_options": startup}
            rk = request_key(b.op, plugin, settings, keyed)
            prep.item["key"] = rk
            prep.target["_rk"], prep.target["_keyed"] = rk, keyed
            if b.op == "convert_voice/1":
                self._check_reference(plugin, prep)
            found = {}
            for name in prep.outputs:
                got = self.artifacts.lookup(output_request_key(rk, name, prep.outputs))
                if got:
                    found[name] = got[-1]
            if prep.outputs and len(found) == len(prep.outputs):
                if job.voice_preview:
                    self._check_audition(prep, self.artifacts.path(found["audio"]))
                if b.op == "convert_voice/1":
                    record = self.artifacts.record(found["audio"]) or {}
                    self._set(job, i, conversion_warning=(record.get("lowering") or {}).get("conversion_warning"))
                clips += b.apply(job.store, job.project, step, prep, found)
                made += list(found.values())
            else:
                misses.append(prep)
        self._set(job, i, items=len(prepared), cache_hit=not misses, clips=list(clips), artifacts=list(made))
        if not misses:
            return
        size = max(1, int(getattr(plugin.op(b.op), "batch", 1) or 1))
        chunks = [misses[k:k + size] for k in range(0, len(misses), size)]
        self._set(job, i, stage="running")
        for n, chunk in enumerate(chunks):
            if job.stop.is_set():
                raise protocol.Cancelled("stopped")
            self._set(job, i, _base=(n, len(chunks)), completed_items=len(prepared) - len(misses) + n * size, frac=round(n / len(chunks), 4))
            try:
                r = self.pool.run(plugin, b.op, [p.item for p in chunk], job=job.id,
                                  should_stop=job.stop.is_set, run_id=job.id, options=options)
            except protocol.Cancelled:
                raise
            except (protocol.WorkerError, RuntimeError, OSError) as ex:
                self._suggest(job, i, step, b, plugin, project, ex)
                sentence = error_sentence(ex, plugin.name)
                for prep in chunk:
                    clips += b.fail(job.store, job.project, step, prep, sentence)
                failed += len(chunk)
                self._set(job, i, clips=list(dict.fromkeys(clips)), failed_items=failed)
                raise ops.StepError(sentence) from None
            self._set(job, i, completed_items=len(prepared) - len(misses) + n * size + len(chunk), stage="saving")
            results = r.get("items") or []
            secs = r.get("secs")
            per = round(float(secs) / max(len(chunk), 1), 3) if isinstance(secs, (int, float)) else None
            for k, prep in enumerate(chunk):
                res = results[k] if k < len(results) else {"ok": False, "error": {"code": "failed", "message": f"{plugin.name} gave no answer for this."}}
                if not res.get("ok"):
                    error = protocol.exception_for(res.get("error") or {})
                    self._suggest(job, i, step, b, plugin, project, error)
                    sentence = last = error_sentence(error, plugin.name)
                    clips += b.fail(job.store, job.project, step, prep, sentence)
                    failed += 1
                    continue
                problem = b.check(res, prep) if hasattr(b, "check") else None
                if problem:  # nothing of a result that is not what was asked for is kept or placed
                    sentence = last = problem
                    clips += b.fail(job.store, job.project, step, prep, sentence)
                    failed += 1
                    continue
                keys = {}
                files = b.collect(res, prep)
                if b.op == "convert_voice/1" and files.get("audio"):
                    warning = voice_reference.conversion_warning(
                        prep.item["audio"], files["audio"], prep.item.get("pitch_shift", 0))
                    if warning:
                        res["lowering"] = {**(res.get("lowering") or {}), "conversion_warning": warning}
                        self._set(job, i, conversion_warning=warning)
                if job.voice_preview and files.get("audio"):
                    self._check_audition(prep, files["audio"])
                for name, path in files.items():
                    if name not in prep.outputs or not path or not Path(path).is_file():
                        continue
                    keys[name] = self.artifacts.put(
                        path, ext=Path(path).suffix.lstrip(".") or "wav", name=f"{b.name} {name}.{Path(path).suffix.lstrip('.') or 'wav'}",
                        origin="made", op=b.op, plugin=f"{plugin.id}@{plugin.manifest.version}",
                        variant=plugin.variant.name if plugin.variant else None, weights=weights_identity(plugin.variant),
                        request_key=output_request_key(prep.target["_rk"], name, prep.outputs), args=prep.target["_keyed"],
                        inputs=list(dict.fromkeys(prep.inputs.values())), lowering=res.get("lowering"), licence=licence,
                        secs=per, move=True)
                if len(keys) < len(prep.outputs):
                    sentence = last = f"{plugin.name} did not write everything it was asked for."
                    clips += b.fail(job.store, job.project, step, prep, sentence)
                    failed += 1
                    continue
                clips += b.apply(job.store, job.project, step, prep, keys)
                made += list(keys.values())
                if hasattr(b, "observed"):
                    discovery.record_run(plugin, self.workspace, b.op, b.observed(res, prep))
            self._set(job, i, clips=list(dict.fromkeys(clips)), artifacts=list(dict.fromkeys(made)), failed_items=failed)
        if failed:
            self._set(job, i, error=last)
            if failed == len(prepared):
                raise ops.StepError(last or "Nothing in this step could be made.")

    @staticmethod
    def _check_audition(prep, path):
        try:
            voice_reference.check_preview(prep.item["audio"], path)
        except ValueError as exc:
            raise ops.StepError(str(exc)) from None
