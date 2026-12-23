"""Reads see the conversation's pending draft: one view for list, read, measure and draft edits.

Invariants, not cases: every property set can draft reads back from the draft and from the saved
state; a measurement follows the draft without saving anything; a read admits a handle from the other
view or an older revision and answers in its own view with fresh handles and a note, while an edit refuses
it as stale; dismissing the draft returns reads to the saved state; and a scripted draft, measure, revise,
measure, approve loop applies the revised value with Undo intact.
"""
import json

import pytest

from kakapo.studio.conversation import primitives, views
from tests.test_assistant_books import studio as studio
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book
from tests.test_primitives import call, drafted, handle, record, response, results
from tests.test_primitives import native as native

# A drafted value for every property set may change. The test below fails when a kind declares a new one.
VALUES = {
    "clip": dict(name="Renamed", gain_db=-18.0, pan=.5, start_s=2.5, trim_start_s=.8, trim_end_s=4.0, fade_out_s=.5),
    "track": dict(name="Score", gain_db=-6.0, mute=True, solo=True, position=1),
    "project": dict(name="Desk two", sample_rate=48000, channels=1),
}
TARGETS = {"clip": "c1", "track": "t2"}
CASES = [(kind, prop) for kind, values in VALUES.items() for prop in values]


def target(desk, kind):
    return TARGETS.get(kind, desk.p.id)


def test_every_editable_property_has_a_drafted_value():
    assert {kind: set(values) for kind, values in VALUES.items()} == {
        kind: set(names) for kind, names in primitives.EDITABLE.items()}


def _turn(desk, previous=None, **ctx):
    return ask(desk, "Go on.", previous=previous, **{"clip": None, **ctx})


@pytest.mark.parametrize("kind,prop", CASES)
def test_a_read_after_a_draft_returns_the_drafted_value_and_the_saved_view_the_saved_one(desk, native, kind, prop):
    queue, sent = native
    ident, value = target(desk, kind), VALUES[kind][prop]
    before = stamp(desk)
    queue.append(response(call("studio_set", {"handle": handle(desk, kind, ident), prop: value})))
    card = _turn(desk)
    assert card["token"] and stamp(desk) == before, card
    queue.extend([response(call("studio_read", {"handle": drafted(desk, card, kind, ident)}),
                           call("studio_read", {"handle": handle(desk, kind, ident), "view": "saved"})),
                  response(text="Read.")])
    _turn(desk, card)
    draft_read, saved_read = results(sent[-1])[-2:]
    assert draft_read["view"]["state"] == "draft" and saved_read["view"]["state"] == "saved"
    shown, kept = draft_read["records"][0], saved_read["records"][0]
    p = desk.store.load(desk.p.id)
    original = p if kind == "project" else (p.clip(ident) if kind == "clip" else p.track(ident))
    if prop in ("trim_start_s", "trim_end_s", "fade_out_s"):
        old = original.trim.get(prop.removeprefix("trim_"))
    elif prop == "start_s":
        old = desk.store.times(p)[ident][0]
    elif prop == "position":
        old = 1 + [t.id for t in p.tracks].index(ident)
    else:
        old = getattr(original, prop)
    assert old != value
    assert shown[prop] == value and kept[prop] == old
    assert shown["handle"] != kept["handle"] and stamp(desk) == before


def _measure_rms(facts):
    return facts["records"][0]["rms_dbfs"]


def test_measure_of_a_draft_moves_with_its_gain_and_saves_nothing(desk, native):
    queue, sent = native
    before = stamp(desk)
    queue.append(response(call("studio_set", {"handle": handle(desk, "clip", "c1"), "gain_db": -18})))
    card = _turn(desk)
    queue.extend([response(call("studio_measure", {"handle": drafted(desk, card, "clip", "c1")}),
                           call("studio_measure", {"handle": handle(desk, "clip", "c1"), "view": "saved"}),
                           call("studio_measure", {"handle": drafted(desk, card, "project", desk.p.id)})),
                  response(text="Measured.")])
    _turn(desk, card)
    draft, saved, mix = results(sent[-1])[-3:]
    assert _measure_rms(saved) - _measure_rms(draft) == pytest.approx(18, abs=.2)
    assert draft["records"][0]["peak_dbfs"] < saved["records"][0]["peak_dbfs"]
    assert mix["view"]["state"] == "draft" and mix["records"][0]["rms_dbfs"] is not None
    assert stamp(desk) == before


