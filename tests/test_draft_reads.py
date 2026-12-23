"""Reads with any handle, and the Reviewer as a read, while a draft is pending.

Invariants, not cases:
- every read tool that takes a handle answers an old saved-state handle after a draft exactly as it answers
  the draft's own handle, with fresh handles and a note; every edit tool refuses that handle as stale;
- a chapter draft's reads do the same with chapter and line handles;
- review checks the pending draft's audio by default and the saved audio with view saved, saves nothing,
  offers no card, and leaves the draft's approval valid.
"""
import json
from types import SimpleNamespace

import pytest

from kakapo.action_schema import function_name
from kakapo.studio.conversation import primitives, views
from kakapo.studio.conversation.planning import Caller
from tests.test_assistant_books import studio as studio
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book
from tests.test_primitives import call, drafted, handle, response, results
from tests.test_primitives import native as native

# One object of every kind a read may take. The asset is the interview clip's first take.
OBJECTS = {"project": None, "track": "t1", "clip": "c1", "asset": "c1.1"}
# What each edit tool needs besides its handle, so that only the handle can make it fail.
EDITS = {"set": dict(gain_db=-6), "place": dict(start_s=2.0), "split": dict(offset_s=1.0), "remove": {}}


def _ident(desk, kind):
    return OBJECTS[kind] or desk.p.id


def _turn(desk, previous=None, **ctx):
    return ask(desk, "Go on.", previous=previous, **{"clip": None, **ctx})


def _chat(desk, **ctx):
    return SimpleNamespace(caller=Caller.ASSISTANT, model=object(), project=desk.p, ctx=dict(ctx),
                           studio=desk.service)


def _handled(operations):
    return sorted(name for name, op in operations.items() if "handle" in op.fields.model_fields)


def test_the_registry_reads_and_edits_are_the_ones_these_invariants_cover(desk):
    chat = _chat(desk)
    assert _handled(primitives.timeline_reads(chat)) == sorted(primitives.READ_OPS)
    assert _handled(primitives.draft_operations(chat, lambda *a: None)) == sorted(EDITS)
    assert all(op.read_only for op in primitives.timeline_reads(chat).values())


def _draft(desk, native):
    queue, _ = native
    queue.append(response(call("studio_set", {"handle": handle(desk, "clip", "c1"), "gain_db": -18})))
    card = _turn(desk)
    assert card["token"], card
    return card


def _revisions(value):
    """Every handle revision in a result."""
    text = json.dumps(value)
    return {part.split("@", 1)[1][:8] for part in text.split('"') if part.count("@") == 1 and ":" in part}


@pytest.mark.parametrize("op", primitives.READ_OPS)
def test_a_read_with_an_old_saved_handle_answers_like_the_drafts_own_handle(desk, native, op):
    queue, sent = native
    before = stamp(desk)
    card = _draft(desk, native)
    revision = drafted(desk, card, "clip", "c1").rpartition("@")[2]
    pairs = []
    for kind in OBJECTS:
        old, fresh = handle(desk, kind, _ident(desk, kind)), drafted(desk, card, kind, _ident(desk, kind))
        pairs.append((kind, old, fresh))
    wire = function_name(op)
    queue.extend([response(*(call(wire, {"handle": h}) for _, old, fresh in pairs for h in (old, fresh))),
                  response(text="Read.")])
    _turn(desk, card)
    answers = results(sent[-1])[-2 * len(pairs):]
    answered = 0
    for (kind, old, fresh), by_old, by_fresh in zip(pairs, answers[::2], answers[1::2], strict=True):
        if by_fresh.get("code") == "wrong_handle_kind":
            assert by_old.get("code") == "wrong_handle_kind", (op, kind, by_old)
            continue
        assert by_fresh.get("status") in (None, "ok"), (op, kind, by_fresh)
        # The call is echoed as the model made it; everything the read answered is the same.
        assert by_old.pop("query")["step"]["handle"] == old and by_fresh.pop("query")["step"]["handle"] == fresh
        note = by_old["view"].pop("handles")
        assert "saved state" in note and "handles" not in by_fresh["view"], (op, kind)
        assert by_old == by_fresh, (op, kind)
        assert by_old["view"]["state"] == "draft" and _revisions(by_old["records"]) == {revision}, (op, kind)
        answered += 1
    assert answered, op
    # The drafted value is what the reads show: the interview clip at -18 dB.
    clip_read = answers[2 * list(OBJECTS).index("clip")]
    if op == "read":
        assert clip_read["records"][0]["gain_db"] == -18
    elif op == "list":
        track_list = answers[2 * list(OBJECTS).index("track")]
        assert next(r for r in track_list["records"] if r["alias"] == "Interview")["gain_db"] == -18
    assert stamp(desk) == before


