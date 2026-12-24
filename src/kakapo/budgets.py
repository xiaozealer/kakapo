"""Resource budgets for the assistant's own work (docs/ASSISTANT_MODELS.md, Resource budgets).

A ledger belongs to one conversation. Work the assistant starts runs inside a scope that names the ledger; the places
where the work really happens charge it: a plugin worker's run (render time), a stored generated file (audio seconds
and storage), a model decision, a run_code program (seconds). Nothing is charged outside a scope, so the editor, the
Actions forms and the command line are unaffected.

Soft budgets are per conversation and refuse work the model asks for before it starts, with public facts the model can
act on; a render the model started without approval also stops when its render time runs out. Work the user approved
is charged and reported but never refused by a soft budget. Hard limits protect the machine and refuse whoever asks:
a model that needs more memory than the studio may use, or a write that would leave too little free disk.
"""
from __future__ import annotations

import json
import shutil
import threading
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path

from kakapo import portable

GiB = 1024 ** 3
SOFT = ("render_s", "audio_s", "decisions", "code_s", "storage_bytes")
HARD = ("memory_gb", "min_free_bytes")
# Users may change these in Settings › AI. The free-disk floor protects the machine and stays derived.
EDITABLE = (*SOFT, "memory_gb")
LABELS = {"render_s": "render time", "audio_s": "generated audio", "decisions": "model decisions",
          "code_s": "program time", "storage_bytes": "draft storage", "memory_gb": "model memory",
          "min_free_bytes": "free disk"}


@dataclass(frozen=True)
class Limits:
    render_s: float = 3600.0
    audio_s: float = 3600.0
    decisions: float = 480.0
    code_s: float = 600.0
    storage_bytes: float = 10 * GiB
    memory_gb: float = 0.0  # 0: no ceiling known
    min_free_bytes: float = 2 * GiB


class BudgetExceeded(ValueError):
    """A budget refused work before it started, or stopped it. Its sentence and facts are public."""

    def __init__(self, budget, used, limit, *, hard=False, need=0.0):
        self.budget, self.used, self.limit, self.hard, self.need = budget, float(used), float(limit), hard, float(need)
        label = LABELS.get(budget, budget)
        if hard:
            sentence = f"This needs more {label} than this computer allows for the assistant."
        else:
            sentence = (f"This conversation has used its {label} budget ({_show(budget, used)} of "
                        f"{_show(budget, limit)}). Choose cheaper work or ask the user to raise the limit in Settings.")
        super().__init__(sentence)

    @classmethod
    def of(cls, facts):
        """The refusal again from its public facts (a step of a job run in another thread keeps only those)."""
        return cls(facts["budget"], facts.get("used", 0), facts.get("limit", 0), hard=bool(facts.get("hard")),
                   need=facts.get("need", 0))

    def facts(self):
        out = dict(budget=self.budget, used=_round(self.used), limit=_round(self.limit), hard=self.hard)
        if self.need:
            out["need"] = _round(self.need)
        return out


def _round(value):
    return round(float(value), 2)


def _show(budget, value):
    value = float(value)
    if budget.endswith("_bytes"):
        return f"{value / GiB:.2f} GB" if value >= GiB else f"{value / 1024 ** 2:.0f} MB"
    if budget.endswith("_s"):
        return f"{value / 60:.1f} min" if value >= 120 else f"{value:.0f} s"
    if budget == "memory_gb":
        return f"{value:.0f} GB"
    return f"{value:.0f}"


# ---------------- limits: derived from the machine, overridden in Settings


def settings_file(workspace) -> Path:
    return Path(workspace) / "studio" / "assistant_limits.json"


def overrides(workspace) -> dict:
    try:
        with open(settings_file(workspace), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: float(v) for k, v in data.items()
            if k in EDITABLE and isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0}


def machine_memory_gb() -> float:
    """What the studio lets its models use together (kakapo.memory's budget), or 0 when unknown."""
    try:
        from kakapo import memory

        return max(0.0, float(memory.budget_gb()))
    except Exception:  # noqa: BLE001 - a machine we cannot read has no ceiling here
        return 0.0