def _clip_handle(queue):
    """The model finds the interview clip the way a model would: list, then list its track."""
    queue.extend([
        response(call("studio_list", {})),
        lambda req: response(call("studio_list", {"handle": record(results(req)[-1], "Interview")["handle"]})),
    ])


def test_draft_measure_revise_measure_approve_then_undo(desk, native):
    queue, sent = native
    before = stamp(desk)
    level = desk.store.load(desk.p.id).clip("c1").gain_db

    # Draft: read, then set the level. Nothing is saved.
    _clip_handle(queue)
    queue.append(lambda req: response(call("studio_set", {"handle": results(req)[-1]["records"][0]["handle"],
                                                          "gain_db": -18})))
    first = _turn(desk)
    assert first["token"] and stamp(desk) == before
    old = results(sent[-1])[-1]["records"][0]["handle"]
    on_draft = drafted(desk, first, "clip", "c1")

    # Measure with the handle read before the draft: a read measures the draft and returns a fresh handle.
    # The model finds it too quiet and revises it on the same draft with that fresh handle.
    queue.extend([
        response(call("studio_measure", {"handle": old})),
        lambda req: response(call("studio_set", {"handle": results(req)[-1]["records"][0]["handle"], "gain_db": -12})),
    ])
    second = _turn(desk, first)
    too_quiet = results(sent[-1])[-1]
    assert too_quiet["view"]["state"] == "draft" and "saved state" in too_quiet["view"]["handles"]
    assert too_quiet["records"][0]["handle"] == on_draft != old
    assert second["token"] and stamp(desk) == before
    act(desk, first, status=409)

    # Measure again: the revised draft is what the reads show. A read keeps the draft pending.
    _clip_handle(queue)
    queue.extend([lambda req: response(call("studio_measure", {"handle": results(req)[-1]["records"][0]["handle"]})),
                  response(text="Six decibels louder than before; it sits well now.")])
    third = _turn(desk, second)
    revised = results(sent[-1])[-1]
    assert _measure_rms(revised) - _measure_rms(too_quiet) == pytest.approx(6, abs=.2)
    assert third["resume"] == "preview" and "token" not in third and stamp(desk) == before

    # Approve: the user brings the approval back; the revised value is applied, and Undo restores.
    resumed = desk.client.post("/api/assistant/resume", json=dict(
        turn=third["turn"], context={"workspace": "timeline", "project": desk.p.id, "clip": None}))
    assert resumed.status_code == 200, resumed.text
    done = act(desk, resumed.json())
    assert desk.store.load(desk.p.id).clip("c1").gain_db == -12
    act(desk, done, undo=True)
    assert stamp(desk) == before and desk.store.load(desk.p.id).clip("c1").gain_db == level


def test_dismissing_the_draft_returns_reads_to_the_saved_state(desk, native):
    queue, sent = native
    queue.append(response(call("studio_set", {"handle": handle(desk, "clip", "c1"), "gain_db": -18})))
    card = _turn(desk)
    draft_handle = drafted(desk, card, "clip", "c1")
    ctx = dict(workspace="timeline", project=desk.p.id, clip=None)
    assert desk.client.post("/api/assistant/dismiss", json=dict(turn=card["turn"], context=ctx)).status_code == 200
    queue.extend([response(call("studio_read", {"handle": handle(desk, "clip", "c1")}),
                           call("studio_read", {"handle": draft_handle})),
                  response(text="Back to saved.")])
    _turn(desk, card)
    saved, old = results(sent[-1])[-2:]
    assert saved["view"]["state"] == "saved" and saved["records"][0]["gain_db"] == 0
    # The dismissed draft's handle still names the clip: the read shows its saved value, with a note.
    assert old["records"][0]["gain_db"] == 0 and old["records"][0]["handle"] == handle(desk, "clip", "c1")
    assert "earlier revision" in old["view"]["handles"]


