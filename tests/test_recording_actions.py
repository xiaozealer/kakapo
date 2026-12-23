"""Use the real executor against disposable fixture plugins and local test tones."""

import pytest

from kakapo.ops import bindings
from kakapo.project.store import LOCKED
from kakapo.studio.conversation import reference
from kakapo.studio.conversation.director import Director
from tests.test_action_registry import actions, post
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import rows
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book


def propose(desk, ctx, op, status=200, **args):
    return post(desk, "preview", ctx, status, steps=[dict(op=op, **args)])


@pytest.fixture
def speech(desk, sfx):
    clip = desk.p.clip("c1")
    clip.kind, clip.payload, clip.trim = "speech", {"text": "Night falls softly.", "lang": "en"}, {}
    desk.store.save(desk.p)
    return dict(workspace="timeline", project=desk.p.id, clip=clip.id)


@pytest.mark.parametrize(
    "op,args",
    [
        ("regenerate_speech", {}),
        ("edit_clip_phrase", {"phrase": "softly", "replacement": "quickly"}),
        ("edit_clip_phrase", {"phrase": "Night", "delivery": "strong and clear"}),
    ],
)
def test_project_take_is_a_local_preview_not_a_new_clip(desk, speech, op, args):
    before = stamp(desk)
    card = propose(desk, speech, op, **args)
    assert card.get("token") and not desk.service.workflow.plans.jobs, card
    preview = act(desk, card)
    assert preview.get("token") and preview["audio"] and stamp(desk) == before
    assert preview["auditionRequired"] == len(preview["audio"])
    selected = preview["audio"][-1]
    assert selected["url"].startswith("/api/artifacts/") and selected["label"] == "New take"
    saved = act(desk, preview)
    p = desk.store.load(desk.p.id)
    c = p.clip("c1")
    assert p.clips.keys() == desk.p.clips.keys() and c.take != desk.p.clip("c1").take
    assert desk.p.clip("c1").take in c.takes and p.clip("c2") == desk.p.clip("c2")
    if "replacement" in args:
        assert bindings.take_words(c) == "Night falls quickly."
    act(desk, saved, undo=True)
    assert stamp(desk) == before


def selected_text(desk, context):
    facts = reference.timeline(desk.store.load(desk.p.id), context, desk.store)
    return next(c.get("text") for c in facts["clips"] if c["selected"])


def test_selection_describes_the_active_take_even_after_switching(desk, speech):
    assert selected_text(desk, speech) == "Night falls softly."
    card = propose(desk, speech, "edit_clip_phrase", phrase="softly", replacement="quickly")
    act(desk, act(desk, card))
    assert selected_text(desk, speech) == "Night falls quickly."
    assert not selected_text(desk, dict(speech, rangeStart=.25, rangeEnd=.5))
    desk.store.choose_take(desk.p.id, "c1", 0)
    assert selected_text(desk, speech) == "Night falls softly."
    desk.store.choose_take(desk.p.id, "c1", 1)
    assert selected_text(desk, speech) == "Night falls quickly."
    trimmed = desk.store.load(desk.p.id)
    trimmed.clip("c1").trim["start_s"] = .25
    desk.store.save(trimmed)
    assert not selected_text(desk, speech)


def test_switching_takes_during_a_phrase_request_invalidates_the_read(desk, speech, model, monkeypatch):
    queue, log = model
    queue.extend([plan(dict(op="edit_clip_phrase", phrase="softly", replacement="abruptly")), KEEP])
    other = desk.p.clip("c2").take
    desk.store.add_take(desk.p.id, "c1", other, choose=False)
    turn = Director.assistant_turn

    def switch(self, frame, schema):
        result = turn(self, frame, schema)
        if len(log) == 1:
            desk.store.choose_take(desk.p.id, "c1", 1)
        return result

    monkeypatch.setattr(Director, "assistant_turn", switch)
    answer = ask(desk, "Propose a better adverb.")
    assert not answer.get("token") and not desk.service.workflow.plans.jobs
    assert desk.store.load(desk.p.id).clip("c1").take == other


@pytest.mark.parametrize("rendered", [False, True])
def test_switching_takes_invalidates_phrase_approvals(desk, speech, rendered):
    desk.store.add_take(desk.p.id, "c1", desk.p.clip("c2").take, choose=False)
    proposal = propose(desk, speech, "edit_clip_phrase", phrase="softly", replacement="quickly")
    approval = act(desk, proposal) if rendered else proposal
    desk.store.choose_take(desk.p.id, "c1", 1)
    current = stamp(desk)
    act(desk, approval, status=409)
    assert stamp(desk) == current


def test_proposed_spoken_words_are_visible_before_both_approvals(desk, speech, model):
    queue, log = model
    before = stamp(desk)
    queue.extend([plan(dict(op="edit_clip_phrase", phrase="softly", replacement="abruptly")), KEEP])
    proposal = ask(desk, "Use a more dramatic adverb in this recording.")
    assert proposal.get("token") and stamp(desk) == before, proposal
    assert "abruptly" in str(proposal["details"]) and not desk.service.workflow.plans.jobs
    compare = act(desk, proposal)
    assert "abruptly" in str(compare["details"]) and stamp(desk) == before
    assert compare["auditionRequired"] == len(compare["audio"]) > 0
    result = act(desk, compare)
    assert selected_text(desk, speech) == "Night falls abruptly."
    queue.extend([KEEP])
    ask(desk, "What do we have now?")
    selected, = [c for c in log[-1][0]["reference"]["clips"] if c["selected"]]
    assert selected["text"] == "Night falls abruptly."
    act(desk, result, undo=True)
    assert stamp(desk) == before and selected_text(desk, speech) == "Night falls softly."