def defaults(workspace) -> Limits:
    """Soft budgets with fixed starting values, storage and the hard limits from this machine."""
    try:
        disk = shutil.disk_usage(Path(workspace) if Path(workspace).exists() else Path.home())
        floor = max(1 * GiB, min(5 * GiB, disk.total * 0.05))
        storage = max(1 * GiB, min(20 * GiB, disk.free * 0.25))
    except OSError:
        floor, storage = 2 * GiB, 10 * GiB
    return Limits(storage_bytes=storage, memory_gb=machine_memory_gb(), min_free_bytes=floor)


def effective(workspace) -> Limits:
    base = defaults(workspace)
    changed = overrides(workspace)
    if "memory_gb" in changed and base.memory_gb:
        # The user may lower the ceiling, never raise it past what the machine has.
        changed["memory_gb"] = min(changed["memory_gb"], base.memory_gb)
    return replace(base, **changed)


def save(workspace, values: dict) -> dict:
    """Store overrides for the editable limits; None or a missing key returns that limit to its default."""
    clean = {}
    for key, value in values.items():
        if key not in EDITABLE:
            raise ValueError(f"Unknown limit {key}.")
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0 or value != value:
            raise ValueError(f"Enter a positive number for {LABELS[key]}.")
        clean[key] = float(value)
    path = settings_file(workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(clean, indent=2), encoding="utf-8")
    portable.replace(tmp, path)
    return describe(workspace)


def describe(workspace) -> dict:
    """For Settings: the limits in force, the defaults, and which ones the user changed."""
    return dict(limits=asdict(effective(workspace)), defaults=asdict(defaults(workspace)),
                overrides=overrides(workspace), editable=list(EDITABLE))


# ---------------- ledgers


@dataclass
class Ledger:
    """What one conversation has used. Limits are read from the workspace each time, so Settings apply at once."""

    key: str
    workspace: str
    used: dict = field(default_factory=lambda: dict.fromkeys(SOFT, 0.0))
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def limits(self) -> Limits:
        return effective(self.workspace)

    def add(self, kind, amount):
        with self.lock:
            self.used[kind] = self.used.get(kind, 0.0) + float(amount)
            return self.used[kind]

    def left(self, kind):
        return getattr(self.limits(), kind) - self.used.get(kind, 0.0)

    def public(self):
        """Compact, numbers only: {budget: [used, limit]} for the soft budgets."""
        limits = self.limits()
        return {kind: [_round(self.used.get(kind, 0.0)), _round(getattr(limits, kind))] for kind in SOFT}

    def usage(self):
        """The panel's line: only what this conversation has used."""
        limits = self.limits()
        return [dict(budget=kind, used=_round(self.used[kind]), limit=_round(getattr(limits, kind)))
                for kind in SOFT if self.used.get(kind)]


@dataclass
class Carved(Ledger):
    """A subagent's ledger: a share of what its parent conversation has left, charged to both.

    Its limits are the allowance it was given; work it does also counts against the parent, so the
    parent's budgets bound every subagent together and the panel's usage line includes their work.
    """

    parent: Ledger | None = None
    allowance: dict = field(default_factory=dict)

    def limits(self) -> Limits:
        return replace(self.parent.limits(), **self.allowance)

    def add(self, kind, amount):
        self.parent.add(kind, amount)
        return super().add(kind, amount)

    def left(self, kind):
        return min(super().left(kind), self.parent.left(kind))


def carve(parent: Ledger, key, share) -> Carved:
    """A ledger for a subagent: `share` (0–1] of each soft budget the parent has left."""
    share = min(1.0, max(0.0, float(share)))
    allowance = {kind: max(0.0, parent.left(kind)) * share for kind in SOFT}
    return Carved(str(key), parent.workspace, parent=parent, allowance=allowance)


_LEDGERS: OrderedDict[str, Ledger] = OrderedDict()
_LEDGERS_LOCK = threading.Lock()
MAX_LEDGERS = 128


def ledger(key, workspace) -> Ledger:
    """The ledger of one conversation, made on first use. The most recent conversations are kept."""
    key = str(key or "")
    with _LEDGERS_LOCK:
        found = _LEDGERS.get(key)
        if found is None or found.workspace != str(workspace):
            found = _LEDGERS[key] = Ledger(key, str(workspace))
        _LEDGERS.move_to_end(key)
        while len(_LEDGERS) > MAX_LEDGERS:
            _LEDGERS.popitem(last=False)
        return found