@pytest.mark.parametrize("op", sorted(EDITS))
def test_an_edit_with_an_old_saved_handle_is_refused_as_stale(desk, native, op):
    queue, sent = native
    before = stamp(desk)
    card = _draft(desk, native)
    queue.extend([response(call(function_name(op), {"handle": handle(desk, "clip", "c1"), **EDITS[op]})),
                  response(text="Read again first.")])
    reply = _turn(desk, card)
    refusal = results(sent[-1])[-1]
    assert refusal["code"] == "stale_handle" and refusal["nothing_ran"] and refusal["view"] == views.DRAFT, refusal
    assert "token" not in reply and stamp(desk) == before


def test_a_read_of_an_object_gone_from_the_view_is_refused_with_a_public_reason(desk, native):
    queue, sent = native
    queue.append(response(call("studio_remove", {"handle": handle(desk, "clip", "c2")})))
    card = _turn(desk)
    assert card["token"], card
    queue.extend([response(call("studio_read", {"handle": handle(desk, "clip", "c2")}),
                           call("studio_read", {"handle": handle(desk, "clip", "c2"), "view": "saved"})),
                  response(text="It is removed in the draft.")])
    _turn(desk, card)
    gone, kept = results(sent[-1])[-2:]
    assert gone["code"] == "unknown_handle" and "pending draft" in gone["reason"] and gone["view"] == views.DRAFT
    assert "c2" not in json.dumps(gone) and kept["records"][0]["handle"] == handle(desk, "clip", "c2")


def test_chapter_reads_with_saved_handles_show_the_pending_chapter_draft(desk, studio, native):
    queue, sent = native
    # Saved handles first: the chapter, then one of Nia's lines.
    queue.extend([response(call("studio_list", {})),
                  lambda req: response(call("studio_list", {"handle": results(req)[-1]["records"][0]["handle"]})),
                  response(text="Listed.")])
    listed = book(desk, studio, "List the lines.", line=None)
    chapters = results(sent[-2])[-1]["records"]
    lines = results(sent[-1])[-1]["records"]
    chapter, line = chapters[0]["handle"], next(r for r in lines if r["speaker"] == "Nia")["handle"]
    queue.append(response(call("studio_voice_position", {"speaker": "Nia", "pan": -.8})))
    card = book(desk, studio, "Move Nia to the left.", listed, line=None)
    assert card["token"], card
    queue.extend([response(call("studio_list", {"handle": chapter}), call("studio_read", {"handle": line})),
                  response(text="Read.")])
    book(desk, studio, "Where is Nia?", card, line=None)
    shown, read = results(sent[-1])[-2:]
    for facts in (shown, read):
        assert facts["view"]["state"] == "draft" and "saved state" in facts["view"]["handles"], facts
    assert all(r["pan"] == -.8 for r in shown["records"] if r["speaker"] == "Nia")
    assert read["records"][0]["pan"] == -.8 and read["records"][0]["handle"] != line
    assert read["records"][0]["handle"] in {r["handle"] for r in shown["records"]}


# ---- review: a read of one view ------------------------------------------------------------------


