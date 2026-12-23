"""Every approved action runs against evidence, inside a scope root Studio holds for its conversation.

One shared place for the integrity of commits, whatever the operation:

- **Scope root.** Each conversation has a root, a record path Studio holds (records.py). By default
  it is what the editor opened: the project, the whole book (the selection is context, not a limit)
  or, in the studio, everything. `Scopes.narrow` is the one way to narrow it, for instance to a
  chapter for a subagent; nothing widens it.
- **Claims.** What a card says it may change, computed by Studio: the subjects of a draft's diff,
  the chapters a card names, the new work an operation declares it creates (`creates`: a project,
  or a chapter of a book), the records an earlier receipt changed (for its Undo), or else the
  whole root, shown on the card as such. A claim outside the root is refused before any card;
  a declared creation is allowed beyond a default root, never beyond a narrowed one.
- **Receipt.** Before an approved action runs, Studio fingerprints the saved records and logs a
  receipt: the action, the root, the claims and a digest of every saved unit under the root.
- **Outcome from evidence.** After the action returns or raises, Studio compares what is saved.
  The exception type never decides whether anything changed:

      raised, nothing changed      refused (a host check) or failed (anything else): nothing changed
      raised, records changed      unknown: the changed records are public facts; read them first
      returned, within its claims  applied, with the records it changed
      returned, outside its claims rolled back with the action's own Undo, then refused;
                                   unknown with the records left changed if it cannot be undone

  Raising after a write is reported as unknown rather than applied: the action did not finish, so
  whether its effect is complete is exactly what Studio cannot know. The model reads the records.
- **Attribution.** A record changed only by another writer while the action ran (a background
  render, say) is concurrent work, not the action's: storage.on_publish tells them apart.
- **Restart.** A receipt with no outcome is reconciled from its unit digests: unchanged means the
  action had no effect (interrupted); changed means unknown, read first.

- **Effects outside records.** Exports, the voice library, settings and models are not records, but what
  an approved action does to them is observed through one interface, with explicit ownership:
  - An action owns what is published in its own context: a file `storage` publishes inside an observable
    area (effects.py), and anything it reports with `observe` (a removal, a model install). The same
    publication from another job is foreign, never this action's.
  - A proposal declares the kinds it may cause (`effects`), so the card lists them. Only declared kinds are
    scanned, before and after, to catch a writer that does not publish through `storage`; a change there
    that no other job published counts as the action's. Undeclared areas are not the action's business.
  - Every scan says whether it is complete. A kind whose scan was not (an unreadable folder, a very large
    area) is uncertain: it never shows that nothing changed, live or after a restart.
  - Effects count as changes: raising after one is unknown, never "nothing changed". After a rollback,
    effects that remain keep the outcome unknown, never "nothing was kept". Each effect is logged when it
    happens, so a restart sees it. Studio does not restore files by hand: Undo is the action's own.
"""
from __future__ import annotations

import contextvars
import os
import threading
from contextlib import contextmanager
from dataclasses import dataclass

from kakapo import storage

from . import effects as observable
from . import records, results

MAX_FACTS = 12
MAX_LOGGED_EFFECTS = 64
WITHIN = "*"


@dataclass(frozen=True)
class Root:
    """A conversation's scope root: () is the whole studio.

    `adds`: a card may also create new top-level work (a new project, a new chapter of a book) beyond
    the root, when it declares the creation. Creating changes nothing that exists. A narrowed root
    never adds beyond itself.
    """
    path: tuple = ()
    adds: bool = True

    def contains(self, path):
        path = tuple(path)
        if path[-1:] == (WITHIN,):
            path = path[:-1]
        return path[:len(self.path)] == self.path

    def narrow(self, path):
        path = tuple(str(x) for x in path)
        if len(path) % 2 or not self.contains(path):
            raise ValueError("A scope root can only be narrowed to a record inside it.")
        return Root(path, adds=False)

    def public(self, snap=None):
        if not self.path:
            return dict(kind="studio", id="studio", label="Studio")
        return records.subject(self.path, after=snap)


def default_root(context, snap):
    """What the editor opened: a book, a project (a chapter's project opens its book), or the studio."""
    if context.get("book"):
        return Root(("book", str(context["book"])))
    if context.get("project"):
        pid = str(context["project"])
        unit = snap.projects.get(pid) if snap else None
        return Root(tuple(unit[:2]) if unit else ("project", pid))
    return Root()