def test_a_read_admits_a_handle_from_the_other_view_and_an_edit_refuses_it(desk, native):
    queue, sent = native
    before = stamp(desk)
    queue.append(response(call("studio_set", {"handle": handle(desk, "clip", "c1"), "gain_db": -18})))
    card = _turn(desk)
    saved, drafted_handle = handle(desk, "clip", "c1"), drafted(desk, card, "clip", "c1")
    queue.extend([response(call("studio_read", {"handle": saved}),
                           call("studio_read", {"handle": drafted_handle, "view": "saved"})),
                  response(call("studio_set", {"handle": saved, "gain_db": -6})),
                  response(text="The edit needs a draft handle.")])
    reply = _turn(desk, card)
    on_draft, on_saved = results(sent[-2])[-2:]
    edit = results(sent[-1])[-1]
    assert on_draft["records"][0]["gain_db"] == -18 and on_draft["records"][0]["handle"] == drafted_handle
    assert on_saved["records"][0]["gain_db"] == 0 and on_saved["records"][0]["handle"] == saved
    assert "saved state" in on_draft["view"]["handles"] and "pending draft" in on_saved["view"]["handles"]
    assert edit["code"] == "stale_handle" and edit["nothing_ran"] and edit["view"] == views.DRAFT
    for facts in (on_draft["view"], on_saved["view"], edit):
        assert "c1" not in json.dumps(facts) and desk.p.id not in json.dumps(facts)
    assert "token" not in reply and stamp(desk) == before


def _context(request):
    """The Studio context frame the model received."""
    for message in request["messages"]:
        if message["role"] == "user" and "Studio context" in message["content"]:
            return json.loads(message["content"].split("Studio context\n", 1)[1].split("\n", 1)[0])
    raise AssertionError("no context frame")


def test_the_frame_shows_the_draft_and_its_revision(desk, native):
    queue, sent = native
    queue.append(response(call("studio_set", {"handle": handle(desk, "track", "t2"), "gain_db": -6})))
    card = _turn(desk)
    revision = drafted(desk, card, "track", "t2").rpartition("@")[2]
    queue.append(response(text="It is pending."))
    _turn(desk, card)
    frame = _context(sent[-1])
    assert frame["draft"]["revision"] == revision and "view saved" in frame["draft"]["reads"]
    # The opening snapshot shows the same view as list and read: the draft's level.
    theme, = [t for t in frame["reference"]["tracks"] if t["name"] == "Theme"]
    assert theme["level_db"] == -6


def test_book_reads_show_a_pending_chapter_draft(desk, studio, native):
    queue, sent = native
    queue.append(response(call("studio_voice_position", {"speaker": "Nia", "pan": -.8})))
    card = book(desk, studio, "Move Nia to the left.", line=None)
    assert card["token"], card

    def lines(view):
        return lambda req: response(call("studio_list", {"handle": results(req)[-1]["records"][0]["handle"],
                                                         **({"view": view} if view else {})}))
    queue.extend([response(call("studio_list", {})), lines(None),
                  response(call("studio_list", {"view": "saved"})), lines("saved"),
                  response(text="Read.")])
    book(desk, studio, "Where is Nia?", card, line=None)
    *_, shown, _, kept = (results(sent[i])[-1] for i in range(len(sent) - 4, len(sent)))
    nia = [r for r in shown["records"] if r["speaker"] == "Nia"]
    assert nia and all(r["pan"] == -.8 for r in nia) and shown["view"]["state"] == "draft"
    assert all(r["pan"] == 0 for r in kept["records"]) and kept["view"]["state"] == "saved"
    assert {r["handle"] for r in shown["records"]}.isdisjoint(r["handle"] for r in kept["records"])