# ---------------- scopes


@dataclass(frozen=True)
class Scope:
    ledger: Ledger
    approved: bool = False
    recording: object = None  # anything with .event(kind, **body)

    def event(self, kind, **body):
        if self.recording is None:
            return
        try:
            self.recording.event(kind, **body)
        except Exception:  # noqa: BLE001 - logging never stops the work
            pass


_current: ContextVar[Scope | None] = ContextVar("kakapo_budget", default=None)


def current() -> Scope | None:
    """The scope of the work running here, to hand to another thread (resume())."""
    return _current.get()


@contextmanager
def using(ledger_, *, approved=False, recording=None):
    token = _current.set(Scope(ledger_, approved, recording))
    try:
        yield
    finally:
        _current.reset(token)


@contextmanager
def resume(scope):
    """Continue a scope captured in another thread (a queued job runs in the executor's thread)."""
    if scope is None:
        yield
        return
    token = _current.set(scope)
    try:
        yield
    finally:
        _current.reset(token)


def charge(kind, amount):
    """Add work that happened to the scope's ledger. Numbers only reach the log."""
    scope = _current.get()
    if scope is None or not amount or amount < 0:
        return
    used = scope.ledger.add(kind, amount)
    scope.event("budget/charge", budget=kind, amount=_round(amount), used=_round(used),
                limit=_round(getattr(scope.ledger.limits(), kind)), approved=scope.approved)


def allow(kind, estimate=0.0, *, ledger_=None) -> bool:
    """May more work of this kind start now? For callers that decide on their own, such as autonomous draft renders:
    budgets.allow("render_s", expected_seconds). Approved work is always allowed by the soft budgets."""
    scope = _current.get()
    target = ledger_ or (scope.ledger if scope else None)
    if target is None:
        return True
    if ledger_ is None and scope.approved:
        return True
    left = target.left(kind)
    return left > 0 and float(estimate or 0) <= left


def require(kind, estimate=0.0):
    """Refuse before work starts when the conversation's soft budget is used up. Approved work is not refused."""
    scope = _current.get()
    if scope is None or scope.approved or allow(kind, estimate):
        return
    limits = scope.ledger.limits()
    refused = BudgetExceeded(kind, scope.ledger.used.get(kind, 0.0), getattr(limits, kind), need=estimate)
    scope.event("budget/refused", **refused.facts())
    raise refused


def out_of(kind, running=0.0):
    """The refusal for work stopped mid-way because the scope's budget ran out (charge() follows separately)."""
    scope = _current.get()
    limit = getattr(scope.ledger.limits(), kind)
    refused = BudgetExceeded(kind, scope.ledger.used.get(kind, 0.0) + running, limit)
    scope.event("budget/refused", **refused.facts(), stopped=True)
    return refused


def remaining(kind):
    """Seconds (or units) left for unapproved work in this scope; None when nothing limits it here."""
    scope = _current.get()
    if scope is None or scope.approved:
        return None
    return max(0.0, scope.ledger.left(kind))


def require_memory(need_gb):
    """Hard: a model that needs more memory than the studio may use is refused, approved or not."""
    scope = _current.get()
    if scope is None or not need_gb:
        return
    ceiling = scope.ledger.limits().memory_gb
    if ceiling and float(need_gb) > ceiling:
        refused = BudgetExceeded("memory_gb", 0.0, ceiling, hard=True, need=need_gb)
        scope.event("budget/refused", **refused.facts())
        raise refused


def require_disk(need_bytes, where):
    """Hard: a write that would leave less free disk than the floor is refused, approved or not.
    Soft: unapproved draft storage beyond the conversation's budget is refused too."""
    scope = _current.get()
    if scope is None:
        return
    limits = scope.ledger.limits()
    try:
        free = shutil.disk_usage(_existing(where)).free
    except OSError:
        free = None
    if free is not None and free - float(need_bytes) < limits.min_free_bytes:
        refused = BudgetExceeded("min_free_bytes", free, limits.min_free_bytes, hard=True, need=need_bytes)
        scope.event("budget/refused", **refused.facts())
        raise refused
    require("storage_bytes", need_bytes)


def _existing(path):
    path = Path(path)
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def field_names():
    return [f.name for f in fields(Limits)]