def _review(queue, sent, desk, previous=None, *calls, **ctx):
    """One turn in which the model calls review with each argument set, then answers."""
    queue.extend([response(*(call("assistant_review", args) for args in calls or ({},))), response(text="Reviewed.")])
    reply = ask(desk, "Go on.", previous=previous, **{"clip": None, **ctx})
    return reply, results(sent[-1])[-len(calls or ({},)):]


def _measured(facts, check, name):
    return facts["evidence"]["measurements"][check][name]


@pytest.mark.parametrize("scope,draft,check,name", [
    ("mix", dict(gain_db=-18), "loudness", "integrated_lufs"),
    ("selection", dict(trim_end_s=3.0), "duration", "seconds"),
])
def test_review_checks_the_pending_draft_saves_nothing_and_keeps_its_approval(desk, native, scope, draft, check,
                                                                             name):
    queue, sent = native
    before = stamp(desk)
    ctx = dict(clip="c1") if scope == "selection" else {}
    _, (baseline,) = _review(queue, sent, desk, None, dict(scope=scope), **ctx)
    assert baseline["view"] == {"state": "saved"}
    queue.append(response(call("studio_set", {"handle": handle(desk, "clip", "c1"), **draft})))
    card = ask(desk, "Go on.", **{"clip": None, **ctx})
    assert card["token"], card
    reply, (on_draft, on_saved) = _review(queue, sent, desk, card, dict(scope=scope), dict(scope=scope, view="saved"),
                                          **ctx)
    assert on_draft["view"]["state"] == "draft" and on_saved["view"]["state"] == "saved"
    assert on_draft["target"] == on_saved["target"] == ("mix" if scope == "mix" else "clip")
    # The draft's audio is what was checked; the saved view reports exactly what a review without a draft did.
    assert _measured(on_draft, check, name) < _measured(on_saved, check, name)
    assert on_saved["evidence"] == baseline["evidence"]
    assert desk.p.id not in json.dumps(on_draft)
    # A read offers no card and keeps the draft pending: the user can still approve it, and Undo restores.
    assert "token" not in reply and reply["resume"] == "preview" and stamp(desk) == before
    resumed = desk.client.post("/api/assistant/resume", json=dict(
        turn=reply["turn"], context={"workspace": "timeline", "project": desk.p.id, "clip": None, **ctx}))
    assert resumed.status_code == 200, resumed.text
    done = act(desk, resumed.json())
    assert stamp(desk) != before
    act(desk, done, undo=True)
    assert stamp(desk) == before


def test_review_of_a_clip_the_draft_removed_is_refused_and_the_draft_stays(desk, native):
    queue, sent = native
    queue.append(response(call("studio_remove", {"handle": handle(desk, "clip", "c2")})))
    card = ask(desk, "Go on.", clip="c2")
    assert card["token"], card
    reply, (refused,) = _review(queue, sent, desk, card, clip="c2")
    assert refused["code"] == "unknown_selection" and refused["view"] == views.DRAFT and refused["nothing_ran"]
    assert "token" not in reply and reply["resume"] == "preview"


def test_chapter_review_cannot_check_a_pending_chapter_draft_and_says_why(desk, studio, native):
    queue, sent = native
    queue.append(response(call("studio_voice_position", {"speaker": "Nia", "pan": -.8})))
    card = book(desk, studio, "Move Nia to the left.", line=None)
    assert card["token"], card
    queue.extend([response(call("assistant_review", {})), response(text="Apply or dismiss the draft first.")])
    reply = book(desk, studio, "Check the chapter.", card, line=None)
    refused = results(sent[-1])[-1]
    assert refused["code"] == "review_needs_saved" and refused["check"] == "chapter_review", refused
    assert refused["view"] == views.DRAFT and refused["nothing_ran"]
    # The draft and its approval stay: the user can still bring it back and approve it.
    assert "token" not in reply and reply.get("resume") == "preview", reply
