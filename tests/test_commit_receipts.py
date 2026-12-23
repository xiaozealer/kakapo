"""Approved actions run under receipts: the outcome comes from what is saved, never from the exception type.

A card may change only what Studio computed it claims, inside the conversation's scope root. A slip is
undone with the action's own Undo and refused. An action never runs twice. After a restart, an
unfinished receipt is reconciled against the saved records.
"""
import json
import threading
from dataclasses import replace

import pytest

from kakapo.book_project import LINE_ID
from kakapo.studio import edit_subjects
from kakapo.studio.conversation import commits
from tests.test_approval_results import chapter, saved
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_chat_sessions import post
from tests.test_conversation import act, stamp
from tests.test_conversation import desk as desk

PRIVATE = "/private/take.wav"


def timeline(desk):
    return dict(workspace="timeline", project=desk.p.id, clip="c1")


def wrap(desk, card, *, fail, field="token", side=None):
    """Make the approved action raise before it runs, or after it has saved its change."""
    turns = desk.service.turns
    created, kind, action = turns._entries[card[field]]

    def call(*args):
        if fail == "before":
            raise RuntimeError("worker stopped reading " + PRIVATE)
        response = action.call(*args)
        if side:
            response = side(response)
        if fail == "after":
            raise RuntimeError("worker stopped writing " + PRIVATE)
        return response

    turns._entries[card[field]] = (created, kind, replace(action, call=call))


def finished(desk, session):
    return [e for e in desk.service.sessions.events(session) if e["event"] == "action/finished"]


def last_entry(log, *outcomes):
    entry, = [e for e in log[-1][0]["history"] if e.get("outcome") in outcomes]
    return entry


def follow_up(desk, queue, card, ctx, message="What happened?"):
    queue.append(dict(kind="reply", text="I will read it first."))
    return post(desk, "", context=ctx, session=card["session"], previous=card["turn"], message=message)


# ---------------- outcomes come from evidence, for every kind of approved action


def _timeline_card(desk, queue):
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    return post(desk, "", context=timeline(desk), session="new", message="Lower this clip by 3 dB"), timeline(desk)


def _new_project_card(desk, queue):
    queue.append(plan(dict(op="new_project", name="Fresh", channels=2, sample_rate=48000)))
    return post(desk, "", context=timeline(desk), session="new", message="Create a project called Fresh"), timeline(desk)


def _undo_card(desk, queue):
    card, ctx = _timeline_card(desk, queue)
    return act(desk, card), ctx


KINDS = {"timeline edit": (_timeline_card, "token", "clip"), "new project": (_new_project_card, "token", "project"),
         "undo": (_undo_card, "undo", "clip")}


@pytest.mark.parametrize("name", KINDS)
def test_an_exception_after_a_write_is_unknown_with_the_change_never_nothing_ran(desk, model, name):
    queue, log = model
    make, field, kind = KINDS[name]
    card, ctx = make(desk, queue)
    before = len(desk.store.list()), stamp(desk)
    wrap(desk, card, fail="after", field=field)
    response = act(desk, card, undo=field == "undo", status=409)
    assert (len(desk.store.list()), stamp(desk)) != before
    assert "Check them before trying again" in response["detail"] and PRIVATE not in response["detail"]
    outcome, = finished(desk, card["session"])[-1:]
    assert outcome["outcome"] == "unknown" and any(item["kind"] == kind for item in outcome["changed"])
    follow_up(desk, queue, card, ctx)
    entry = last_entry(log, "unknown")
    assert any(item["kind"] == kind for item in entry["result"]["changed"])
    assert "nothing" not in entry["stage"] and "read the saved state" in entry["stage"]
    assert "Read those records" in entry["result"]["detail"] and PRIVATE not in json.dumps(log[-1][0])


