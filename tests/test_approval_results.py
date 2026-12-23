"""Approval is a result the model sees: a dismissed proposal is declined, and the next stage of a
model's plan is proposed again by the model. Book lines keep a lasting id through edits."""
import json
import os
import shutil
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from kakapo import books
from kakapo.book_project import LINE_ID
from kakapo.studio import edit_subjects
from kakapo.studio.conversation import reference
from kakapo.studio.narration import line_request
from tests.chapter_fixture import make_studio
from tests.test_agent_loop import advance
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_chat_sessions import post
from tests.test_conversation import act, stamp
from tests.test_conversation import desk as desk


def context(desk):
    return dict(workspace="timeline", project=desk.p.id, clip="c1")


def test_dismiss_declines_the_proposal_and_retires_its_approval(desk, model):
    queue, log = model
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    before = stamp(desk)
    draft = post(desk, "", context=context(desk), session="new", message="Lower this clip by 3 dB")
    assert draft["token"]
    assert desk.client.post("/api/assistant/dismiss", json=dict(turn=draft["turn"], context=context(desk))).json() == {"dismissed": True}
    # The approval can no longer run, and a second dismiss has nothing to retire.
    assert desk.client.post("/api/assistant/confirm", json=dict(token=draft["token"])).status_code == 409
    assert desk.client.post("/api/assistant/dismiss", json=dict(turn=draft["turn"], context=context(desk))).status_code == 409
    assert stamp(desk) == before
    queue.append(dict(kind="reply", text="Understood."))
    post(desk, "", context=context(desk), session=draft["session"], previous=draft["turn"], message="Why not?")
    entry, = [e for e in log[-1][0]["history"] if e.get("outcome") == "declined"]
    assert "dismissed" in entry["result"]["detail"] and not entry.get("proposal")
    declined, = [e for e in desk.service.sessions.events(draft["session"]) if e["event"] == "approval/declined"]
    assert declined["title"]


def test_an_approved_proposal_cannot_be_declined_afterwards(desk, model):
    queue, _ = model
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    draft = post(desk, "", context=context(desk), session="new", message="Lower this clip by 3 dB")
    act(desk, draft)
    r = desk.client.post("/api/assistant/dismiss", json=dict(turn=draft["turn"], context=context(desk)))
    assert r.status_code == 409
    events = desk.service.sessions.events(draft["session"])
    assert not any(e["event"] == "approval/declined" for e in events)
    assert all(e.get("outcome") != "declined" for e in events[-1].get("dialogue", ()))


def test_a_declined_proposal_stays_declined_after_a_restart(desk, model):
    queue, _ = model
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    draft = post(desk, "", context=context(desk), session="new", message="Lower this clip by 3 dB")
    desk.client.post("/api/assistant/dismiss", json=dict(turn=draft["turn"], context=context(desk)))
    desk.service.turns._entries.clear()
    _, saved = desk.service.sessions.bind(draft["session"], context(desk), restore=True)
    assert saved["dialogue"][-1]["outcome"] == "declined"


def test_dismiss_needs_the_same_selection(desk, model):
    queue, _ = model
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    draft = post(desk, "", context=context(desk), session="new", message="Lower this clip by 3 dB")
    other = dict(context(desk), clip="c2")
    assert desk.client.post("/api/assistant/dismiss", json=dict(turn=draft["turn"], context=other)).status_code == 409
    assert desk.client.post("/api/assistant/confirm", json=dict(token=draft["token"])).is_success


