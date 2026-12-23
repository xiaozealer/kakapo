"""What was made in the studio and what became of it: every take of a line, the take it was made in place of, what the
automatic check heard, and the takes each export was made from. Kept on this computer and sent nowhere.

    <workspace>/studio/feedback/takes.jsonl      one JSON object per line, appended as things happen

    {"e": "take",  "ts": ..., "path": "work/.../x.wav", "model": "voxcpm2", "by": "page" | "book", "cached": false,
                   "replaces": "work/.../w.wav" | absent, "text": ..., "voice": ..., "ref_id": ..., "asked": {...},
                   "told": "the words the model was given" | absent, "dur": 2.4, "secs": 1.9, "strength": 0.8}
    {"e": "heard", "ts": ..., "path": ..., "cer": 0.0, "heard": "...", "extra": 0}
    {"e": "kept",  "ts": ..., "by": "page" | "book", "kind": "chapter" | "edited", "title": ..., "book": ..., "chapter": ...,
                   "takes": ["work/.../x.wav", ...]}

take   a line was made. `by` says who asked: the page (someone pressed Play, Generate or Regenerate) or a book job.
       An outside agent driving the studio (`kakapo mcp`) asks as the page does, and is written as "page".
       `replaces` is the take the line had before, given by the page: with the same `asked` the line was simply tried
       again, with another `asked`, text or voice it was changed first. `asked` is the request without its defaults.
       A take found in the cache is written once per run of the studio, unless it replaces another.
heard  the automatic check of a book's line (books.py): the share of sounds it heard wrong, and what it heard.
kept   an export. `by` "book" is a book job's own Export step, which nobody chose take by take; "page" is someone
       pressing Export. A take that was replaced and is in no export was turned down.

Paths are relative to the workspace. The audio itself stays where the studio keeps it (the cache), and is gone when the
cache is cleared: the record then still says what was asked and what happened. KAKAPO_FEEDBACK=off keeps nothing.

    kakapo feedback            where the record is and what it holds
    kakapo feedback --json     the same as JSON
"""
from __future__ import annotations

import json
import os
import threading
import time

OFF = ("off", "0", "no", "false")
DEFAULTS = {"ref_id": None, "mood": "auto", "speed": 1.0, "delivery_id": None, "delivery_strength": None, "mood_strength": None, "gain_db": 0.0,
            "mood2": None, "mood_mix": 0.0, "pitch": None, "volume": None, "hold": 1.0, "sound": "none", "take": 0, "words": None}
NO_MOOD = {"mood": ("", "auto"), "mood2": ("", "auto", "neutral"), "words": ("",)}  # as the studio reads them (server.line_args): nothing asked


def enabled() -> bool:
    return os.environ.get("KAKAPO_FEEDBACK", "").strip().lower() not in OFF


def file_of(workspace) -> str:
    return os.path.join(str(workspace), "studio", "feedback", "takes.jsonl")


class Record:
    """The record of one workspace. Every method writes one line and never raises: a line of audio is never lost because
    its note could not be written (the first failure is printed)."""

    def __init__(self, workspace, on=None, now=time.time):
        self.path = file_of(workspace)
        self.on = enabled() if on is None else on
        self.now = now
        self.lock = threading.Lock()
        self.seen = set()  # the takes written in this run: one found in the cache again is not written twice
        self.warned = False

    def _write(self, event):
        if not self.on:
            return False
        try:
            line = json.dumps({"e": event.pop("e"), "ts": round(self.now(), 3), **{k: v for k, v in event.items() if v is not None}}, ensure_ascii=False)
            with self.lock:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            return True
        except Exception as ex:  # a full disk, a read-only folder, a value JSON cannot hold
            if not self.warned:
                self.warned = True
                print(f"feedback: the record could not be written ({ex}); the studio goes on without it", flush=True)
            return False

    def take(self, req: dict, res: dict, model, by="page", strength=None):
        """A made line: `req` the request as asked (TTSReq's fields), `res` what the page is told about it."""
        path = res.get("path")
        if not path:
            return False
        replaces = req.get("replaces")
        replaces = replaces if replaces and replaces != path else None
        if res.get("cached") and not replaces and path in self.seen:
            return False
        self.seen.add(path)
        asked = {k: req[k] for k, d in DEFAULTS.items() if k != "ref_id" and req.get(k) is not None and req[k] != d and req[k] not in NO_MOOD.get(k, ())}
        told = (res.get("composed") or {}).get("words")
        return self._write({"e": "take", "path": path, "model": model, "by": by, "cached": bool(res.get("cached")), "replaces": replaces,
                            "text": (req.get("text") or "").strip(), "voice": req.get("voice"), "ref_id": res.get("ref_id") or req.get("ref_id"),
                            "asked": asked, "told": told or None, "dur": res.get("dur"), "secs": res.get("secs"), "strength": strength})

    def preference(self, bid, chapter, key, path, choice, *, direction=None, reason=None, line_id=None, take=None):
        """An explicit editorial decision. Never infer a vote from a play or auto-export."""
        if choice not in ("accept", "reject", "correct") or not path or not key:
            return False
        return self._write({"e": "preference", "book": bid, "chapter": chapter, "key": key, "path": path,
                            "choice": choice, "direction": direction, "reason": reason, "line_id": line_id, "take": take,
                            "training_allowed": False})

    def heard(self, path, check):
        """The automatic check of a line ({cer, heard, extra}); None (not checked) writes nothing."""
        if not check or not path:
            return False
        return self._write({"e": "heard", "path": path, "cer": check.get("cer"), "heard": check.get("heard"), "extra": check.get("extra")})

    def kept(self, takes, by="page", kind="chapter", title=None, book=None, chapter=None):
        """An export made from `takes` (paths in the workspace, in order)."""
        takes = [t for t in takes or [] if t]
        if not takes:
            return False
        return self._write({"e": "kept", "by": by, "kind": kind, "title": title or None, "book": book, "chapter": chapter, "takes": takes})