@pytest.mark.parametrize("name", KINDS)
def test_an_exception_before_any_write_reports_that_nothing_changed(desk, model, name):
    queue, log = model
    make, field, _ = KINDS[name]
    card, ctx = make(desk, queue)
    before = len(desk.store.list()), stamp(desk)
    wrap(desk, card, fail="before", field=field)
    act(desk, card, undo=field == "undo", status=500)
    assert (len(desk.store.list()), stamp(desk)) == before
    assert finished(desk, card["session"])[-1]["outcome"] == "failed"
    follow_up(desk, queue, card, ctx)
    if field == "undo":
        # A failed Undo leaves the applied change applied, and says so.
        entry = last_entry(log, "applied")
        result = entry["undo"]
        assert result["outcome"] == "failed"
    else:
        entry = last_entry(log, "failed")
        result = entry["result"]
        assert "nothing changed" in entry["stage"]
    assert "Nothing changed" in result["detail"] and "changed" not in result


def test_an_applied_action_reports_what_it_changed_and_never_runs_twice(desk, model):
    queue, log = model
    card, ctx = _timeline_card(desk, queue)
    turns = desk.service.turns
    action = turns._entries[card["token"]][2]
    receipt = act(desk, card)
    assert receipt["changed"] == [dict(kind="clip", id="c1", label="Interview", change="updated")]
    applied = desk.store.load(desk.p.id).clip("c1").gain_db
    # The same ticket again, or the same approval under a re-issued ticket: refused, applied once.
    act(desk, card, status=409)
    again = dict(token=turns._put("confirm", action))
    assert "already ran" in act(desk, again, status=409)["detail"]
    assert desk.store.load(desk.p.id).clip("c1").gain_db == applied
    started = [e for e in desk.service.sessions.events(card["session"]) if e["event"] == "action/started"]
    assert len(started) == 1 and started[0]["receipt"]["root"] == f"project:{desk.p.id}"
    assert finished(desk, card["session"])[-1]["outcome"] == "applied"
    queue.append(dict(kind="reply", text="Done."))
    post(desk, "", context=ctx, session=card["session"], previous=receipt["turn"], message="What changed?")
    entry = last_entry(log, "applied")
    assert entry["result"]["changed"][0]["id"] == "c1"


# ---------------- after a restart


@pytest.mark.parametrize("edited, outcome", [(False, "interrupted"), (True, "unknown")])
def test_a_restart_reconciles_an_unfinished_receipt_from_the_saved_records(desk, model, edited, outcome):
    queue, log = model
    ctx = timeline(desk)
    queue.append(dict(kind="reply", text="Sure."))
    key = post(desk, "", context=ctx, session="new", message="Lower this clip by 3 dB")["session"]
    recording, _ = desk.service.sessions.bind(key, ctx)
    turns = desk.service.turns
    receipt = commits.Receipt(turns.workspace, turns.root(ctx), (), kind="apply", ident="job-1")
    recording.event("action/started", action="job-1", kind="apply", title="Lower this clip by 3 dB",
                    prompt="Lower this clip by 3 dB", receipt=receipt.public())
    if edited:
        desk.store.level_clip(desk.p.id, "c1", -3)  # It had saved before the app stopped.
    turns._entries.clear()
    queue.append(dict(kind="reply", text="Let me check."))
    post(desk, "", context=ctx, session=key, message="Did that work?")
    entry = last_entry(log, outcome)
    if edited:
        assert entry["result"]["changed"] == [dict(kind="project", id=desk.p.id, label="Corrections desk", change="updated")]
        assert "Read the saved state" in entry["result"]["detail"]
    else:
        assert "Nothing was applied" in entry["result"]["detail"] and "changed" not in entry["result"]
    done, = finished(desk, key)
    assert done["outcome"] == outcome and done["reconciled"]


# ---------------- scope root and honest cards