def test_the_next_stage_of_a_model_plan_is_proposed_again_by_the_model(desk, model):
    queue, log = model
    queue.extend([plan(dict(op="timeline_clip", gain_db=-5), dict(op="mix", pan=.2)),
                  # Asked again after the first approval, the model revises its plan.
                  plan(dict(op="mix", pan=-.3)), KEEP])
    first = post(desk, "", context=context(desk), message="Set this clip to -5 dB. Then pan it right.")
    assert first["remaining"]
    receipt = act(desk, first)
    after_first = stamp(desk)
    calls = len(log)
    second = advance(desk, receipt)
    assert len(log) == calls + 1
    frame = log[-1][0]
    assert frame["progress"]["completed"] == ["timeline_clip"] and frame["progress"]["planned"]
    assert [s["op"] for s in frame["progress"]["planned_steps"]] == ["mix"]
    # The revised step needs its own approval. Nothing ran before it.
    assert second["token"] and second["token"] != first["token"] and stamp(desk) == after_first
    done = act(desk, act(desk, second))
    assert desk.store.load(desk.p.id).clip("c1").pan == -.3
    act(desk, done, undo=True)
    assert stamp(desk) == after_first


def test_a_model_may_answer_in_words_instead_of_the_next_stage(desk, model):
    queue, _ = model
    queue.extend([plan(dict(op="timeline_clip", gain_db=-5), dict(op="mix", pan=.2)),
                  dict(kind="reply", text="The level already sits well. Should I still pan it?")])
    first = post(desk, "", context=context(desk), message="Set this clip to -5 dB. Then pan it right.")
    receipt = act(desk, first)
    saved = stamp(desk)
    answer = advance(desk, receipt)
    assert "pan" in answer["detail"] and "token" not in answer and stamp(desk) == saved
    assert answer["undo"]


def test_a_manual_form_replays_its_stored_steps(desk, model):
    _, log = model
    ctx = dict(workspace="timeline", project=desk.p.id)
    sound = dict(source="synth", prompt="sin(440*pi*t)*exp(-2*t)", dur_s=.3)
    response = desk.client.post("/api/actions/preview", json=dict(context=ctx, message="Two layers", steps=[
        dict(op="arrange_audio", events=[dict(sound, stage="First"), dict(sound, stage="Other", start_s=.45)])]))
    assert response.is_success, response.text
    first = response.json()
    assert first["remaining"] == ["Other (1)"]
    receipt = act(desk, act(desk, first))
    second = desk.client.post("/api/assistant/advance", json=dict(turn=receipt["turn"], context=ctx))
    assert second.is_success, second.text
    second = second.json()
    # The stored step is replayed as it was reviewed: no model is asked to propose it.
    assert second["title"] == "Other" and second["token"] and not log


# ---------------- lasting line ids

def chapter(app, n=1):
    return app.workflow.shelf.view(app.context["book"], n)[0]


def saved(app, lines, n=1):
    edits = []
    for line in lines:
        line = {k: v for k, v in line.items() if k not in ("failed", "check")}
        request = line_request(line)
        edits.append(dict(line, req=request, key=books.line_key(request)))
    app.workflow.shelf.save_lines(app.context["book"], n, edits)
    return chapter(app, n)


def ids(lines):
    return [line[LINE_ID] for line in lines]


def test_line_ids_survive_an_edit_a_new_take_and_a_reload(tmp_path):
    app = make_studio(tmp_path)
    lines = chapter(app)
    original = ids(lines)
    assert len(set(original)) == 4 and all(i.startswith("l") and len(i) <= 12 for i in original)
    lines[1]["text"] = "Is anybody here?"
    edited = saved(app, lines)
    assert ids(edited) == original and edited[1]["key"] != lines[0]["key"]
    take = "studio/cache/new_take.wav"
    shutil.copy(tmp_path / lines[0]["res"]["path"], tmp_path / take)
    edited[1]["res"] = dict(path=take, dur=2, ref_id="r")
    rendered = saved(app, edited)
    assert ids(rendered) == original and rendered[1]["res"]["path"] == take
    reopened = books.Shelf(tmp_path).view(app.context["book"], 1)[0]
    assert ids(reopened) == original


