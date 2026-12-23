"""Local text transcripts. A saved chat can supply context, never an editor operation."""
from __future__ import annotations

import json
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from kakapo import activity

from . import commits, memory
from .memory import DEFAULT_TURNS
from .reference import evidence_text
from .results import _GENERIC as _RESULT_REASONS

UNKNOWN = _RESULT_REASONS["unknown"]
NO_EFFECT = ("Studio stopped before this approved action changed anything: every record it covered is as it was. "
             "Nothing was applied. Propose it again if it is still wanted.")
RECONCILED = {"unknown": "approved action, outcome unknown; read the saved state before repeating it",
              "interrupted": "approved action interrupted by a restart, nothing changed"}

SessionId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
SessionChoice = SessionId | Literal["new"]
Retention = Literal["off", "7", "30", "90", "forever"]


class Search(BaseModel):
    query: str = Field(default="", max_length=160)
    offset: int = Field(default=0, ge=0)


class Manage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: SessionId
    title: str | None = Field(default=None, min_length=1, max_length=120)


class Flag(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: SessionId
    flag: Literal["pinned", "archived"]
    value: bool


class Preference(BaseModel):
    days: Retention


DOCUMENT_KEYS = ("workspace", "project", "book", "chapter", "voice")


def document(ctx):
    # Never use a clip, playback position, revision, language or model as chat identity.
    return json.dumps([ctx.get(k) for k in DOCUMENT_KEYS])


def transcript(prompt, reply):
    """Explicit text allowlist. In particular, no reply objects, deep links or submitted attachments."""
    row = dict(user=prompt)
    for key in ("title", "intro", "detail", "warning", "model", "scope"):
        if value := evidence_text(reply.get(key), None):
            row[key] = value
    if reply.get("details"):
        row["details"] = [s for line in reply["details"] if (s := evidence_text(line, None))]
    if reply.get("confirm") or reply.get("command"):
        row["preview"] = True
    if worked := activity_summary(reply.get("activity")):
        row["activity"] = worked
    return row


_SUMMARY_STEP = ("id", "kind", "name", "label", "label_zh", "status", "elapsed", "detail", "code", "done", "total",
                 "failed", "parent", "attempt")


def activity_summary(summary):
    """What a turn did, as saved with its exchange: the bounded live activity summary (activity.Run.summary).

    Labels, outcomes, error codes, counts and durations only. Never text the model streamed, arguments or paths.
    Old exchanges have none.
    """
    if not isinstance(summary, dict) or not isinstance(summary.get("steps"), list):
        return None
    steps = [{k: step[k] for k in _SUMMARY_STEP if isinstance(step.get(k), (str, int, float)) and not isinstance(step[k], bool)}
             for step in summary["steps"][:activity.MAX_STEPS] if isinstance(step, dict)]
    out = dict(elapsed=summary.get("elapsed"), actions=summary.get("actions"), steps=steps)
    if summary.get("truncated"):
        out["truncated"] = True
    return {k: v for k, v in out.items() if v is not None}


class Sessions:
    def __init__(self, root):
        self.root = root  # The workspace: a restart reconciles receipts against its saved records.
        self.path = root / "studio" / "assistant" / "history.sqlite3"

    @contextmanager
    def _db(self, days=None):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if self.path.parent.is_symlink() or self.path.is_symlink():
                raise OSError
            with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
                db.row_factory = sqlite3.Row
                db.executescript("""
                    PRAGMA foreign_keys=ON;
                    PRAGMA secure_delete=ON;
                    CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, days TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS sessions (
                        id TEXT PRIMARY KEY, document TEXT NOT NULL, title TEXT NOT NULL,
                        scope TEXT NOT NULL, updated REAL NOT NULL);
                    CREATE TABLE IF NOT EXISTS exchanges (
                        seq INTEGER PRIMARY KEY, session TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                        body TEXT NOT NULL, searchable TEXT NOT NULL, private INTEGER NOT NULL);
                    CREATE INDEX IF NOT EXISTS by_session ON exchanges(session,seq);
                    CREATE INDEX IF NOT EXISTS by_document ON sessions(document, updated);
                    CREATE TABLE IF NOT EXISTS flags (
                        session TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                        flag TEXT NOT NULL, PRIMARY KEY(session, flag));
                    CREATE TABLE IF NOT EXISTS active_chat (
                        document TEXT PRIMARY KEY,
                        session TEXT REFERENCES sessions(id) ON DELETE CASCADE);
                    CREATE TABLE IF NOT EXISTS events (
                        seq INTEGER PRIMARY KEY, session TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                        kind TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL);
                    CREATE INDEX IF NOT EXISTS events_by_session ON events(session, seq);
                    CREATE TABLE IF NOT EXISTS drafts (
                        session TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
                        address TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL);
                """)
                if days is not None:
                    db.execute("INSERT OR REPLACE INTO settings VALUES(1,?)", (days,))
                setting = db.execute("SELECT days FROM settings WHERE id=1").fetchone()
                days = setting[0] if setting else "forever"
                if days not in ("off", "forever"):
                    db.execute("DELETE FROM sessions WHERE updated < ?", (time.time() - int(days) * 86400,))
                yield db, days
        except (sqlite3.Error, OSError, ValueError) as exc:
            raise HTTPException(503, "Chat history is unavailable on this device.") from exc

    def search(self, body, ctx=None, *, archived=False):
        scope = document(ctx) if ctx else None
        with self._db() as (db, days):
            rows = db.execute("""
                SELECT id, title, scope, document, updated, p.session IS NOT NULL AS pinned FROM sessions s
                LEFT JOIN flags p ON p.session=s.id AND p.flag='pinned'
                LEFT JOIN flags a ON a.session=s.id AND a.flag='archived'
                WHERE (a.session IS NOT NULL)=? AND (? IS NULL OR s.document=?)
                AND (?='' OR instr(lower(title),?) OR instr(lower(scope),?) OR EXISTS (
                    SELECT 1 FROM exchanges WHERE session=s.id AND instr(searchable,?)))
                ORDER BY pinned DESC, updated DESC, id LIMIT 41 OFFSET ?
                """, (archived, scope, scope, body.query, body.query.lower(), body.query.lower(), body.query.casefold(),
                      body.offset)).fetchall()
            return dict(items=[self._item(row) for row in rows[:40]], more=len(rows) > 40, days=days)

    @staticmethod
    def _item(row):
        item = dict(row, pinned=bool(row["pinned"]))
        values = json.loads(item.pop("document"))
        # Return the same stable address used by bind(). No selection, action,
        # language or preview state is restored from a saved conversation.
        item["destination"] = {k: v for k, v in zip(DOCUMENT_KEYS, values, strict=True) if v is not None}
        workspace, project, book, _, voice = values
        # Chapters and editor tabs can be grouped for display only. Continuation
        # still requires the full document identity.
        item["group"] = json.dumps([project, book, voice, None if project or book else workspace])
        return item

    def flag(self, body):
        with self._db() as (db, _):
            self._find(db, body.id)
            if body.value:
                db.execute("INSERT OR IGNORE INTO flags VALUES(?,?)", (body.id, body.flag))
                if body.flag == "archived":
                    db.execute("UPDATE active_chat SET session=NULL WHERE session=?", (body.id,))
            else:
                db.execute("DELETE FROM flags WHERE session=? AND flag=?", (body.id, body.flag))
            return {"ok": True}

    def read(self, ctx, key=None, *, activate=False):
        with self._db() as (db, days):
            scope = document(ctx)
            archived = False
            if key:
                row = self._find(db, key)
                archived = db.execute("SELECT 1 FROM flags WHERE session=? AND flag='archived'", (key,)).fetchone() is not None
                if activate and not archived and row["document"] == scope and days != "off":
                    db.execute("INSERT OR REPLACE INTO active_chat VALUES(?,?)", (scope, key))
            elif activate:
                if days != "off":
                    db.execute("INSERT OR REPLACE INTO active_chat VALUES(?,NULL)", (scope,))
                row = None
            elif days != "off":
                # Older installations have no explicit selection. Pinning changes order only.
                row = db.execute("""
                    SELECT s.* FROM sessions s
                    LEFT JOIN active_chat c ON c.document=s.document
                    WHERE s.document=? AND (c.document IS NULL OR c.session=s.id)
                    AND NOT EXISTS (SELECT 1 FROM flags WHERE session=s.id AND flag='archived')
                    ORDER BY s.updated DESC LIMIT 1
                    """, (scope,)).fetchone()
            else:
                row = None
            if row is None:
                return dict(days=days)
            entries = [json.loads(r[0]) for r in db.execute(
                "SELECT body FROM exchanges WHERE session=? ORDER BY seq", (row["id"],))]
            return dict(days=days, id=row["id"], title=row["title"], scope=row["scope"],
                        current=row["document"] == scope and not archived, entries=entries)

    @staticmethod
    def _find(db, key):
        row = db.execute("SELECT * FROM sessions WHERE id=?", (key,)).fetchone()
        if not row:
            raise HTTPException(404, "This saved chat no longer exists.")
        return row

    def manage(self, body, *, delete=False):
        with self._db() as (db, _):
            self._find(db, body.id)
            if delete:
                db.execute("DELETE FROM sessions WHERE id=?", (body.id,))
            elif body.title and body.title.strip():
                db.execute("UPDATE sessions SET title=? WHERE id=?", (body.title.strip(), body.id))
            else:
                raise HTTPException(422, "Enter a chat title.")
            return {"ok": True}

    def preference(self, body):
        with self._db(body.days):
            return dict(days=body.days)

    def bind(self, key, ctx, *, attachments=False, restore=False, limit=DEFAULT_TURNS, running=()):
        if not key:
            return None, None
        scope = document(ctx)
        private = bool(ctx.get("direct") or ctx.get("dirty") or attachments or ctx.get("enhance") == "book")
        history = []
        restored = None
        kept = None
        goal = None
        if key != "new":
            with self._db() as (db, days):
                if self._find(db, key)["document"] != scope:
                    raise HTTPException(409, "Open this chat in its original workspace.")
                if db.execute("SELECT 1 FROM flags WHERE session=? AND flag='archived'", (key,)).fetchone():
                    raise HTTPException(409, "Unarchive this chat before continuing.")
                if restore and not private and days != "off":
                    restored = self._snapshot(db, key)
                    row = db.execute("SELECT address, body FROM drafts WHERE session=?", (key,)).fetchone()
                    kept = dict(address=row["address"], body=row["body"]) if row else None
                    goal = self._goal(db, key)
                if restore and not private and days != "off" and restored is None:
                    # A chat from before the event log: text only.
                    rows = db.execute("SELECT body,private FROM exchanges WHERE session=? ORDER BY seq DESC LIMIT ?",
                                      (key, -1 if limit == "full" else limit))
                    for row in rows:
                        if row["private"]:
                            break
                        item = json.loads(row["body"])
                        if not item["user"]:
                            continue
                        entry = dict(user=item["user"], assistant=item.get("detail") or item.get("title", ""),
                                     previous_selection=True, stage="archived text only")
                        if item.get("details"):
                            entry["evidence"] = item["details"]
                        if item.get("preview"):
                            entry["stage"] = "expired preview only"
                        history.append(entry)
                if restore and not private and days != "off":
                    # An approved action that started but never finished, because the app stopped.
                    # Its receipt decides, once: nothing it covered changed means it had no effect;
                    # anything changed means unknown, read first. One still running here is followed by job_status.
                    for action in self._unfinished(db, key):
                        if action["action"] in running:
                            continue
                        outcome, changed = commits.reconcile(self.root, action.get("receipt"), action.get("effects_seen", ()))
                        facts = dict(changed=list(changed)) if changed else {}
                        db.execute("INSERT INTO events(session,kind,body,at) VALUES(?,?,?,?)",
                                   (key, "action/finished", json.dumps(dict(action=action["action"], outcome=outcome,
                                                                            reconciled=True, **facts), ensure_ascii=False),
                                    time.time()))
                        history.insert(0, dict(user=action.get("prompt", ""), assistant=action.get("title", ""),
                                               outcome=outcome, stage=RECONCILED[outcome],
                                               result=dict(detail=UNKNOWN if outcome == "unknown" else NO_EFFECT, **facts),
                                               previous_selection=True))
        # history is newest first here; a log snapshot is oldest first.
        dialogue = [*(restored or []), *history[::-1]] if restored is not None else history[::-1]
        previous = dict(dialogue=dialogue, editor_changed=True, selection_changed=True) if dialogue else None
        if goal:
            # An unfinished goal comes back paused, with its stage list; the user resumes it.
            previous = previous or dict(dialogue=[], editor_changed=True, selection_changed=True)
            previous.update(goal)
        if kept:
            # The pending draft's change log. Replayed by the conversation; never an approval.
            previous = previous or dict(dialogue=[], editor_changed=True, selection_changed=True)
            previous["_kept_draft"] = kept
        return Recording(self, scope, private, None if key == "new" else key), previous

    @staticmethod
    def _snapshot(db, key):
        """The last history the model saw in this chat, from the log. None for chats older than the log.

        A private turn leaves a boundary with no content; nothing before it is restored.
        """
        latest = None
        logged = False
        for row in db.execute("SELECT kind, body FROM events WHERE session=? AND kind IN ('turn/history','turn/boundary') "
                              "ORDER BY seq", (key,)):
            logged = True
            latest = json.loads(row["body"]).get("dialogue", []) if row["kind"] == "turn/history" else []
        return memory.restored(latest) if logged else None

    @staticmethod
    def _goal(db, key):
        """The chat's unfinished goal and its stage list from the log, paused. Subagents' events are not the chat's."""
        from . import goals

        latest, stages, stopped = None, None, False
        for row in db.execute("SELECT kind, body FROM events WHERE session=? AND (kind LIKE 'goal/%' OR kind='todo/write') "
                              "ORDER BY seq", (key,)):
            body = json.loads(row["body"])
            if body.get("subagent"):
                continue
            if row["kind"] == "todo/write":
                stages = body.get("stages")
            else:
                latest = body.get("goal")
                # The user's stop holds until the user starts a goal again (the first resume after it is theirs).
                if row["kind"] == "goal/stopped" and (latest or {}).get("reason") == goals.STOPPED_BY_USER:
                    stopped = True
                elif row["kind"] == "goal/resumed":
                    stopped = False
        goal = goals.restored(latest)
        if goal is None:
            return {goals.USER_STOPPED: True} if stopped else None
        out = dict(goal=goal)
        if stopped:
            out[goals.USER_STOPPED] = True
        if isinstance(stages, list):
            out["stages"] = [dict(item) for item in stages if isinstance(item, dict)][:12]
            goal["done_stages"] = sum(1 for item in out["stages"] if item.get("status") == "done")
        return out

    @staticmethod
    def _unfinished(db, key):
        started, finished, effects = {}, set(), {}
        for row in db.execute("SELECT kind, body FROM events WHERE session=? AND kind IN "
                              "('action/started','action/finished','action/effect') ORDER BY seq", (key,)):
            body = json.loads(row["body"])
            if row["kind"] == "action/started":
                started[body["action"]] = body
            elif row["kind"] == "action/effect":
                effects.setdefault(body.pop("action", None), []).append(body)
            else:
                finished.add(body["action"])
        return [dict(body, effects_seen=effects.get(action, [])) for action, body in started.items() if action not in finished]

    def events(self, key):
        """The logged events of one saved chat, oldest first."""
        with self._db() as (db, _):
            return [dict(json.loads(row["body"]), event=row["kind"])
                    for row in db.execute("SELECT kind, body FROM events WHERE session=? ORDER BY seq", (key,))]


@dataclass
class Recording:
    store: Sessions
    document: str
    private: bool
    id: str | None

    def append(self, prompt, reply):
        """Record a completed response. A disk error must never turn a successful edit into a retry."""
        try:
            row = transcript(prompt, reply)
            with self.store._db() as (db, days):
                if days == "off":
                    return
                now = time.time()
                if self.id is None:
                    self.id = secrets.token_hex(16)
                    title = " ".join(prompt.split())[:80] or row.get("title", "Chat")[:80]
                    db.execute("INSERT INTO sessions VALUES(?,?,?,?,?)",
                               (self.id, self.document, title, row.get("scope", ""), now))
                    db.execute("INSERT OR REPLACE INTO active_chat VALUES(?,?)", (self.document, self.id))
                elif not db.execute("UPDATE sessions SET updated=? WHERE id=?", (now, self.id)).rowcount:
                    # Never resurrect a deleted session when an old render finishes.
                    reply["historyError"] = True
                    return
                text = " ".join([prompt, row.get("title", ""), row.get("detail", ""), *row.get("details", [])])
                db.execute("INSERT INTO exchanges(session,body,searchable,private) VALUES(?,?,?,?)",
                           (self.id, json.dumps(row, ensure_ascii=False), text.casefold(), self.private))
            reply["session"] = self.id
        except HTTPException:
            reply["historyError"] = True

    def boundary(self):
        """Mark a private turn in the log, without its content, so a restore never crosses it."""
        if self.id is None:
            return
        try:
            with self.store._db() as (db, days):
                if days != "off" and db.execute("SELECT 1 FROM sessions WHERE id=?", (self.id,)).fetchone():
                    db.execute("INSERT INTO events(session,kind,body,at) VALUES(?,?,?,?)",
                               (self.id, "turn/boundary", "{}", time.time()))
        except HTTPException:
            pass

    def keep_draft(self, address, body):
        """Keep the pending draft's change log for a restart. Retention, deletion and private chats apply.

        The body is a draft_log dump: steps, selection and artifact keys only, never an approval.
        Never raises: a disk error must not turn a preview into a failure.
        """
        if self.private or self.id is None:
            return
        try:
            with self.store._db() as (db, days):
                if days != "off" and db.execute("SELECT 1 FROM sessions WHERE id=?", (self.id,)).fetchone():
                    db.execute("INSERT OR REPLACE INTO drafts VALUES(?,?,?,?)", (self.id, address, body, time.time()))
        except HTTPException:
            pass

    def drop_draft(self):
        """Forget the kept draft: it was approved, dismissed or replaced by a newer turn."""
        if self.id is None:
            return
        try:
            with self.store._db() as (db, _):
                db.execute("DELETE FROM drafts WHERE session=?", (self.id,))
        except HTTPException:
            pass

    def event(self, kind, /, **body):
        """Append one event to this chat's log. Retention, deletion and private chats apply as for messages.

        Never raises: a disk error must not turn a finished action into a failure.
        """
        if self.private or self.id is None:
            return
        try:
            with self.store._db() as (db, days):
                if days == "off":
                    return
                if db.execute("SELECT 1 FROM sessions WHERE id=?", (self.id,)).fetchone():
                    db.execute("INSERT INTO events(session,kind,body,at) VALUES(?,?,?,?)",
                               (self.id, kind, json.dumps(body, ensure_ascii=False, default=str), time.time()))
        except HTTPException:
            pass