class Scopes:
    """The scope root of each conversation, held by Studio, keyed by the conversation's chain."""

    def __init__(self, limit=256):
        self._held = {}
        self._lock = threading.Lock()
        self._limit = limit

    def root(self, context, conversation=None, *, snap=None):
        with self._lock:
            held = self._held.get(conversation) if conversation else None
        return held or default_root(context, snap)

    def narrow(self, context, conversation, path, *, snap=None, parent=None):
        """Narrow a conversation's root, never widen it. Raises ValueError for a path outside it.

        `parent`: a new child conversation (a subagent) starts from its parent's root, not its own default.
        """
        if not conversation:
            raise ValueError("Only a conversation has a scope root to narrow.")
        narrowed = self.root(context, parent or conversation, snap=snap).narrow(path)
        with self._lock:
            self._held.pop(conversation, None)
            self._held[conversation] = narrowed
            while len(self._held) > self._limit:
                del self._held[next(iter(self._held))]
        return narrowed


# ---------------- claims


@dataclass(frozen=True)
class Claim:
    """A record a card may change.

    within: it and everything in it. A last id of * means any record of that kind there.
    new: only records of a unit (project or chapter) that did not exist before; a new chapter also
    updates its book's own record. beyond: Studio granted it outside the root, for a declared
    creation under a root that adds, or for the Undo of what an approved action already changed.
    """
    path: tuple
    within: bool = False
    new: bool = False
    beyond: bool = False

    def covers(self, path, before=None):
        path = tuple(path)
        if self.new:
            parent = self.path[:-1]  # ("project",) or ("book", bid, "chapter")
            unit = records.unit(path)
            fresh = before is not None and unit not in before.unit_set() and len(unit) == len(self.path)
            return (fresh and unit[:-1] == parent) or (len(parent) == 3 and path == parent[:2])
        if self.within:
            return path[:len(self.path)] == self.path
        if self.path[-1:] == (WITHIN,):
            return len(path) == len(self.path) and path[:-1] == self.path[:-1]
        return path == self.path

    def allowed(self, root):
        return self.beyond or root.contains(self.path)


def _unit_of(context, snap):
    if context.get("project"):
        unit = snap.projects.get(str(context["project"])) if snap else None
        return tuple(unit) if unit else ("project", str(context["project"]))
    if context.get("book"):
        base = ("book", str(context["book"]))
        return (*base, "chapter", str(context["chapter"])) if context.get("chapter") else base
    return ()


def _book_of(context, snap):
    unit = _unit_of(context, snap)
    return unit[1] if unit[:1] == ("book",) else (str(context["book"]) if context.get("book") else None)


def _from_subject(item, context, snap):
    kind, ident = item.get("kind"), str(item.get("id", ""))
    unit = _unit_of(context, snap)
    book = _book_of(context, snap)
    chapter = item.get("chapter")
    if kind == "project":
        found = snap.projects.get(ident) if snap else None
        return tuple(found) if found else ("project", ident)
    if kind == "book":
        return ("book", ident)
    if kind == "chapter" and book:
        return ("book", book, "chapter", ident)
    if kind in ("track", "clip"):
        if chapter is not None and book:
            return ("book", book, "chapter", str(chapter), kind, ident)
        return (*unit, kind, ident) if unit else None
    if kind == "line" and book:
        n = str(chapter) if chapter is not None else (unit[3] if len(unit) >= 4 else None)
        if n is None:
            return None
        return ("book", book, "chapter", n, "line", str(item.get("line_id") or WITHIN))
    return None


def _created(item, root, zh):
    """A declared creation: the claim and the subject its card shows."""
    kind = item.get("kind") if isinstance(item, dict) else None
    if kind == "project":
        path, label = ("project", WITHIN), "新项目" if zh else "New project"
    elif kind == "chapter" and item.get("book"):
        path, label = ("book", str(item["book"]), "chapter", WITHIN), "新章节" if zh else "New chapter"
    else:
        return None, None
    claim = Claim(path, new=True, beyond=root.adds)
    return claim, dict(kind=kind, id="new", label=label, change="added")


def claims(proposal, context, root, snap, *, earlier=None):
    """What an approval may change, computed by Studio, and the subjects its card shows.

    In order: the subjects of the change Studio computed (a draft's diff), the chapters the card
    names, the new work the operation declares it creates (`creates`), else the whole root, shown on
    the card as such. `earlier` are the exact records an applied action changed, for its Undo.
    """
    if earlier is not None:
        return [Claim(tuple(path), beyond=True) for path in earlier], None
    out, shown = [], []
    unmapped = False
    for item in proposal.get("subjects") or ():
        path = _from_subject(item, context, snap) if isinstance(item, dict) else None
        if path is None:
            unmapped = True
        else:
            out.append(Claim(path))
    book = _book_of(context, snap)
    for n in proposal.get("chapters") or ():
        if book:
            out.append(Claim(("book", book, "chapter", str(n)), within=True))
    for item in proposal.get("creates") or ():
        claim, subject = _created(item, root, context.get("lang") == "zh")
        if claim is None:
            unmapped = True
            continue
        out.append(claim)
        shown.append(subject)
    if unmapped or not out:
        # No exact list: the card claims the whole root, and says so.
        out.append(Claim(root.path, within=True))
        if root.path and not proposal.get("subjects"):
            shown.append(dict(root.public(snap), within=True))
    if proposal.get("subjects"):
        shown = [*proposal["subjects"], *shown] if shown else None
    return out, shown or None


