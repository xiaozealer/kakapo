"""One requested repair of a saved chapter line, with a checked preview and undo.

Only a live, server-issued ticket can change the current take. Previews are normal
cache entries. Only the editor's explicit choice writes to the book. No action
in this workflow records a preference or grants permission for training.
"""

from __future__ import annotations

import re
import secrets
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from kakapo import books, director, marking
from kakapo.project.artifacts import sha256_file
from kakapo.reviewer.manuscript import cue_for
from kakapo.reviewer.performance import previous
from kakapo.reviewer.speech import requests_whisper
from kakapo.studio import listening
from kakapo.studio.chapter_review import cast_snapshot, line_flags, stamp
from kakapo.studio.narration import TakeChanged, line_request
from kakapo.studio.pace_repair import PaceEdit


def context(engine, chapter, index):
    """Bind the offer to this voice library and this cue, including its absence."""
    link = previous(chapter, index)
    version = stamp(Path(engine.root).resolve(), link.path) if link and not link.changed else None
    return cast_snapshot(engine, chapter), cue_for(chapter, index), link, version


def _whisper_direction(req):
    """The whisper direction offered for a line whose narration says it is whispered.

    A typed mood or a saved delivery is a choice made elsewhere, so it is never replaced. Free delivery
    words are not judged here: the offer shows them beside the whisper and the user decides.
    """
    if req.get("mood") not in (None, "", "auto") or req.get("mood2") or req.get("delivery_id"):
        return None
    chinese = re.search(r"[\u4e00-\u9fff]", req["text"])
    return "全句耳语" if chinese else "whispering, soft and close"


def proposal(req, review, facts):
    """An audition is opt-in. A broad mood estimate cannot prescribe a retry."""
    words = req.get("words")
    problems = {issue["code"] for issue in review["issues"]}
    if (
        problems & {"reference_audio", "repeated_line"}
        and "transcript" in review["checked"]
        and words
        and facts.get("words")
        and director.copies_dialogue(words, req["text"])
        and req.get("mood") in (None, "", "auto")
        and not req.get("mood2")
    ):
        return "remove_copy"
    can_vary = facts.get("takes") and 0 <= (req.get("take") or 0) < 99
    if can_vary and review["status"] == "retry":
        return "new_take"
    if facts.get("words") and not review.get("missing") and {"whisper", "speaker", "transcript"} <= set(review["checked"]):
        if problems == {"voiced_whisper"} and can_vary and requests_whisper(words):
            return "whisper"
        if problems == {"script_whisper"} and review.get("manuscript_cue") and _whisper_direction(req):
            return "script_whisper"
    return None


def requested_retry(report, req, facts):
    """Only an explicitly selected flag can request another reading for a concrete missed word or identity error.

    A short substitution, generic mood estimate or voice similarity score
    alone requires a manual decision. Never change the script or recast.
    """
    if not facts.get("takes") or not 0 <= (req.get("take") or 0) < 99:
        return False
    codes = {issue["code"] for issue in report["issues"]}
    if not {"speaker", "transcript"} <= set(report["checked"]) or report.get("missing"):
        return False
    if codes == {"repeated_line"}:
        return True
    if codes == {"words"}:
        return any(x.get("kind") == "delete" and x.get("expected") for x in report.get("differences") or ())
    return codes == {"cast"} and (report.get("cast_evidence") or {}).get("state") == "rival"


def corrected(line, action, *, pair=None, variation=0):
    """Synchronize the editable controls with the request that will generate this take."""
    out = deepcopy(line)
    req = out["req"]
    if action in ("remove_copy", "script_whisper"):
        words = _whisper_direction(req) if action == "script_whisper" else None
        if action == "script_whisper" and not words:
            raise TakeChanged
        req["words"] = out["words"] = words
        if isinstance(out.get("sheet"), dict) and "words" in out["sheet"]:
            out["sheet"]["words"] = words or ""
    elif action == "whisper" and pair:
        req["ref_id"] = out["ref_id"] = pair[0]
        req["support_ref_id"] = out["support_ref_id"] = pair[1]
    elif action in ("new_take", "whisper"):
        req["take"] = out["take"] = (req.get("take") or 0) + 1
    else:
        raise ValueError("Unknown repair")
    if variation:
        if action not in ("script_whisper", "whisper") or pair:
            raise TakeChanged
        req["take"] = out["take"] = (req.get("take") or 0) + variation
    out["key"] = books.line_key(req)
    return out


