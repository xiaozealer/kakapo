"""A pending timeline draft is kept as a change log per saved chat: it survives a restart by replay,
rebases onto a compatible saved change, flags the edits that no longer apply, and branches into
alternatives of which only the active one is ever approvable."""
import json
import sqlite3

from kakapo.studio.conversation import draft_log
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_modes import helper
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_conversation import act, stamp
from tests.test_conversation import desk as desk

TEXT = dict(kind="reply", text="Noted.")


def context(desk, **extra):
    return dict(workspace="timeline", project=desk.p.id, clip="c1", **extra)


def post(desk, status=200, **data):
    r = desk.client.post("/api/assistant", json=data)
    assert r.status_code == status, r.text
    return r.json()


def operations(frame):
    return frame["tools"].get("plan", {}).get("operations", {})


def kept(desk):
    """The drafts table as stored on disk."""
    if not desk.service.sessions.path.exists():
        return []
    with sqlite3.connect(desk.service.sessions.path) as db:
        try:
            return db.execute("SELECT session, body FROM drafts").fetchall()
        except sqlite3.OperationalError:
            return []


def restart(desk):
    """The in-memory turns and approvals are gone; only the chat's files remain."""
    desk.service.turns._entries.clear()


def draft_in(desk, queue, *steps, session="new", previous=None, message="Lower it by 3 dB"):
    queue.append(plan(*steps))
    return post(desk, message=message, context=context(desk), session=session,
                previous=previous and previous["turn"])


def reopen(desk, queue, log, key):
    """The next message in the saved chat after a restart. Returns what the model saw of the draft."""
    queue.append(TEXT)
    post(desk, message="Where were we?", context=context(desk), session=key)
    return log[-1][0]


def switch(desk, card, branch, key, status=200):
    r = desk.client.post("/api/assistant/draft/switch",
                         json=dict(context=context(desk), turn=card["turn"], branch=branch, session=key))
    assert r.status_code == status, r.text
    return r.json()


def test_a_draft_survives_a_restart_and_needs_a_fresh_approval(desk, model):
    queue, log = model
    before = stamp(desk)
    card = draft_in(desk, queue, dict(op="timeline_clip", gain_change_db=-3))
    key = card["session"]
    (session, body), = kept(desk)
    assert session == key and json.loads(body)["base"] == before
    restart(desk)
    frame = reopen(desk, queue, log, key)
    shown = frame["draft"]
    assert shown["restored"]["status"] == "as saved" and shown["restored"]["needs_offer"]
    assert shown["pending"] and shown["changes"] == 1 and "draft_switch" in operations(frame)
    # Restore applies nothing, and the old approval died with the old process.
    assert stamp(desk) == before
    act(desk, card, status=409)
    # Offered again: one fresh approval for the same change.
    queue.append(plan(dict(op="draft_switch", branch="main")))
    again = post(desk, message="Offer it again", context=context(desk), session=key)
    assert again["token"] and again["token"] != card["token"] and stamp(desk) == before
    act(desk, again)
    assert desk.store.load(desk.p.id).clip("c1").gain_db == -3
    # An approved draft is not kept.
    assert kept(desk) == []


def test_a_kept_draft_is_restored_only_on_its_own_selection(desk, model):
    queue, log = model
    before = stamp(desk)
    card = draft_in(desk, queue, dict(op="timeline_clip", gain_change_db=-3))
    key = card["session"]
    restart(desk)
    # Reopened on another clip of the same project: reported, never rebuilt or offered there.
    queue.append(TEXT)
    post(desk, message="Where were we?", context=dict(context(desk), clip="c2"), session=key)
    shown = log[-1][0]["draft"]
    assert shown["restored"]["status"] == draft_log.OTHER_SELECTION and not shown["pending"]
    assert shown["restored"]["kept_for"] == dict(clip="c1") and "draft_switch" not in operations(log[-1][0])
    assert stamp(desk) == before and len(kept(desk)) == 1
    # On its own clip it comes back as it was.
    restart(desk)
    frame = reopen(desk, queue, log, key)
    assert frame["draft"]["restored"]["status"] == "as saved" and frame["draft"]["pending"]


def test_a_draft_rebases_onto_a_compatible_saved_change(desk, model):
    queue, log = model
    card = draft_in(desk, queue, dict(op="timeline_clip", gain_change_db=-3))
    restart(desk)
    # Someone mutes a track in the editor while the app is closed.
    p = desk.store.load(desk.p.id)
    next(t for t in p.tracks if t.name == "Theme").mute = True
    desk.store.save(p)
    frame = reopen(desk, queue, log, card["session"])
    assert frame["draft"]["restored"]["status"] == "rebased" and "stale" not in frame["draft"]["restored"]
    queue.append(plan(dict(op="draft_switch", branch="main")))
    act(desk, post(desk, message="Offer it", context=context(desk), session=card["session"]))
    saved = desk.store.load(desk.p.id)
    assert saved.clip("c1").gain_db == -3 and next(t for t in saved.tracks if t.name == "Theme").mute