def test_recorded_line_phrase_hands_off_a_draft_without_changing_the_manuscript(desk, studio, model):
    queue, _ = model
    original = rows(studio)
    queue.extend([plan(dict(op="edit_line_phrase", phrase="anyone", replacement="somebody")), KEEP])
    card = book(desk, studio, "把这句录音里的称呼改得更口语化。", lang="zh")
    assert card.get("command") == "line_phrase_handoff" and not card.get("token"), card
    assert card["commandArgs"]["edit"] == dict(start=3, end=9, kind="replace", text="somebody")
    assert rows(studio) == original and not studio.workflow.plans.jobs


@pytest.mark.parametrize("message, replacement", [
    ('Change “softly” to “gently”.', "gently"),
    ('Make “softly” more vivid.', "swiftly"),
    ('Try another adverb in “Interview”.', "slowly"),
])
def test_draft_shows_the_replacement_and_needs_approval(desk, speech, model, message, replacement):
    queue, _ = model
    before = stamp(desk)
    queue.extend([plan(dict(op="edit_clip_phrase", phrase="softly", replacement=replacement)), KEEP])
    answer = ask(desk, message)
    assert answer.get("token") and stamp(desk) == before
    assert f"softly → {replacement}" in answer["details"]


@pytest.mark.parametrize("phrase", ["nowhere", "night"])
def test_ambiguous_or_missing_recording_anchor_never_starts_a_worker(desk, speech, model, phrase):
    queue, _ = model
    c = desk.p.clip("c1")
    c.payload["text"] = "night after night"
    desk.store.save(desk.p)
    before = stamp(desk)
    queue.extend([plan(dict(op="edit_clip_phrase", phrase=phrase, replacement="morning")), KEEP])
    card = ask(desk, "Give it a brighter opening.")
    assert not card.get("token") and not desk.service.workflow.plans.jobs and stamp(desk) == before


def test_starter_actions_use_host_scoped_plugin_bindings(desk, sfx):
    ctx = dict(workspace="timeline", project=desk.p.id, clip="c1")
    specs = actions(desk, ctx)
    assert "enhance/1" in specs and "separate/1" in specs
    for op in ("enhance/1", "separate/1"):
        assert propose(desk, ctx, op).get("token")


def test_reject_ambiguous_words_and_unauthorized_voices(desk, speech):
    clip = desk.p.clip("c1")
    clip.payload.update(text="Night night night.", voice={"refs": [{"audio": "/tmp/unknown"}]})
    desk.store.save(desk.p)
    propose(desk, speech, "regenerate_speech", 409)
    propose(desk, speech, "edit_clip_phrase", 409, phrase="night", replacement="dark")
    propose(desk, speech, "edit_clip_phrase", 409, phrase="Night", replacement="dark", remove=True)
    propose(desk, speech, "edit_clip_phrase", 422, phrase="Night", start=0, replacement="dark")
    clip.extra[LOCKED] = True
    desk.store.save(desk.p)
    assert "regenerate_speech" not in actions(desk, speech)


@pytest.mark.parametrize(
    "fields", [dict(delivery="very warm"), dict(rate=1.25), dict(replacement="有人"), dict(semitones=-5)]
)
def test_selected_chapter_phrase_compiles_and_only_prefills_the_matching_editor(desk, studio, fields):
    original = rows(studio)
    result = propose(desk, studio.context, "edit_line_phrase", phrase="anyone", **fields)
    assert result["command"] == "line_phrase_handoff"
    args = result["commandArgs"]
    assert args["line"] == 2 and args["text"] == original[1]["text"]
    assert args["lineId"] == original[1]["id"] and args["takeKey"] == original[1]["key"]
    assert args["edit"]["start"] == 3 and args["edit"]["end"] == 9
    assert not result.get("token") and original == rows(studio)


@pytest.mark.parametrize("message", ["", "Give this script a first reading.", "Use the last revision of this script.", "按已有台词录第一版。"])
def test_first_take_on_an_unfinished_clip_preserves_the_pending_original(desk, speech, message):
    _, clip = desk.store.add_clip(
        desk.p.id, "t1", [], kind="speech", payload={"text": "Hi.", "lang": "en"}, status="pending", start_s=6
    )
    ctx = dict(speech, clip=clip.id)
    before = stamp(desk)
    card = post(desk, "preview", ctx, message=message, steps=[dict(op="regenerate_speech")])
    preview = act(desk, card)
    assert stamp(desk) == before and preview["audio"]
    saved = act(desk, preview)
    assert desk.store.load(desk.p.id).clip(clip.id).take
    act(desk, saved, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("field", ["trim", "script", "other", "reference", "old_take"])
def test_take_binding_cannot_overwrite_the_edit_settings_or_neighbours(desk, speech, monkeypatch, field):
    from kakapo.studio.conversation import tasks

    before = stamp(desk)
    render = tasks._render

    def altered(*args):
        draft, touched, media = render(*args)
        if field == "trim":
            draft.clip("c1").trim["start_s"] = .25
        elif field == "script":
            draft.clip("c1").payload["text"] = "Different script"
        elif field == "other":
            draft.clip("c2").payload["text"] = "Modified"
        elif field == "reference":
            draft.reference = {"name": "Different source"}
        else:
            clip = draft.clip("c1")
            clip.takes, clip.chosen = [clip.take], 0
        return draft, touched, media

    monkeypatch.setattr(tasks, "_render", altered)
    card = propose(desk, speech, "regenerate_speech")
    result = act(desk, card, status=409)
    assert "isolate" in result["detail"]
    assert stamp(desk) == before
