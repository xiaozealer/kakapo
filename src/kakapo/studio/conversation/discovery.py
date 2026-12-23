"""Request-local search over public function metadata. Never an executor or access policy."""
from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass

from . import memory

# Leave small menus intact, and every menu whose schemas fit in this share of the model's declared context
# window. Eager matches avoid a round trip on common requests.
MIN_OPERATIONS = 16
MENU_SHARE = .15
PAGE_SIZE = 6
MAX_SEARCHES = 8
SEARCH = "tool_search"
QUERY_LIMIT = 240


@dataclass(frozen=True)
class Search:
    query: str


def _terms(text):
    # FTS5 treats an unbroken Han sentence as a single word. Index adjacent pairs
    # in both labels and queries, without requiring a second tokenizer or model.
    for word in re.findall(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+", text.casefold()):
        if len(word) > 1 and "\u3400" <= word[0] <= "\u9fff":
            yield from (word[i:i + 2] for i in range(len(word) - 1))
        else:
            yield word


def _rank(functions, labels, query):
    """Use SQLite's native Porter tokenizer and BM25. No query syntax from the caller."""
    terms = list(dict.fromkeys(_terms(query)))[:64]
    if not terms:
        return []

    def rows():
        for name, fn in functions.items():
            fields = fn["parameters"]["properties"]
            title = name.removeprefix("studio_") + " " + labels.get(name, "")
            args = " ".join(k + " " + v.get("description", "") for k, v in fields.items())
            args += " " + " ".join(str(value) for field in fields.values() for value in field.get("enum", ()))
            yield (name, *(" ".join(_terms(text)) for text in (title, fn["description"], args)))

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE tools USING fts5(name UNINDEXED, title, purpose, fields, tokenize='porter unicode61')")
        db.executemany("INSERT INTO tools VALUES (?, ?, ?, ?)", rows())
        match = " OR ".join(f'"{word}"' for word in terms)
        return [row[0] for row in db.execute(
            "SELECT name FROM tools WHERE tools MATCH ? ORDER BY bm25(tools, 0, 5, 2, 1), name", (match,))]


def fits(functions):
    """Whether every schema fits the model's share of its declared context window. Unknown window: never."""
    return memory.size(list(functions.values())) <= memory.context_chars(MENU_SHARE, 0)


class Discovery:
    """Retain names across reads. Always use fresh schemas from the currently bound menu."""

    def __init__(self, planner=None, installed=None, *, history=()):
        mode = os.getenv("KAKAPO_TOOL_DISCOVERY", "").strip().lower() or "selection"
        self.labels = {}
        self.pinned = set()
        self.field_labels = {}
        if planner:
            for key, spec in planner.operations.items():
                contract = getattr(spec, "model_contract", None) or key
                self.labels[key] = " ".join((spec.label, spec.label_zh, spec.group, *(installed or {}).get(contract, ())))
                self.field_labels[key] = spec.field_labels or {}
                if spec.group in {"references", "continuation"}:
                    self.pinned.add(key)
                # Expose edits for this selection even when none of the user's
                # words overlap the registry label. Scope is already checked.
                if mode == "selection" and spec.scope != "studio" and not (spec.navigation or spec.read_only):
                    self.pinned.add(key)
            # Reuse only operation keys, never old definitions, arguments or targets.
            # Recent previews augment (never displace) this turn's search results.
            recent = set()
            for entry in reversed(history[-3:]):
                keys = [entry.get("tool"), *(item.get("op") for item in entry.get("proposed_settings", ()))]
                for key in keys:
                    if len(recent) < PAGE_SIZE and key in planner.operations:
                        recent.add(key)
            self.pinned.update(recent)
        self.loaded = set()
        # Loaded by the words of a request or search, not by the selection: listed after everything else.
        self.matched = set()
        self.opened = False
        self.remaining = 0 if mode == "off" else MAX_SEARCHES

    def open(self, tools, operations, user, shown=()):
        """shown: functions this conversation already lists. They stay loaded, so its tool list only grows."""
        functions = self._functions(tools, operations)
        if len(functions) < MIN_OPERATIONS or not self.remaining or fits(functions):
            return tools, False
        if not self.opened:
            self.opened = True
            self._load(functions, operations, user, initial=True)
        self.loaded.update(name for name, key in operations.items() if key in self.pinned)
        self.loaded.update(name for name in shown if name in functions)
        return self._menu(tools, functions)

    @staticmethod
    def _functions(tools, operations):
        return {t["function"]["name"]: t["function"] for t in tools if t["function"]["name"] in operations}

    def search(self, tools, operations, query):
        functions = self._functions(tools, operations)
        self.remaining -= 1
        added = self._load(functions, operations, query, initial=False)
        menu, searchable = self._menu(tools, functions)
        result = {"loaded": added} if searchable else {"status": "All available functions are now loaded."}
        return menu, searchable, result

    def _load(self, functions, operations, query, *, initial):
        # Providers may share a dictionary of labels across a whole workflow.
        # Index a label only on functions that actually accept its public field.
        labels = {}
        for name, fn in functions.items():
            key = operations[name]
            terms = self.field_labels.get(key, {})
            fields = (text for field in fn["parameters"]["properties"] for text in terms.get(field, ()))
            labels[name] = " ".join((self.labels.get(key, ""), *fields))
        try:
            ranked = _rank(functions, labels, query)
        except sqlite3.Error:
            # A Python build without FTS5 retains the original complete menu.
            self.remaining = 0
            return []
        exact = [word for word in query.split() if word in functions]
        additions = [name for name in dict.fromkeys(exact + ranked) if name not in self.loaded][:PAGE_SIZE]
        if not initial and not additions:
            self.remaining = 0
        self.loaded.update(additions)
        self.matched.update(name for name in additions if operations[name] not in self.pinned)
        return additions

    def _menu(self, tools, functions):
        deferred = sorted(functions.keys() - self.loaded)
        if not self.remaining or len(deferred) <= PAGE_SIZE:
            return tools, False
        search = dict(name=SEARCH, description=(
            "Load more Studio functions by purpose or exact name. Call alone, then use the returned tools. "
            "Deferred functions: " + ", ".join(deferred)),
            parameters=dict(type="object", properties={
                "query": dict(type="string", description="Short search terms or function names.", minLength=1, maxLength=QUERY_LIMIT)
            }, required=["query"], additionalProperties=False))
        visible = [t for t in tools if t["function"]["name"] not in deferred]
        # Definitions that do not depend on the request's words come first, in registry order: a new conversation on
        # the same selection then repeats a long prompt prefix that a runtime's prefix cache can reuse. Matches follow.
        stable = [t for t in visible if t["function"]["name"] not in self.matched]
        matched = [t for t in visible if t["function"]["name"] in self.matched]
        return [*stable, *matched, dict(type="function", function=search)], True