def test_a_step_that_no_longer_applies_is_stale_and_the_model_sees_which(desk, model):
    queue, log = model
    first = draft_in(desk, queue, dict(op="timeline_clip", gain_change_db=-3))
    both = draft_in(desk, queue, dict(op="timeline_track", track="Theme", mute=True), session=first["session"],
                    previous=first, message="Also mute the Theme track")
    assert both["title"] == "Preview 2 timeline edits"
    restart(desk)
    p = desk.store.load(desk.p.id)
    next(t for t in p.tracks if t.name == "Theme").name = "Score"
    desk.store.save(p)
    before = stamp(desk)
    shown = reopen(desk, queue, log, first["session"])["draft"]
    restored = shown["restored"]
    assert restored["status"] == "stale" and restored["needs_offer"]
    stale, = restored["stale"]
    assert stale["edit"] == 2 and stale["ops"] == ["timeline_track"] and stale["code"] and stale["reason"]
    # The edit that still applies stays pending; nothing was applied.
    assert shown["changes"] == 1 and stamp(desk) == before


def test_a_draft_with_no_edit_left_is_reported_and_nothing_is_pending(desk, model):
    queue, log = model
    card = draft_in(desk, queue, dict(op="timeline_track", track="Theme", mute=True), message="Mute the Theme track")
    restart(desk)
    p = desk.store.load(desk.p.id)
    next(t for t in p.tracks if t.name == "Theme").name = "Score"
    desk.store.save(p)
    frame = reopen(desk, queue, log, card["session"])
    shown = frame["draft"]
    assert shown["pending"] is False and shown["restored"]["status"] == "stale"
    assert not shown["restored"]["needs_offer"] and "draft_switch" not in operations(frame)


def test_media_missing_from_the_cache_marks_the_edit_as_needing_a_render(desk, model):
    queue, log = model
    card = draft_in(desk, queue, dict(op="timeline_clip", gain_change_db=-3))
    key = card["session"]
    (_, body), = kept(desk)
    stored = draft_log.Log.load(body)
    missing = "ab" * 32
    placed = draft_log.batch([dict(op="place", handle=f"draft:{missing}@{missing[:8]}", track="track:t1@00000000")],
                             context(desk, lang="en"))
    recording, _ = desk.service.sessions.bind(key, context(desk))
    recording.keep_draft(draft_log.address_key(stored.address), stored.appended(placed).dump())
    assert draft_log.media(placed) == [missing]
    restart(desk)
    restored = reopen(desk, queue, log, key)["draft"]["restored"]
    stale, = restored["stale"]
    assert restored["status"] == "stale" and stale["edit"] == 2 and stale["code"] == "needs_render"


def test_fork_and_switch_and_only_the_active_alternative_is_approvable(desk, model):
    queue, log = model
    first = draft_in(desk, queue, dict(op="timeline_clip", gain_change_db=-3))
    key = first["session"]
    queue.append(plan(dict(op="draft_fork", name="quieter")))
    forked = post(desk, message="Try a quieter version too", context=context(desk), session=key, previous=first["turn"])
    assert forked["draftBranches"] == [dict(name="main", edits=1, active=False), dict(name="quieter", edits=1, active=True)]
    deeper = draft_in(desk, queue, dict(op="timeline_clip", gain_change_db=-3), session=key, previous=forked,
                      message="Another 3 dB down")
    assert deeper["draftBranches"][1] == dict(name="quieter", edits=2, active=True)
    # The frame before this edit listed both alternatives, the new one active.
    assert [(a["name"], a["active"]) for a in log[-1][0]["draft"]["alternatives"]] == [("main", False), ("quieter", True)]
    # An unknown name is refused and leaves the card's approval alive.
    switch(desk, deeper, "louder", key, status=409)
    assert deeper["token"] in desk.service.turns._entries
    # The panel's selector: back to the first alternative, without the model.
    calls = len(log)
    main = switch(desk, deeper, "main", key)
    assert len(log) == calls and main["token"]
    assert main["draftBranches"] == [dict(name="main", edits=1, active=True), dict(name="quieter", edits=2, active=False)]
    # Every earlier approval is retired: only the active alternative can be applied.
    for old in (first, forked, deeper):
        act(desk, old, status=409)
    act(desk, main)
    assert desk.store.load(desk.p.id).clip("c1").gain_db == -3
    # Applied: nothing is pending to switch any more.
    switch(desk, main, "quieter", key, status=409)