def test_a_proposal_outside_the_scope_root_is_refused_before_a_card(desk, model):
    queue, log = model
    ctx = timeline(desk)
    queue.append(dict(kind="reply", text="Ready."))
    first = post(desk, "", context=ctx, session="new", message="Only the theme today")
    turns = desk.service.turns
    chain = turns._entries[first["turn"]][2].state["_chain"]
    assert turns.root(ctx, chain).path == ("project", desk.p.id)
    narrowed = turns.narrow(ctx, chain, ("project", desk.p.id, "clip", "c2"))
    with pytest.raises(ValueError):
        turns.narrow(ctx, chain, ("project", desk.p.id))  # Never widened.
    before = stamp(desk)
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    card = post(desk, "", context=ctx, session=first["session"], previous=first["turn"], message="Lower this clip by 3 dB")
    assert "token" not in card and stamp(desk) == before
    refused, = [r for r in log[-1][0]["rejected"] if r.get("code") == "outside_scope"]
    assert refused["nothing_ran"] and refused["outside"][0]["id"] == "c1" and refused["scope"]["id"] == "c2"
    assert turns.root(ctx, chain) == narrowed


def test_a_change_to_a_record_not_on_the_card_is_undone_and_refused(desk, model):
    queue, log = model
    card, ctx = _timeline_card(desk, queue)
    before = stamp(desk)
    original = desk.store.load(desk.p.id).clip("c2").gain_db

    def slip(response):
        desk.store.level_clip(desk.p.id, "c2", -9)  # A record the card never named.

        def undo():
            desk.store.level_clip(desk.p.id, "c2", original)
            return response["undo"]()

        return dict(response, undo=undo)

    wrap(desk, card, fail=None, side=slip)
    assert "undone" in act(desk, card, status=409)["detail"]
    assert stamp(desk) == before
    outcome = finished(desk, card["session"])[-1]
    assert outcome["outcome"] == "refused" and outcome["code"] == "outside_approval"
    assert [item["id"] for item in outcome["outside_approval"]] == ["c2"]
    follow_up(desk, queue, card, ctx)
    entry = last_entry(log, "refused")
    assert "outside its approval" in entry["stage"] and entry["result"]["outside_approval"][0]["id"] == "c2"


def test_a_slip_that_cannot_be_undone_is_unknown_and_names_what_changed(desk, model):
    queue, _ = model
    card, _ = _timeline_card(desk, queue)

    def slip(response):
        desk.store.level_clip(desk.p.id, "c2", -9)
        return {k: v for k, v in response.items() if k != "undo"}

    wrap(desk, card, fail=None, side=slip)
    assert "could not be undone" in act(desk, card, status=409)["detail"]
    outcome = finished(desk, card["session"])[-1]
    assert outcome["outcome"] == "unknown" and {item["id"] for item in outcome["changed"]} == {"c1", "c2"}


def _offer(desk, ctx, chain, **proposal):
    return desk.service.turns.present(ctx, dict(dict(confirm="Apply", title="Edit", execute=lambda: {}), **proposal,
                                                 state={"_chain": chain}), scope="Story")


def _edited(lines, word):
    return [dict(line, text=line["text"] + " " + word) if i == 0 else line for i, line in enumerate(lines)]


def test_a_chapter_scope_refuses_other_chapters_and_the_book_and_undoes_a_slip(desk, studio):
    ctx = dict(studio.context)
    bid, turns = ctx["book"], desk.service.turns
    chain = "subagent-chapter-1"
    assert turns.root(ctx, chain).path == ("book", bid)
    assert turns.narrow(ctx, chain, ("book", bid, "chapter", 1)).path == ("book", bid, "chapter", "1")
    one, two = chapter(studio, 1), chapter(studio, 2)
    other_line = edit_subjects.subject("line", 1, "NARRATOR", chapter=2, line_id=two[0][LINE_ID])
    whole_book = edit_subjects.subject("book", bid, "Story")
    for proposal in (dict(subjects=[other_line]), dict(subjects=[whole_book]), dict(chapters=[1, 2])):
        card = _offer(desk, ctx, chain, **proposal)
        assert "token" not in card and card["title"] == "Outside this conversation's scope"
    own_line = edit_subjects.subject("line", 1, "NARRATOR", chapter=1, line_id=one[0][LINE_ID])
    assert _offer(desk, ctx, chain, subjects=[own_line])["token"]

    def slip():
        saved(studio, _edited(one, "Again."), 1)
        saved(studio, _edited(two, "Slipped."), 2)

        def undo():
            saved(studio, two, 2)
            saved(studio, one, 1)
            return dict(title="Undone")

        return dict(title="Edited", undo=undo)

    card = _offer(desk, ctx, chain, execute=slip)
    # No exact list: the card claims the whole root, and says so.
    assert card["subjects"] == [dict(kind="chapter", id="1", label="The first room", change="updated", within=True)]
    act(desk, card, status=409)
    assert [x["text"] for x in chapter(studio, 1)] == [x["text"] for x in one]
    assert [x["text"] for x in chapter(studio, 2)] == [x["text"] for x in two]

    def inside():
        saved(studio, _edited(one, "Again."), 1)
        return dict(title="Edited")

    applied = act(desk, _offer(desk, ctx, chain, execute=inside))
    assert {(x["kind"], x.get("chapter")) for x in applied["changed"]} == {("line", 1)}