def rechecked(before, after):
    """Require a transcript, a voice check and at least the original coverage."""
    return (
        not after["missing"]
        and {"speaker", "transcript", *before["checked"]} <= set(after["checked"])
        and before["models"].items() <= after["models"].items()
    )


def cleared(before, after):
    return after["status"] == "pass" and rechecked(before, after)


@dataclass(frozen=True)
class Take:
    line: dict
    audio: dict
    digest: str
    record_digest: str | None

    @classmethod
    def capture(cls, root, line):
        recording = deepcopy(line["res"])
        script = {k: deepcopy(v) for k, v in line.items() if k not in {"res", "check", "failed"}}
        _, audio_hash, record_hash = _proof(root, recording)
        return cls(script, recording, audio_hash, record_hash)

    def matches(self, root, line):
        return self == Take.capture(root, line)

    def verify(self, root):
        path, digest, record = _proof(root, self.audio)
        if (digest, record) != (self.digest, self.record_digest):
            raise TakeChanged
        return path


def _proof(root, res):
    """The audio and its generation record form a single take, including on undo."""
    root = Path(root).resolve()
    source = root / res["path"]
    path = source.resolve()
    if source.is_symlink() or not path.is_relative_to(root) or not path.is_file():
        raise TakeChanged
    record = marking.speech_record_path(path) if path.name.startswith("sp_") else None
    if record and record.is_symlink():
        raise TakeChanged
    try:
        return path, sha256_file(path), sha256_file(record) if record and record.exists() else None
    except OSError as ex:
        raise TakeChanged from ex


@dataclass(frozen=True)
class Support:
    """A selectable recording of this actor. Never accept paths or another voice from the client."""

    id: str
    text: str
    audio: str
    version: tuple

    @classmethod
    def available(cls, engine, take):
        if engine.ref_clips < 2 or not engine.speech.facts().get("reference_pair"):
            return ()
        primary = take.audio["ref_id"]
        refs = listening.voice_clips(engine, take.line)
        by_id = {ref.get("id"): ref for ref in refs}
        if not by_id.get(primary) or len(by_id) != len(refs):
            return ()
        root = Path(engine.root).resolve()
        first = stamp(root, by_id[primary].get("audio"))
        if not first:
            return ()
        # A paired audition uses exactly two clips. Let the user replace even
        # multiple automatically chosen extras, while preserving the anchor.
        more = take.audio.get("more_refs") or []
        if not isinstance(more, list) or any(not isinstance(r, dict) or not isinstance(r.get("id"), str) for r in more):
            return ()
        present = more[0]["id"] if len(more) == 1 else None
        choices = []
        for key, ref in by_id.items():
            text = (ref.get("text") or "").strip()
            if not key or key in (primary, present) or not text or text == take.line["text"].strip():
                continue
            version = stamp(root, ref.get("audio"))
            if version and version[:2] != first[:2]:
                choices.append(cls(key, text, ref["audio"], version))
        return tuple(choices)

    def show(self, url_of):
        return dict(id=self.id, text=self.text, url=url_of(self.audio))


@dataclass(frozen=True)
class Ticket:
    address: tuple
    action: str
    original: Take
    report: dict
    replacement: Take | None = None
    cast: tuple | None = None
    choices: tuple[Support, ...] = ()
    support: Support | None = None
    pace: PaceEdit | None = None
    variation: int = 0

    def another_whisper(self, line, report, facts):
        """Offer another seed only when the sole remaining issue is audible voicing.

        No work starts without a fresh click. Neither a failing audition nor
        its ticket may ever stand in for the chapter's current recording.
        """
        if (self.action not in ("whisper", "script_whisper") or self.variation >= 2 or self.support
                or report["status"] != "check" or {i["code"] for i in report["issues"]} != {"voiced_whisper"}
                or not rechecked(self.report, report) or not facts.get("takes")
                or not 0 <= (line["req"].get("take") or 0) < 99):
            return None
        source = self.original.line
        if source.get("take", source["req"].get("take")) != source["req"].get("take"):
            return None
        return replace(self, variation=self.variation + 1, choices=())