def read(path):
    """The record's events, oldest first; lines that are not JSON objects (a write cut short) are skipped."""
    out = []
    if not os.path.isfile(path):
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                x = json.loads(line)
            except ValueError:
                continue
            if isinstance(x, dict) and x.get("e"):
                out.append(x)
    return out


def summary(events) -> dict:
    """What a record holds: takes made (by the page, by book jobs), how a replaced take was replaced, and what became
    of each take. A take is `kept` when someone's export has it, `turned_down` when it was replaced and no export has
    it, and `open` otherwise (still in a chapter, or exported only by a book job)."""
    takes, order = {}, []
    for x in events:
        if x["e"] == "take" and x.get("path"):
            if x["path"] not in takes:
                order.append(x["path"])
            takes[x["path"]] = x  # the last note of a take says how it was last asked for
    kept_page = {t for x in events if x["e"] == "kept" and x.get("by") == "page" for t in x.get("takes") or []}
    kept_book = {t for x in events if x["e"] == "kept" and x.get("by") != "page" for t in x.get("takes") or []}
    replaced = {}
    for x in events:
        if x["e"] == "take" and x.get("replaces"):
            replaced.setdefault(x["replaces"], x)
    again = changed = 0
    for old, new in replaced.items():
        before = takes.get(old)
        if before is None:
            continue
        same = all(before.get(k) == new.get(k) for k in ("text", "voice", "ref_id")) and \
            {k: v for k, v in (before.get("asked") or {}).items() if k != "take"} == {k: v for k, v in (new.get("asked") or {}).items() if k != "take"}
        again, changed = again + same, changed + (not same)
    known = set(order)
    return {"takes": len(order), "by_page": sum(takes[p].get("by") == "page" for p in order), "by_book": sum(takes[p].get("by") == "book" for p in order),
            "replaced": len(replaced), "tried_again": again, "changed_first": changed,
            "kept": len(kept_page & known), "kept_by_book_job": len((kept_book - kept_page) & known),
            "turned_down": len({p for p in replaced if p in known} - kept_page - kept_book),
            "open": len(known - kept_page - kept_book - set(replaced)),
            "checked": len({x["path"] for x in events if x["e"] == "heard" and x.get("path")}),
            "exports": sum(x["e"] == "kept" for x in events),
            "models": sorted({takes[p].get("model") for p in order if takes[p].get("model")})}


def main(argv=None):
    import argparse

    from kakapo import config

    ap = argparse.ArgumentParser(prog="kakapo feedback", description="The record of takes made in the studio and which were kept (on this computer only).")
    ap.add_argument("--json", action="store_true", help="print the summary as JSON")
    a = ap.parse_args(argv)
    path = file_of(config.workspace())
    s = dict(summary(read(path)), file=path, on=enabled())
    if a.json:
        print(json.dumps(s, ensure_ascii=False, indent=2))
        return 0
    print(f"{path}" + ("" if os.path.isfile(path) else "  (nothing kept yet)"))
    if not s["on"]:
        print("KAKAPO_FEEDBACK is off: nothing is being added")
    print(f"takes        {s['takes']}  ({s['by_page']} asked for on the page, {s['by_book']} by book jobs)" + (f"  models: {', '.join(s['models'])}" if s["models"] else ""))
    print(f"replaced     {s['replaced']}  ({s['tried_again']} tried again as they were, {s['changed_first']} changed first)")
    print(f"kept         {s['kept']} in an export someone asked for, {s['kept_by_book_job']} only in a book job's own export")
    print(f"turned down  {s['turned_down']}  (replaced and in no export)")
    print(f"open         {s['open']}  (neither replaced nor exported)")
    print(f"checked      {s['checked']} heard by the automatic check;  exports {s['exports']}")
    print("Nothing here is sent anywhere.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