def chapters_of(subjects):
    """The chapter numbers a card's subjects name, in order: a line, clip or track's chapter, or a chapter itself."""
    out = []
    for item in subjects or ():
        if not isinstance(item, dict):
            continue
        n = item.get("chapter")
        if n is None and item.get("kind") == "chapter" and str(item.get("id", "")).isdigit():
            n = int(item["id"])
        if isinstance(n, int) and n not in out:
            out.append(n)
    return sorted(out)


def where(subjects, zh=False):
    """A card's scope line, from the subjects Studio computed for it, never from who proposed it or their words:
    the chapters it changes, a whole book, a project or the new work it creates."""
    parts = []
    for item in subjects or ():
        if isinstance(item, dict) and item.get("kind") in ("book", "project") and item.get("id") != "new":
            label = str(item.get("label") or item.get("id"))
            text = (("整本书 · " if zh else "Whole book · ") + label) if item["kind"] == "book" else label
            if text not in parts:
                parts.append(text)
    if chapters := chapters_of(subjects):
        numbers = ("、" if zh else ", ").join(str(n) for n in chapters)
        parts.append(f"第 {numbers} 章" if zh else ("Chapter " if len(chapters) == 1 else "Chapters ") + numbers)
    for item in subjects or ():
        if isinstance(item, dict) and item.get("id") == "new" and item.get("label") not in parts:
            parts.append(str(item.get("label")))
    return " · ".join(parts)


def _named(claim, snap):
    """A claim as a public subject: new work by its kind, any record of a kind by the record it is in."""
    path = claim.path
    if path[-1:] == (WITHIN,):
        if claim.new or len(path) < 4:
            return dict(kind=path[-2], id="new", label="New " + path[-2], change="added")
        path = path[:-2]
    return records.subject(path, after=snap)


def offer_check(claimed, root, snap):
    """Refuse a proposal that claims a record outside the conversation's scope root. A result for the model."""
    outside = [claim for claim in claimed if not claim.allowed(root)]
    if not outside:
        return None
    named = [_named(c, snap) for c in outside]
    return results.ToolResult(
        results.REFUSED, "outside_scope",
        "This proposal would change records outside this conversation's scope. Nothing changed. "
        "Propose a change inside the scope, or ask the user to open the other record.",
        dict(scope=root.public(snap), outside=named[:MAX_FACTS]))


# ---------------- receipts


_CURRENT = contextvars.ContextVar("kakapo_commit_receipt", default=None)
_OPEN = set()
_OPEN_LOCK = threading.Lock()


@dataclass(frozen=True)
class Effect:
    """Something an approved action did outside project and book records: a file, a setting, a voice, a model.

    kind: the area (file, export, setting, voice, model, or what an operation reports). name: a public label,
    never an absolute path. change: added, updated, removed or written.
    """
    kind: str
    name: str
    change: str = "written"

    def public(self):
        return dict(kind=self.kind, id=self.name, label=self.name, change=self.change)


def declared(proposal):
    """The effect kinds a proposal says it may cause outside records, for its card and its receipt."""
    out = []
    for item in proposal.get("effects") or ():
        kind = item.get("kind") if isinstance(item, dict) else item
        if isinstance(kind, str) and kind and kind not in out:
            out.append(kind[:32])
    return tuple(out[:8])


def observe(kind, name, change="updated"):
    """Report an effect outside records on the approved action running in this thread. No-op outside one."""
    receipt = _CURRENT.get()
    if receipt is not None:
        receipt.effect(Effect(str(kind)[:32], str(name)[:160], change))


def _published(path):
    real = os.path.realpath(path)
    mine = _CURRENT.get()
    with _OPEN_LOCK:
        open_now = list(_OPEN)
    for receipt in open_now:
        (receipt.written if receipt is mine else receipt.foreign).add(real)
        where = observable.locate(receipt.workspace, real) if receipt.workspace else ()
        if receipt is mine:
            # Under the kinds it declared when the place serves several; under every kind it serves otherwise.
            for kind, name in [w for w in where if w[0] in receipt.declared] or where:
                receipt.effect(Effect(kind, name, "written"))
        else:
            receipt.foreign_effects.update(name for _, name in where)