class TakeRepairs:
    """Short-lived, single-use tickets. Hold the shelf lock only for snapshots and commits."""

    def __init__(self, workflow, url_of):
        self.workflow = workflow
        self.shelf = workflow.shelf
        self.url_of = url_of
        self.pending = {}

    def _remember(self, ticket):
        while len(self.pending) >= 32:
            self.pending.pop(next(iter(self.pending)))
        key = secrets.token_urlsafe(24)
        self.pending[key] = ticket
        return key

    def _proposal(self, address, original, report, cast, targets, *, requested=False):
        engine = self.workflow.engine
        line, res = original.line, original.audio
        req = line.get("req")
        if not isinstance(req, dict) or not line.get("id") or res.get("edit") or not res.get("ref_id"):
            return None
        # Legacy requests can lack today's controls. Reviewing their audio is
        # still useful, but guessing those settings could regenerate a different line.
        try:
            if line_request(line) != req or books.line_key(req) != line.get("key"):
                return None
        except (TypeError, ValueError):
            return None
        pace = PaceEdit.propose(line, report, targets)
        if not pace and not report["issues"]:
            return None
        action = "pace" if pace else proposal(req, report, engine.speech.facts())
        if not action and requested and requested_retry(report, req, engine.speech.facts()):
            action = "new_take"
        if (
            not action
            or req.get("delivery_id")
            or req.get("pitch") is not None
            or req.get("volume") is not None
            or (action == "remove_copy" and line.get("words", req["words"]) != req["words"])
            or (action in ("new_take", "whisper") and line.get("take", req.get("take")) != req.get("take"))
            or (action in ("whisper", "script_whisper") and (line.get("words", req["words"]) != req["words"] or not engine.direction))
            or any(req[k] != line.get(k) for k in ("text", "voice"))
            or (Path(engine.root) / res["path"]).resolve().parent != Path(engine.cache).resolve()
        ):
            return None
        if not pace:
            try:
                plugin = engine.plugin()
            except ValueError:
                return None
            if plugin.remote or not plugin.variant or plugin.variant.network == "run":
                return None
        choices = Support.available(engine, original) if action == "whisper" else ()
        return Ticket(address, action, original, dict(report), cast=cast, choices=choices, pace=pace)

    def offer(self, address, original, report, cast, targets=None, *, requested=False):
        ticket = self._proposal(address, original, report, cast, targets, requested=requested)
        with self.shelf.lock:
            # A pass is also a decision about a specific recording. Verify
            # the review snapshot even if there is no correction to offer.
            self._reviewed(address, original, cast)
            if ticket is None:
                return None
            key = self._remember(ticket)
        offer = dict(action=ticket.action, ticket=key)
        if ticket.action == "script_whisper":
            offer["words"] = _whisper_direction(ticket.original.line["req"])
        if ticket.pace:
            offer.update(asdict(ticket.pace))
        if ticket.choices:
            offer["references"] = [x.show(self.url_of) for x in ticket.choices]
        return offer

    def _reviewed(self, address, original, cast):
        bid, n, i = address
        chapter, state = self.shelf.view(bid, n)
        if not (0 <= i < len(chapter)) or not chapter[i].get("res") or not original.matches(self.shelf.root, chapter[i]):
            raise TakeChanged
        # A different voice library, recast role or revised cue invalidates the review.
        # Restoring the old file does not depend on reproducing its direction.
        if cast is not None and context(self.workflow.engine, chapter, i) != cast:
            raise TakeChanged
        return chapter, state

    def _current(self, ticket):
        bid, n, _ = ticket.address
        if self.workflow.runner.uses(bid, n, include_queue=True):
            raise TakeChanged
        chapter, state = self._reviewed(ticket.address, ticket.original, ticket.cast)
        flags = line_flags(self.shelf.chapters.find(bid, n), chapter[ticket.address[2]])
        if not flags or flags["ignored"] or flags["locked"]:
            raise TakeChanged
        if ticket.support and ticket.support not in Support.available(self.workflow.engine, ticket.original):
            raise TakeChanged
        return chapter, state

    def redeem(self, address, key, *, preview, support_ref_id=None):
        with self.shelf.lock:
            ticket = self.pending.get(key)
            if not ticket or ticket.address != address or preview != (ticket.replacement is None):
                raise TakeChanged
            if support_ref_id is not None:
                choice = next((row for row in ticket.choices if row.id == support_ref_id), None)
                if not preview or not choice:
                    raise TakeChanged
                ticket = replace(ticket, support=choice, choices=())
            del self.pending[key]
            if not preview:
                # Withdrawal and project saves use this same lock ordering.
                with self.shelf.chapters.store.lock:
                    _, state = self._current(ticket)
                    return self._select(ticket, state)
            chapter, _ = self._current(ticket)
        return self._preview(ticket, chapter)

    def _preview(self, ticket, chapter):
        bid, n, i = ticket.address
        old = ticket.original
        if ticket.pace:
            refs = listening.references(self.workflow.engine, dict(old.line, res=old.audio))
            current = ticket.pace.preview(self.shelf.root, old, self.url_of, clips=[r.get("audio") for r in refs])
        else:
            pair = (old.audio["ref_id"], ticket.support.id) if ticket.support else None
            revised = corrected(old.line, ticket.action, pair=pair, variation=ticket.variation)
            current = dict(revised, res=self.workflow.narration.preview(old.line["req"], revised["req"], old.audio, pair=pair))
        candidate = Take.capture(self.shelf.root, current)
        if candidate.digest == old.digest:
            raise TakeChanged
        chapter[i] = current
        include_emotion = "emotion/1" in ticket.report["models"] or listening.mood_target(current) is not None
        report = listening.inspect_line(
            self.workflow.plans,
            self.workflow.engine,
            current,
            self.shelf.chapters.find(bid, n),
            chapter=chapter,
            include_emotion=include_emotion,
        )
        if ticket.pace and ticket.pace.factor < 1 and report.get("differences") == []:
            from kakapo.reviewer.content import rate

            # Show the post-edit rate for this comparison only. Chapter pace
            # targets always exclude character dialogue.
            estimate = rate(current["text"], report["signal"])
            if estimate:
                report["review"]["evidence"]["pace"] = estimate
        passed = cleared(ticket.report, report) and (not ticket.pace or ticket.pace.reached(report))
        with self.shelf.lock:
            self._current(ticket)
            candidate.verify(self.shelf.root)
            commit = self._remember(Ticket(ticket.address, "select", old, report, candidate, ticket.cast, support=ticket.support)) if passed else None
            result = dict(url=self.url_of(candidate.audio["path"]), review=report, ticket=commit)
            if not passed and ticket.action in ("whisper", "script_whisper"):
                followup = ticket.another_whisper(current, report, self.workflow.engine.speech.facts())
                if followup:
                    result["next_preview"] = self._remember(followup)
        return result

    def _select(self, ticket, state):
        bid, n, i = ticket.address
        take = ticket.replacement
        key = take.line["key"]
        path = take.verify(self.shelf.root)
        # The chapter indexes results by generation request. Sharing a request
        # with an unrelated line is safe only if it already uses this exact file.
        if any(j != i and line.get("key") == key for j, line in enumerate(state["lines"])):
            other = state["results"].get(key)
            if not other or other["path"] != take.audio["path"]:
                raise TakeChanged
        state["lines"][i] = deepcopy(take.line)
        if key == ticket.original.line["key"]:
            # The project retains prior checks by (audio hash, key). Never
            # copy an old result to the same words at a different speed.
            state["checks"].pop(key, None)
        state["results"][key] = take.audio
        state["failures"].pop(key, None)
        # Bytes can already exist as an unrelated import. The shared
        # artifact store deduplicates by audio hash, so never let that
        # discard a generated take's model or withdrawal dependencies.
        try:
            with self.shelf.chapters.arts.locked_record(take.digest) as existing:
                if existing and ticket.action == "select" and path.name.startswith("sp_"):
                    source = marking.speech_record(path)
                    if (existing.get("origin") != "legacy" or existing.get("name") != path.name
                            or existing.get("plugin") != (source.get("plugin") or "unknown")
                            or existing.get("inputs") != (source.get("inputs") or [])):
                        raise TakeChanged
                self.shelf.put_state(bid, n, state)
        except KeyError as ex:
            raise TakeChanged from ex
        undo = None
        if ticket.action == "select":
            undo = self._remember(Ticket(ticket.address, "restore", take, {}, ticket.original))
        return dict(key=key, path=take.audio["path"], ticket=undo)
