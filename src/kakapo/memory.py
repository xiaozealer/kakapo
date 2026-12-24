"""Keeping the studio's models within the memory they can share.

The speech model and the editing model (dots.tts.edit) each run in their own process, the chat model in the studio's,
and each loads on first use. Before one of them loads, make_room() adds up the peak memory of what is already loaded (the Models
catalogue's memory_gb: Drama 3 27 GB, dots.tts.edit 10, VoxCPM2 8, the chat model by its size) and, when the new model
would not fit in the budget (models.llm_room(): on a Mac 70% of the memory, on an NVIDIA GPU its memory less 1 GB),
unloads the others that are idle until it fits: when one of them alone makes room, the smallest such one (a 3 GB judge
goes, not the 27 GB Drama 3 that would take seconds to load again for the next line), else the least recently used
first. Nothing is unloaded that is not needed: the studio's small chat model stays loaded next to the speech model,
while Drama 3 and a large chat model take turns.

A model being used (its lock held by another thread) is left alone, unless the caller says it may wait for it
(wait=True: the line being generated finishes first). A caller that already holds a model's lock names it in `held`,
so that model is stopped directly instead of waiting for a lock its own thread holds.
"""
import threading
import time

from kakapo import models

_LOCK = threading.Lock()  # one make_room at a time
_RESIDENTS = {}


class Resident:
    """One model the studio can load: loaded() -> bool; need_gb() -> its peak memory; stop() frees it (the caller holds
    `lock`, or there is none); last_used() -> a time.time() stamp."""

    def __init__(self, name, loaded, need_gb, stop, lock=None, last_used=None):
        self.name, self.loaded, self.need_gb, self.stop, self.lock = name, loaded, need_gb, stop, lock
        self.last_used = last_used or (lambda: 0.0)


def register(name, loaded, need_gb, stop, lock=None, last_used=None):
    _RESIDENTS[name] = Resident(name, loaded, need_gb, stop, lock, last_used)


def unregister(name):
    _RESIDENTS.pop(name, None)


def budget_gb() -> float:
    return float(models.llm_room()["room_gb"])


FIT_LABELS = {"fits": {"en": "Should fit", "zh": "应该放得下"}, "tight": {"en": "Tight on memory", "zh": "内存紧张"},
              "too_large": {"en": "Exceeds memory budget", "zh": "超出内存预算"}, None: {"en": "Memory unknown", "zh": "内存需求未知"},
              "server": {"en": "Depends on server", "zh": "取决于服务"}}


def hardware(need, room, *, measured=False, server=False) -> dict:
    """Use the same model budget and labels in setup and Hub search. A server's client footprint is misleading."""
    need = need if not server and need and need > 0 else None
    room = room if room and room > 0 else None
    fit = models.fit(need, room) if need and room else None
    return {"memory_gb": need, "room_gb": room, "fit": fit, "fit_label": FIT_LABELS["server" if server else fit],
            "measured": bool(measured and need)}


def need_of(model_id, default=8.0) -> float:
    """A catalogue model's peak memory in GB (the default when the catalogue does not have it)."""
    m = models.BY_ID.get(model_id)
    return float(m["memory_gb"]) if m and m.get("memory_gb") else default


def loaded() -> dict:
    """{name: GB} of the models loaded now."""
    out = {}
    for r in list(_RESIDENTS.values()):
        try:
            if r.loaded():
                out[r.name] = r.need_gb()
        except Exception:
            pass
    return out


def make_room(name, need_gb, held=(), wait=False, budget=None, log=print) -> list:
    """Unload what must go for `name` (needing need_gb) to fit; returns the names unloaded."""
    budget = budget_gb() if budget is None else budget
    with _LOCK:
        others = []
        for r in list(_RESIDENTS.values()):
            try:
                if r.name != name and r.loaded():
                    others.append(r)
            except Exception:
                pass
        total = need_gb + sum(r.need_gb() for r in others)
        freed = []
        pending = sorted(others, key=lambda r: r.last_used())
        while total > budget and pending:
            enough = [r for r in pending if r.need_gb() >= total - budget]
            r = min(enough, key=lambda r: (r.need_gb(), r.last_used())) if enough else pending[0]
            pending.remove(r)
            got = r.name in held or r.lock is None or r.lock.acquire(blocking=wait)
            if not got:
                log(f"memory: {r.name} is in use; {name} loads next to it")
                continue
            try:
                if r.loaded():
                    gb = r.need_gb()
                    r.stop()
                    total -= gb
                    freed.append(r.name)
            finally:
                if r.name not in held and r.lock is not None:
                    r.lock.release()
        if freed:
            log(f"memory: unloaded {', '.join(freed)} to make room for {name} ({need_gb:.0f} GB; budget {budget:.0f} GB)")
        return freed


def touch():
    """A time stamp for last_used (kept here so tests can control the clock)."""
    return time.time()