def test_a_record_another_writer_changes_meanwhile_is_not_the_actions(desk, studio):
    ctx = dict(studio.context)
    turns, chain = desk.service.turns, "subagent-chapter-1"
    turns.narrow(ctx, chain, ("book", ctx["book"], "chapter", 1))
    one, two = chapter(studio, 1), chapter(studio, 2)

    def execute():
        saved(studio, _edited(one, "Again."), 1)
        # A background render of another chapter, in its own thread, while the action runs.
        writer = threading.Thread(target=saved, args=(studio, _edited(two, "Rendered."), 2))
        writer.start()
        writer.join()
        return dict(title="Edited")

    applied = act(desk, _offer(desk, ctx, chain, execute=execute))
    assert {x.get("chapter") for x in applied["changed"]} == {1}
    assert chapter(studio, 2)[0]["text"].endswith("Rendered.")


# ---------------- fail closed


def _unreadable(monkeypatch, moment):
    """The saved records cannot be read while the receipt reads them, before the action or after it."""
    real, reading = commits.records.snapshot, dict(fails=False)

    def snapshot(workspace):
        if reading["fails"]:
            raise OSError("disk went away")
        return real(workspace)

    monkeypatch.setattr(commits.records, "snapshot", snapshot)
    name = "__init__" if moment == "before" else "evidence"
    original = getattr(commits.Receipt, name)

    def failing(self, *args, **kwargs):
        reading["fails"] = True
        try:
            return original(self, *args, **kwargs)
        finally:
            reading["fails"] = False

    monkeypatch.setattr(commits.Receipt, name, failing)


def test_an_assistant_proposal_never_runs_unverified_when_the_saved_state_cannot_be_read(desk, model, monkeypatch):
    queue, log = model
    card, ctx = _timeline_card(desk, queue)
    before = stamp(desk)
    _unreadable(monkeypatch, "before")
    failed = act(desk, card, status=409)
    assert "did not run" in failed["detail"] and stamp(desk) == before
    done, = finished(desk, card["session"])
    assert done["outcome"] == "refused" and done["code"] == "unverifiable"
    # The model learns that nothing ran, with Studio's public reason.
    follow_up(desk, queue, card, ctx)
    entry = last_entry(log, "refused")
    assert "did not run" in entry["result"]["detail"] and "Nothing changed" in entry["result"]["detail"]


def test_an_assistant_action_whose_result_cannot_be_read_is_unknown_not_applied(desk, model, monkeypatch):
    queue, log = model
    card, ctx = _timeline_card(desk, queue)
    _unreadable(monkeypatch, "after")
    applied = act(desk, card)
    assert applied["warning"].startswith("Studio could not read the saved state afterwards") and applied.get("undo")
    done, = finished(desk, card["session"])
    assert done["outcome"] == "unknown"


def test_an_actions_form_keeps_running_without_receipt_evidence(desk, monkeypatch):
    """Only the assistant's proposals fail closed: the user's own typed form is not the assistant's promise."""
    before = stamp(desk)
    response = desk.client.post("/api/actions/preview", json=dict(
        context=timeline(desk), steps=[dict(op="timeline_clip", gain_change_db=-3)]))
    assert response.status_code == 200, response.text
    _unreadable(monkeypatch, "before")
    applied = act(desk, response.json())
    assert applied.get("undo") and stamp(desk) != before