def test_split_keeps_the_first_id_and_join_keeps_the_first(tmp_path):
    app = make_studio(tmp_path)
    lines = chapter(app)
    original = ids(lines)
    head, tail = dict(lines[1], text="Is anyone"), dict(lines[1], text="here? 1")
    split = saved(app, [lines[0], head, tail, *lines[2:]])
    assert ids(split)[:2] == original[:2] and ids(split)[3:] == original[2:]
    assert split[2][LINE_ID] not in original
    joined = saved(app, [split[0], dict(split[1], text="Is anyone here? 1"), *split[3:]])
    assert ids(joined) == original
    added = saved(app, [*joined, dict(text="A new line.", label="NARRATOR", voice="Host")])
    assert ids(added)[:4] == original and added[4][LINE_ID] not in original


def test_an_older_book_gets_ids_without_touching_its_audio(tmp_path):
    app = make_studio(tmp_path)
    shelf, bid = app.workflow.shelf, app.context["book"]
    path = shelf.path(bid, "state", "1.json")
    with open(path, encoding="utf-8") as f:
        state = json.load(f)
    for line in state["lines"]:
        line.pop(LINE_ID, None)
    state.pop("project", None)
    for p in shelf.chapters.store.list():
        shelf.chapters.store.delete(p.id)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    audio = {k: (r["path"], os.stat(tmp_path / r["path"]).st_mtime_ns) for k, r in state["results"].items()}
    lines = books.Shelf(tmp_path).view(bid, 1)[0]
    assert all(line.get(LINE_ID) for line in lines) and len(set(ids(lines))) == 4
    assert all(line["res"] for line in lines)
    assert {k: (r["path"], os.stat(tmp_path / r["path"]).st_mtime_ns) for k, r in books.Shelf(tmp_path).state(bid, 1)["results"].items()} == audio
    # The ids it was given are kept from then on.
    assert ids(books.Shelf(tmp_path).view(bid, 1)[0]) == ids(lines)


def test_the_model_and_the_approval_card_name_lines_by_id(tmp_path):
    app = make_studio(tmp_path)
    line = chapter(app)[1]
    row = reference._row(line, 2, line["res"])
    assert row["line"] == 2 and row["line_id"] == line[LINE_ID]
    change = SimpleNamespace(i=1, chapter=1, before=line)
    subject, = edit_subjects.lines([change])
    assert subject["id"] == "2" and subject["line_id"] == line[LINE_ID]
    assert edit_subjects.voice_position(1, 2, "Nia", 0, .2, line=line)["line_id"] == line[LINE_ID]


PRIVATE = "/Users/someone/Private Audio/take.wav"


def _failing(exc):
    def call(*args):
        raise exc
    return call


@pytest.mark.parametrize("exc", [
    HTTPException(409, f"Cannot open {PRIVATE}"),
    HTTPException(500, f"Worker crashed reading {PRIVATE}"),
    ValueError(f"Bad value in {PRIVATE}"),
    RuntimeError(f"Render failed for {PRIVATE}"),
    OSError(f"No such file: {PRIVATE}"),
    KeyError(PRIVATE),
], ids=lambda exc: type(exc).__name__ + str(getattr(exc, "status_code", "")))
def test_an_approved_action_error_never_puts_private_text_in_the_log_or_the_model_frame(desk, model, exc):
    queue, log = model
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    draft = post(desk, "", context=context(desk), session="new", message="Lower this clip by 3 dB")
    turns = desk.service.turns
    created, kind, action = turns._entries[draft["token"]]
    turns._entries[draft["token"]] = created, kind, replace(action, call=_failing(exc))
    desk.client.post("/api/assistant/confirm", json=dict(token=draft["token"]))
    queue.append(dict(kind="reply", text="Noted."))
    post(desk, "", context=context(desk), session=draft["session"], previous=draft["turn"], message="What happened?")
    seen = [e for e in log[-1][0]["history"] if e.get("outcome") not in (None, "preview")]
    assert seen and seen[-1]["result"]["detail"]
    for text in (json.dumps(desk.service.sessions.events(draft["session"]), ensure_ascii=False),
                 json.dumps(log[-1][0], ensure_ascii=False, default=str)):
        assert "Private Audio" not in text and "someone" not in text