storage.on_publish(_published)


@dataclass(frozen=True)
class Evidence:
    changes: tuple  # records.Change the action made, oldest snapshot first
    concurrent: tuple  # changed only by another writer while the action ran
    effects: tuple = ()  # Effect outside records the action owns, in the order they happened
    uncertain: tuple = ()  # declared kinds whose scan was incomplete: Studio cannot show they did not change

    @property
    def changed(self):
        """True unless the evidence shows that nothing changed."""
        return bool(self.changes or self.effects or self.uncertain)


class Receipt:
    """What Studio knew before an approved action ran, and what changed after."""

    def __init__(self, workspace, root, claimed, *, kind, ident, effects=(), log=None):
        self.workspace = workspace
        self.root, self.claimed, self.kind, self.ident = root, tuple(claimed), kind, ident
        self.declared = tuple(effects)
        self.written, self.foreign = set(), set()
        self.foreign_effects = set()  # names (workspace paths) another job published while this action ran
        self.effects = []
        self._log = log  # called with each Effect as it happens, so a restart can see it
        self._lock = threading.Lock()
        try:
            self.before = records.snapshot(workspace) if workspace else None
        except OSError:
            self.before = None
        self.after = None
        self.areas = self._scan()

    def _scan(self):
        return observable.fingerprint(self.workspace, self.declared) if self.workspace and self.declared else observable.EMPTY

    def scopes(self):
        """Every root path whose units the receipt fingerprints: the scope root and any claim granted beyond it,
        so a declared creation or an Undo outside the root is reconciled too."""
        out = [self.root.path]
        for claim in self.claimed:
            path = claim.path[:-1] if claim.path[-1:] == (WITHIN,) else claim.path
            path = records.unit(path) if len(path) > 2 and not claim.new else path
            if claim.beyond and not any(path[:len(s)] == s for s in out):
                out.append(tuple(path))
        return out

    def public(self):
        """The logged receipt: enough to reconcile after a restart. No paths, tokens or callbacks."""
        out = dict(receipt=self.ident, kind=self.kind, root=records.key(self.root.path),
                   claims=[dict(record=records.key(c.path), within=c.within) for c in self.claimed[:64]])
        if self.before is not None:
            scopes = self.scopes()
            out["units"] = {k: v for scope in scopes for k, v in self.before.units(scope).items()}
            if len(scopes) > 1:
                out["scopes"] = [list(scope) for scope in scopes]
        if self.declared:
            out["effects"] = list(self.declared)
        if self.workspace and self.declared:
            out["areas"] = observable.digests(self.areas)
        return out

    def effect(self, item):
        with self._lock:
            if any((e.kind, e.name) == (item.kind, item.name) for e in self.effects):
                return
            self.effects.append(item)
            count = len(self.effects)
        if self._log and count <= MAX_LOGGED_EFFECTS:
            try:
                self._log(item)
            except Exception:  # noqa: BLE001 - logging an effect never stops the action
                pass

    @contextmanager
    def watch(self):
        token = _CURRENT.set(self)
        with _OPEN_LOCK:
            _OPEN.add(self)
        try:
            yield self
        finally:
            with _OPEN_LOCK:
                _OPEN.discard(self)
            _CURRENT.reset(token)

    def evidence(self):
        """Compare what is saved now with the receipt. Changes only another writer made are concurrent."""
        if self.before is None:
            return None
        try:
            self.after = records.snapshot(self.workspace)
        except OSError:
            return None  # Studio cannot tell what changed: the outcome is unknown.
        mine, others = [], []
        for change in records.diff(self.before, self.after):
            sources = {os.path.realpath(f) for f in change.files}
            foreign = sources & self.foreign and not sources & self.written
            (others if foreign else mine).append(change)
        after = self._scan()
        for kind, name, change in observable.diff(self.areas, after):
            if name not in self.foreign_effects:
                self.effect(Effect(kind, name, change))  # a declared kind that no other job published
        uncertain = tuple(dict.fromkeys((*self.areas.incomplete(self.declared), *after.incomplete(self.declared))))
        with self._lock:
            seen = tuple(self.effects)
        return Evidence(tuple(mine), tuple(others), seen, uncertain)

    def outside(self, evidence):
        """Changed records no claim covers inside what the scope root allows."""
        return [c for c in evidence.changes
                if not any(claim.covers(c.path, self.before) and (claim.beyond or self.root.contains(c.path))
                           for claim in self.claimed)]

    def left_changed(self, changes):
        """Which of these records still differ from the receipt, after an Undo."""
        now = records.snapshot(self.workspace)
        return [c for c in changes if now.get(c.path) != self.before.get(c.path)]

    def effects_left(self, evidence):
        """The effects outside records still in place after an Undo. A kind counts as restored only when its whole
        declared area, scanned completely, is back as it was (another job's publications aside)."""
        kinds = tuple(dict.fromkeys((*(e.kind for e in evidence.effects), *evidence.uncertain)))
        if not kinds:
            return []
        now = observable.fingerprint(self.workspace, kinds) if self.workspace else observable.EMPTY
        moved = {kind for kind, name, _ in observable.diff(self.areas, now) if name not in self.foreign_effects}
        left = []
        for kind in kinds:
            restored = kind in self.declared and kind in self.areas.complete and kind in now.complete and kind not in moved
            if not restored:
                left += [e for e in evidence.effects if e.kind == kind] or [Effect(kind, kind, "unknown")]
        return left

    def subjects(self, changes):
        return [records.subject(c.path, c.change, before=self.before, after=self.after) for c in changes]