def test_the_model_can_switch_alternatives(desk, model):
    queue, log = model
    first = draft_in(desk, queue, dict(op="timeline_clip", gain_change_db=-3))
    key = first["session"]
    queue.append(plan(dict(op="draft_fork", name="quieter")))
    forked = post(desk, message="Fork it", context=context(desk), session=key, previous=first["turn"])
    deeper = draft_in(desk, queue, dict(op="timeline_clip", gain_change_db=-3), session=key, previous=forked)
    queue.append(plan(dict(op="draft_switch", branch="main")))
    back = post(desk, message="Use the first one", context=context(desk), session=key, previous=deeper["turn"])
    frame = log[-1][0]
    assert {a["name"] for a in frame["draft"]["alternatives"]} == {"main", "quieter"}
    assert back["token"] and [b["active"] for b in back["draftBranches"]] == [True, False]
    # The kept log follows: after a restart the active alternative is main, and quieter is still there.
    restart(desk)
    restored = reopen(desk, queue, log, key)["draft"]["restored"]
    assert restored["branches"] == [dict(name="main", edits=1, active=True), dict(name="quieter", edits=2, active=False)]


def test_private_chats_never_write_drafts(desk, model):
    queue, _ = model
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    card = post(desk, message="Lower it", context=context(desk, direct=True), session="new")
    assert card["token"] and kept(desk) == []


def test_retention_off_writes_nothing(desk, model):
    queue, _ = model
    r = desk.client.post("/api/assistant/sessions/retention", json=dict(days="off"))
    assert r.status_code == 200
    card = draft_in(desk, queue, dict(op="timeline_clip", gain_change_db=-3))
    assert card["token"] and kept(desk) == []


def test_tokens_and_callbacks_are_never_stored(desk, model):
    queue, _ = model
    first = draft_in(desk, queue, dict(op="timeline_clip", gain_change_db=-3))
    queue.append(plan(dict(op="draft_fork", name="b")))
    forked = post(desk, message="Fork", context=context(desk), session=first["session"], previous=first["turn"])
    (_, body), = kept(desk)
    raw = desk.service.sessions.path.read_bytes()
    for card in (first, forked):
        assert card["token"].encode() not in raw and card["turn"] not in body
    data = json.loads(body)
    assert set(data) == {"version", "project", "base", "address", "active", "branches"}
    for batches in data["branches"].values():
        for entry in batches:
            assert set(entry) == {"steps", "ctx"} and set(entry["ctx"]) <= set(draft_log.CONTEXT_KEYS)
    assert "/api/" not in body and "execute" not in body


def test_a_dismissed_draft_is_forgotten(desk, model):
    queue, _ = model
    card = draft_in(desk, queue, dict(op="timeline_clip", gain_change_db=-3))
    assert kept(desk)
    r = desk.client.post("/api/assistant/dismiss", json=dict(context=context(desk), turn=card["turn"]))
    assert r.status_code == 200 and kept(desk) == []


def test_a_log_round_trips_and_rejects_anything_else():
    entry = draft_log.batch([dict(op="timeline_clip", gain_change_db=-3)], dict(clip="c1", lang="en", rangeStart=1))
    assert entry["ctx"] == dict(clip="c1", lang="en")
    log = draft_log.Log.start("p1", "f" * 64, ["project", "p1", "c1", None, None], entry).forked("b")
    assert draft_log.Log.load(log.dump()) == log
    for broken in ("{}", "[]", json.dumps(dict(json.loads(log.dump()), active="zzz")),
                   json.dumps(dict(json.loads(log.dump()), branches={"b": [dict(steps=[], ctx={})]}))):
        try:
            draft_log.Log.load(broken)
        except draft_log.LogError:
            continue
        raise AssertionError(broken)


def test_the_panels_switch_keeps_the_conversations_mode_stages_and_goal(desk, model):
    queue, log = model
    stages = [dict(title="Lower the music", status="in_progress")]
    queue.extend([helper("set_goal", objective="Balance the levels."), helper("todo", items=stages)])
    queue.append(plan(dict(op="timeline_clip", gain_change_db=-3)))
    first = post(desk, message="Lower it by 3 dB", context=context(desk), session="new", mode="interactive")
    assert first["goal"]["objective"] == "Balance the levels."
    key = first["session"]
    queue.append(plan(dict(op="draft_fork", name="quieter")))
    forked = post(desk, message="Try a quieter one", context=context(desk), session=key, previous=first["turn"],
                  mode="interactive")
    main = switch(desk, forked, "main", key)
    state = desk.service.turns._entries[main["turn"]][2].state
    assert state["mode"] == "interactive" and state["stages"] == stages
    assert state["goal"]["objective"] == "Balance the levels."
    # The next turn continues the same conversation.
    queue.append(TEXT)
    post(desk, message="Where are we?", context=context(desk), session=key, previous=main["turn"], mode="interactive")
    frame = log[-1][0]
    assert frame["goal"]["objective"] == "Balance the levels." and frame["stages"] == stages