def facts(receipt, changes, outside=(), effects=(), uncertain=()):
    """The public facts of an outcome: the records changed, effects outside records (and declared kinds Studio
    could not check), and any record changed outside the approval."""
    out = {}
    effects = [*effects, *(Effect(kind, kind, "unknown") for kind in uncertain if not any(e.kind == kind for e in effects))]
    if effects:
        out["effects"] = [e.public() for e in effects[:MAX_FACTS]]
        if len(effects) > MAX_FACTS:
            out["omitted_effects"] = len(effects) - MAX_FACTS
    if changes:
        named = receipt.subjects(changes)
        out["changed"] = named[:MAX_FACTS]
        if len(named) > MAX_FACTS:
            out["omitted_changes"] = len(named) - MAX_FACTS
    if outside:
        out["outside_approval"] = receipt.subjects(outside)[:MAX_FACTS]
    return out


def describe(subjects, zh=False):
    """One short line per changed record for the user's card."""
    lines = []
    for item in subjects:
        where = f"ch. {item['chapter']} · " if item.get("chapter") is not None and item["kind"] != "chapter" else ""
        label = item.get("label") or item.get("id")
        if zh:
            lines.append(f"{where}{item['kind']} {item['id']}" + (f"（{label}）" if label != item["id"] else ""))
        else:
            lines.append(f"{where}{item['kind']} {item['id']}" + (f" ({label})" if label != item["id"] else ""))
    return lines


# ---------------- after a restart


def reconcile(workspace, logged, effects=()):
    """The outcome of a receipt that has none: ("interrupted", ()) when nothing it covered changed and it had
    no effect outside records, else ("unknown", what changed as public subjects).

    Covered: every scope the receipt fingerprinted (the root and any claim granted beyond it). effects: the
    effects logged for the action before it stopped. An action that declared effects Studio cannot check after
    a restart is unknown even when no record changed: its completion cannot be established.
    """
    logged = logged or {}
    units = logged.get("units")
    if not workspace or not isinstance(units, dict):
        return "unknown", ()
    snap = records.snapshot(workspace)
    scopes = [tuple(str(x) for x in k) for k in logged.get("scopes") or () if isinstance(k, list)] or [
        records.parse_key(logged.get("root", ""))]
    now = {k: v for scope in scopes for k, v in snap.units(scope).items()}
    changed = [k for k in dict.fromkeys((*units, *now)) if units.get(k) != now.get(k)]
    named = [records.subject(records.parse_key(k), "added" if k not in units else "removed" if k not in now else "updated",
                             after=snap) for k in changed]
    named += [dict(e) for e in effects if isinstance(e, dict)]
    # Declared kinds are compared by area digest. A digest missing on either side (an incomplete scan, or none
    # logged) cannot show the kind unchanged. Undeclared areas are other work's, never this action's.
    declared = tuple(k for k in logged.get("effects") or () if isinstance(k, str))
    areas = logged.get("areas") if isinstance(logged.get("areas"), dict) else {}
    now_areas = observable.digests(observable.fingerprint(workspace, declared)) if declared else {}
    seen = {e.get("kind") for e in named}
    for kind in declared:
        was, now_digest = areas.get(kind), now_areas.get(kind)
        if kind not in seen and (was is None or now_digest is None or was != now_digest):
            named.append(dict(kind=kind, id=kind, label=kind, change="updated" if was and now_digest else "unknown"))
    if not named:
        return "interrupted", ()
    return "unknown", named[:MAX_FACTS]
