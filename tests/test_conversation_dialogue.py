"""Conversation is open-ended. Only a grounded, revision-bound tool can issue an approval."""

import json
from collections import deque
from threading import Event
from types import SimpleNamespace

import pytest

from kakapo import llm
from kakapo.studio import chapter_strip
from kakapo.studio.conversation import agent, harness
from kakapo.studio.conversation.director import Director
from tests.test_assistant_book_crowd import _project
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import rows
from tests.test_assistant_books import studio as studio
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_projects_api import wav_bytes

_available = Director.available


@pytest.fixture
def local(desk, monkeypatch):
    log, replies = [], deque()

    def complete(self, prompt, schema, *, max_tokens):
        self.calls += 1
        self.produced = True
        key = next(iter(schema["properties"]))
        log.append((key, prompt))
        assert replies, (key, prompt[:80])
        value = replies.popleft()
        if isinstance(value, Exception):
            raise value
        if isinstance(value, bytes):
            return value.decode(), {}
        if not isinstance(value, dict):
            value = {key: value}
        return json.dumps(value, ensure_ascii=False), {}

    monkeypatch.setattr(Director, "available", property(lambda self: True))
    monkeypatch.setattr(Director, "complete", complete)
    return replies, log


def book(desk, studio, message, previous=None, *, status=200, **kwargs):
    ctx = dict(studio.context, enhance="auto", playheadLine=1)
    ctx.update(kwargs)
    response = desk.client.post("/api/assistant", json=dict(
        message=message, context=ctx, previous=previous and previous["turn"]))
    assert response.status_code == status, response.text
    return response.json()


def test_open_conversation_is_not_an_operation_and_never_parses_a_reply_as_one(desk, studio, local):
    queue, log = local
    original = rows(studio)
    queue.extend(["reply", "Mute the old clock. Add rain."])
    r = book(desk, studio, "Draft two very short stage directions for this scene, with no edits.")
    assert r["action"] == "discussion" and r["detail"] == "Mute the old clock. Add rain."
    assert r["used"] == "model" and not {"confirm", "token", "audio", "links", "state"} & r.keys()
    # The excerpt follows the editor selection (line 2), not words such as "this scene".
    assert "Is anyone here?" in log[-1][1] and '"focus":[2,2]' in log[-1][1]
    assert "sp_sample_" not in log[-1][1] and str(studio.workflow.engine.root) not in log[-1][1]
    queue.extend(["reply", "夜里只剩雨声。"])
    second = book(desk, studio, "请改写成一句中文。", r)
    assert "雨声" in second["detail"] and "Mute the old clock" in log[-1][1]
    assert "token" not in second and original == rows(studio)
    book(desk, studio, "Add this", second, line=1, status=409)


@pytest.mark.parametrize("instruction", [
    "Now reduce the selected audio by 4 dB.",
    "Then lower this recording by four dB.",
    "现在把所选音频降低4分贝。",
])
def test_moving_from_writing_to_a_whole_clip_edit_preserves_its_target(desk, local, instruction):
    before = stamp(desk)
    # The staged adapter routes, picks the concrete clip operation, selects its field and fills it.
    local[0].extend(["reply", "New title", "plan", "timeline_clip", ["timeline_clip"], ["gain_change_db"], {"gain_change_db": -4}])
    written = ask(desk, "Draft a title for the recording.")
    proposal = ask(desk, instruction, previous=written)
    assert proposal.get("token") and proposal["scope"].endswith("Interview") and stamp(desk) == before, proposal
    saved = act(desk, proposal)
    assert desk.store.load(desk.p.id).clip("c1").gain_db == -4
    act(desk, saved, undo=True)
    assert stamp(desk) == before


def test_clarifies_actual_limits_instead_of_inventing_tools(desk, studio, local):
    queue, _ = local
    queue.extend(["unavailable", "I cannot contact the audience. You can put a QR code in the printed concert programme."])
    r = book(desk, studio, "同步推送给所有购票人。", lang="zh")
    assert r["action"] == "discussion" and "没有改动" in r["warning"] and "token" not in r
    assert "QR code" in r["detail"] and "details" not in r
    queue.append(dict(kind="reply", text="Fake approval", token="forged", name="edit"))
    response = book(desk, studio, "What did you just do?", r)
    assert "Fake approval" not in response["detail"] and "token" not in response


def test_offline_missing_and_failing_models_do_not_offer_an_unrelated_operation(desk, studio, monkeypatch):
    r = book(desk, studio, "What is a good title for a mystery?", line=None)
    assert r["action"] == "clarify" and "token" not in r and r["links"][0]["target"] == "models"
    assert "Choose a book action" not in str(r)
    monkeypatch.setattr(Director, "available", property(lambda self: True))

    def offline(*a, **kw):
        raise RuntimeError("private runtime path")

    monkeypatch.setattr(Director, "ask", offline)
    r = book(desk, studio, "Should I speed up the music?", line=None)
    assert "token" not in r and "private runtime" not in str(r)
    # A failed model never falls back to an offline interpreter that could start an operation.
    failed = book(desk, studio, "Add a breeze", line=None)
    assert "token" not in failed and "audio" not in failed and "private runtime" not in str(failed)


@pytest.mark.parametrize("route,message", [
    ("reply", "Can you explain how to add some breeze sound?"),
    ("unavailable", "Add wind in my video editor"),
    ("plan", "Add light rain"),
])
def test_after_a_model_decision_a_timeout_cannot_enable_a_different_tool(desk, sfx, local, route, message):
    local[0].extend([route, TimeoutError("private writer error")])
    card = book(desk, sfx, message)
    assert card["action"] == "clarify" and "token" not in card and "audio" not in card
    assert "private writer" not in str(card) and not sfx.workflow.plans.jobs


def test_discussion_cannot_apply_but_can_refine_a_pending_layer(desk, studio, local):
    queue, log = local
    before = rows(studio)
    queue.extend(["plan", "sound", dict(source="wind", role="ambience", description="Breeze")])
    first = book(desk, studio, "Add some breeze sound", line=None)
    assert "lines 1–4" in first["detail"] and len(first["audio"]) == 3
    queue.extend(["reply", "It might. Keep the wind low behind the question."])
    advice = book(desk, studio, "Would this mask the narrator?", first, line=None, playheadLine=4)
    assert "token" not in advice and "Layer gain" in first["detail"]
    assert advice["checked"] == [first["details"][2]] and "mix_check" not in first
    route = json.loads(log[-2][1].splitlines()[-1])
    assert route["draft"]["action"] == first["action"]
    assert "mix_check" not in log[-2][1] and first["details"][2] not in log[-2][1]
    assert first["details"][2] in log[-1][1] and '"intelligibility":"requires listening"' in log[-1][1]
    assert any(term in first["details"][2] for term in ("speech band", "overlap", "Check the mix"))
    act(desk, first, status=409)
    queue.extend(["plan", "level", {"delta_db": -3.}])
    revised = book(desk, studio, "再轻一点", advice, line=None, playheadLine=4)
    assert "lines 1–4" in revised["detail"]
    route = json.loads(log[-3][1].splitlines()[-1])
    assert route["user"] == "再轻一点" and advice["detail"] not in log[-3][1]
    assert not chapter_strip.shown(_project(studio))
    saved = act(desk, revised)
    assert len(chapter_strip.shown(_project(studio))) == 1
    act(desk, saved, undo=True)
    assert not chapter_strip.shown(_project(studio)) and before == rows(studio)


def test_suggestion_isolated_from_unrelated_text_and_translated_locally(desk, sfx, local):
    queue, log = local
    queue.extend(["reply", "1. Wind in a chimney\n2. 一只木桶在远处滚动"])
    reply = book(desk, sfx, "Give me two sound ideas.", line=None, playheadLine=3)
    assert "2. 一只木桶" in reply["detail"] and "token" not in reply
    queue.extend(["plan", "sound", dict(source="generate", role="effects", description="Distant rolling wooden barrel", focus="suggestion")])
    result = book(desk, sfx, "第二种，给我试听。", reply, line=None)
    assert "line 3" in result["detail"] and result["details"][1] == "Distant rolling wooden barrel"
    # The model, not the app, resolves the arbitrary choice from history.
    assert "木桶" in log[-1][1] and "chimney" in log[-1][1] and "第二种" in log[-1][1]
    assert "orchard" not in log[-1][1] and "token" in result and not sfx.workflow.plans.jobs
    rendered = act(desk, result)
    assert len(rendered["audio"]) == 3 and len(sfx.workflow.plans.jobs) == 1
    assert not chapter_strip.shown(_project(sfx))
    queue.extend(["reply", "Try lowering the sound before the next line of dialogue."])
    discussion = book(desk, sfx, "How would you refine this?", rendered, line=None)
    assert "token" not in discussion and "wooden barrel" in log[-1][1]


@pytest.mark.parametrize("source,role,brief,message", [
    ("river", "effects", "A single splash close to the left bank", "Bring in that brief splash"),
    ("generate", "ambience", "Distant indistinct crowd in a glass atrium", "Add some people talking in the background"),
])
def test_a_specific_proposal_is_not_replaced_with_a_generic_texture(desk, sfx, local, source, role, brief, message):
    local[0].extend(["plan", "sound", dict(source=source, role=role, description=brief)])
    card = book(desk, sfx, message, line=None)
    assert card["confirm"] == "Render preview" and card["details"][1] == brief
    assert "audio" not in card and not sfx.workflow.plans.jobs and not chapter_strip.shown(_project(sfx))


def test_a_proposed_story_cue_keeps_the_model_description_and_gains_no_authority(desk, sfx, local):
    """The model's description, a character's name included, is its choice; it is only ever sound-model input."""
    queue, log = local
    description = "A distant metal clink as Nia turns around"
    queue.extend(["reply", "A distant metal clink as Nia turns around, or paper rustling.", "plan", "sound",
                  dict(source="generate", role="effects", description=description, focus="suggestion")])
    written = book(desk, sfx, "Suggest a few cues.", line=None, playheadLine=2)
    card = book(desk, sfx, "Let's hear the first one.", written, line=None, playheadLine=3)
    assert card["confirm"] == "Render preview" and card["details"][1] == description and "line 2" in card["detail"]
    assert "audio" not in card  # still a proposal: nothing renders before the user approves
    assert not sfx.workflow.plans.jobs and not chapter_strip.shown(_project(sfx))


@pytest.mark.parametrize("translation", ["Soft rubber soles on wet gravel", "Nia at a door", "不要", "Gravel {path}"])
def test_renderer_language_fallback_has_no_tools_and_rechecks_acoustic_data(desk, sfx, local, monkeypatch, translation):
    def supports(op, needs, ready, project):
        assert op == "sfx/1" and project.id == _project(sfx).id
        return needs == ["lang:en"]

    monkeypatch.setattr(sfx.workflow.plans, "local_choice", supports)
    queue, log = local
    queue.extend(["plan", "sound", dict(source="generate", role="effects", description="橡胶鞋踩在潮湿的碎石上"), translation])
    result = book(desk, sfx, "我想在这里听见脚步声。")
    assert "橡胶鞋" in log[-1][1] and "脚步声" not in log[-1][1] and "orchard" not in log[-1][1]
    if translation in ("Soft rubber soles on wet gravel", "Nia at a door"):
        assert result["confirm"] == "Render preview" and result["details"][1] == translation
    else:
        assert result["action"] == "clarify" and "token" not in result
    assert not sfx.workflow.plans.jobs and not chapter_strip.shown(_project(sfx))


def test_real_long_audition_is_a_single_looped_take_and_undo_keeps_dialogue(desk, sfx, local):
    queue, _ = local
    p, store = desk.p, desk.store
    source = store.artifacts.put_bytes(wav_bytes(37, sr=24000, freq=340), "wav")
    p, c = store.attach_media(p.id, "Long interview.wav", source)
    p.track(c.track).kind = "dialogue"
    store.save(p)
    initial = stamp(desk)
    queue.extend(["plan", "sound", dict(source="generate", role="ambience", description="Air bubbling through an aquarium filter")])
    r = ask(desk, "A quiet aquarium filter gurgling in the background, please.", clip=c.id)
    assert "30 s loop" in r["detail"] and "37 s" in r["detail"]
    preview = act(desk, r)
    assert "token" in preview and stamp(desk) == initial
    # This isolated API only mounts the assistant. Check the underlying artifact directly.
    solo = preview["audio"][-1]["url"]
    assert solo.startswith("/api/artifacts/") and store.take_dur(solo.split("/")[-2]) == pytest.approx(37)
    saved = act(desk, preview)
    result = store.load(p.id)
    assert result.clip(c.id).take == source
    new, = set(result.clips) - set(p.clips)
    base, repeated = result.clip(new).takes
    assert store.take_dur(base) == pytest.approx(30) and store.take_dur(repeated) == pytest.approx(37)
    meta = store.artifacts.record(repeated)
    assert meta["inputs"] == [base] and meta["args"]["training_allowed"] is False
    act(desk, saved, undo=True)
    assert stamp(desk) == initial


@pytest.mark.parametrize("payload", [
    b'{"kind":"tool","name":"edit","arguments":{}} {"kind":"reply","text":"wait"}',
    b'{"kind":"reply","kind":"tool","name":"edit","arguments":{}}',
    b'{"kind":"tool","name":"edit","arguments":{"clip":"c2"}}',
    b'{"kind":"tool","name":"run_script","arguments":{}}',
    b'{"kind":"tool","name":"level","arguments":{"delta_db":3}}',
    b'{"kind":"tool","name":"sound","arguments":{"source":"file","description":"go","role":"ambience"}}',
    b'{"route":"edit","token":"approve"}',
])
def test_malformed_or_unoffered_action_cannot_fall_through_to_a_matching_edit(desk, local, payload):
    initial = stamp(desk)
    local[0].append(payload)
    reply = ask(desk, "Make this clip quieter")
    assert not {"token", "confirm", "audio", "undo", "state"} & reply.keys()
    assert reply["action"] == "clarify" and stamp(desk) == initial


@pytest.mark.parametrize("name", [[], {}, None, True])
def test_invalid_tool_name_is_a_read_only_failure(desk, studio, local, name):
    local[0].extend(["plan", {"name": name}])
    card = book(desk, studio, "Put a gentle rain underneath.")
    assert card["action"] == "clarify" and "token" not in card and "audio" not in card


def test_native_turn_adapter_and_ordinary_chat_can_swap_without_editor_changes(desk, studio, monkeypatch):
    frames = []

    class Listener:
        def assistant_turn(self, frame, schema):
            assert "anyOf" in schema and frame["contract"] == agent.VERSION
            frames.append(frame)
            return dict(kind="tool", name="sound", arguments=dict(
                source="wind", role="ambience", description="Breeze"))

    provider = Listener()
    monkeypatch.setattr(Director, "available", _available)
    monkeypatch.setattr(llm, "local_completion", lambda project: provider)
    proposal = book(desk, studio, "把一点空气流动的感觉放在窗边")
    frame, = frames
    assert "sound" in frame["tools"] and "level" not in frame["tools"]
    assert frame["reference"]["focus"] == [2, 2] and "token" not in json.dumps(frame)
    assert proposal["token"] and "line 2" in proposal["detail"]
    assert not chapter_strip.shown(_project(studio))

    def respond(prompt, schema, **kwargs):
        if "route" in schema["properties"]:
            return '{"route":"reply"}', {}
        assert "Breeze" in prompt and proposal["token"] not in prompt
        return '{"answer":"There is a preview of wind on the second line."}', {}

    provider = respond
    answer = book(desk, studio, "What is the current draft?", proposal)
    assert "wind" in answer["detail"] and "token" not in answer
    act(desk, proposal, status=409)
    assert not chapter_strip.shown(_project(studio))


def test_inflight_status_does_not_expose_private_conversation_or_implementation(desk):
    finish = Event()
    turns = desk.service.turns
    state = dict(dialogue=[dict(user="Private writing draft", assistant="A quiet ending")])
    offer = turns.present(dict(workspace="studio"), dict(confirm="Preview", state=state,
                          render=lambda cancel: (finish.wait(3), dict(title="Done", detail="Not saved"))[1]), scope="Studio")
    waiting = turns.start(offer["token"])
    try:
        assert waiting["job"] and "dialogue" not in waiting and "Private writing" not in str(waiting)
    finally:
        finish.set()


def test_provider_is_local_and_pinned_for_the_entire_turn(monkeypatch):
    identity = ["primary"]
    calls = []

    class Native:
        def assistant_turn(self, frame, schema):
            calls.append(frame)
            identity[0] = "secondary"
            return dict(kind="tool", name="edit", arguments={})

    monkeypatch.setattr(llm, "local_completion", lambda _: Native())
    monkeypatch.setattr(llm, "selection_identity", lambda: identity[0])
    d = Director()
    with pytest.raises(ValueError, match="changed"):
        agent.decide(d, agent.Interface({}, {}), {"user": "help"})
    assert len(calls) == 1 and not d.produced


def test_resume_audition_requires_explicit_return_and_separate_approval(desk, studio, local):
    queue, log = local
    before = rows(studio)
    ctx = dict(studio.context, enhance="auto", playheadLine=1)
    queue.extend(["plan", "sound", dict(source="wind", role="ambience", description="An airy breeze")])
    draft = book(desk, studio, "Give it some air")

    def resume(card, status=200, **extra):
        r = desk.client.post("/api/assistant/resume", json=dict(context={**ctx, **extra}, turn=card["turn"]))
        assert r.status_code == status
        return r.json()

    resume(draft, 409)
    queue.extend(["reply", "It can support the first question.", "reply", "Try listening with headphones."])
    a = book(desk, studio, "How would this affect the performance?", draft)
    assert a["resume"] == "preview" and "token" not in a
    act(desk, draft, status=409)
    b = book(desk, studio, "Any audition tips?", a)
    assert "resume" in b and "token" not in b
    assert draft["token"] not in str(log)
    resume(a, 409)
    resume(b, 409, dirty=True)
    resume(b, 409, line=1)
    resumed = resume(b, playheadLine=3)
    assert resumed["token"] != draft["token"] and resumed["audio"] == draft["audio"]
    assert resumed["detail"] == draft["detail"]
    resume(b, 409)
    assert not chapter_strip.shown(_project(studio)) and rows(studio) == before
    applied = act(desk, resumed)
    queue.extend(["reply", "There is a single breeze layer."])
    about = book(desk, studio, "What did we add?", applied)
    assert about["resume"] == "undo" and "undo" not in about
    receipt = resume(about)
    assert "refresh" not in receipt and receipt["undo"] == applied["undo"]
    assert len(chapter_strip.shown(_project(studio))) == 1
    act(desk, receipt, undo=True)
    act(desk, applied, undo=True, status=409)
    assert not chapter_strip.shown(_project(studio)) and rows(studio) == before


def test_rejected_followup_preserves_the_audition_but_rotates_approval(desk, studio, local):
    queue, _ = local
    queue.extend(["plan", "sound", dict(source="room", role="ambience", description="Quiet room"),
                  {"kind": "tool", "name": "apply", "arguments": {}}])
    draft = book(desk, studio, "Try a quiet room.")
    invalid = book(desk, studio, "Can we try another idea?", draft)
    assert invalid["action"] == "clarify" and invalid["resume"] == "preview" and "token" not in invalid
    act(desk, draft, status=409)
    ctx = dict(studio.context, enhance="auto", playheadLine=1)
    r = desk.client.post("/api/assistant/resume", json=dict(context=ctx, turn=invalid["turn"]))
    assert r.status_code == 200 and r.json()["audio"] == draft["audio"] and r.json()["token"] != draft["token"]
    assert not chapter_strip.shown(_project(studio))


def test_new_preview_permanently_supersedes_suspended_approval(desk, studio, local):
    queue, _ = local
    queue.extend(["plan", "sound", dict(source="room", role="ambience", description="Room tone"),
                  "reply", "Listen for soft sounds.", "plan", "level", {"delta_db": 2}])
    first = book(desk, studio, "Give it some air")
    chat = book(desk, studio, "What should I listen for?", first)
    next_draft = book(desk, studio, "More please", chat)
    assert next_draft["token"] and "resume" not in next_draft
    ctx = dict(studio.context, enhance="auto", playheadLine=1)
    r = desk.client.post("/api/assistant/resume", json=dict(context=ctx, turn=chat["turn"]))
    assert r.status_code == 409
    act(desk, first, status=409)
    assert not chapter_strip.shown(_project(studio))


@pytest.mark.parametrize("scenario, expected", [
    ("range", "A voice inside"),
    ("trimmed", "First A voice inside Next"),
    ("stale", None),
    ("unaligned", None),
    ("bad_times", None),
])
def test_only_current_complete_transcript_rows_in_the_audible_selection(desk, local, scenario, expected):
    project = desk.store.load(desk.p.id)
    clip = project.clip("c1")  # saved trim 0.6–4.7 s
    transcript = dict(take=clip.take, text="An unaligned transcript", segments=[
        dict(start=.1, end=.5, text="Outside"),
        dict(start=.65, end=1.24, text="First"),
        dict(start=1.25, end=1.75, text="A voice inside"),
        dict(start=2., end=3., text="Next"),
        dict(start=4.5, end=4.95, text="Partial"),
    ])
    if scenario == "stale":
        transcript["take"] = "old"
    if scenario == "unaligned":
        transcript.pop("segments")
    if scenario == "bad_times":
        transcript["segments"][2]["end"] = 20.
    clip.checks["transcript"] = transcript
    desk.store.save(project)
    options = {} if scenario == "trimmed" else dict(rangeStart=.6, rangeEnd=1.2, direct=True)
    queue, log = local
    queue.extend(["reply", "Here is my reading."])
    answer = ask(desk, "What was said here?", **options)
    frame = json.loads(log[-1][1].splitlines()[-1])
    selected, = [c for c in frame["reference"]["clips"] if c["selected"]]
    assert selected.get("text") == expected
    assert "An unaligned" not in str(log) and "token" not in answer


@pytest.mark.parametrize("first", [[], ["plan", "lookup", {"source": "voices"}]])
def test_composite_inventory_rereads_a_source_and_reports_the_repeat_unchanged(desk, studio, local, first):
    queue, log = local
    desk.service.models = lambda: {"llm": {"options": [{"label": "Reader"}]}}
    queue.extend([*first, "plan", "lookup", {"source": "voices_and_models"}, "plan", "lookup", {"source": "models"},
                  "reply", "I found two voice presets and one model."])
    card = book(desk, studio, "Which voices and models are installed?")
    assert "token" not in card and card["checked"] == ["Voices (2) · Guest, Host", "Models (1) · Reader"]
    frame = json.loads(log[-1][1].splitlines()[-1])
    # Every read runs. A repeat whose result the model already saw comes back compactly.
    expected = [{"source": "voices"}, *([{"source": "voices"}] if first else []), {"source": "models"}, {"source": "models"}]
    assert [o["query"] for o in frame["observations"]] == expected
    assert [bool(o.get("unchanged")) for o in frame["observations"]] == [False, *([True] if first else []), False, True]
    assert all("local_names" not in o for o in frame["observations"] if o.get("unchanged"))
    if first:
        assert any('"already_checked":[{"source":"voices"}]' in p for key, p in log if key == "source")


def test_inventory_is_read_only_and_the_writer_only_sees_display_names(desk, local):
    queue, log = local
    def plugin(name, *, remote=False, network="none"):
        return SimpleNamespace(id=name, name=name, remote=remote, variant=SimpleNamespace(network=network),
                               manifest=SimpleNamespace(catalogue={}))

    registered = [plugin("Cloud", remote=True), plugin("Web", network="run"), plugin("Local Narrator"), plugin("Absent")]
    desk.service.workflow.plans.registry.plugins = lambda: registered
    desk.service.workflow.plans.ready = lambda: {"Cloud", "Web", "Local Narrator"}
    desk.service.models = lambda: {
        "llm": {"current": "/local/secret", "options": [{"id": "/private/name", "label": "Page Reader"}]},
        "speech": {"current": "Local Narrator", "options": [
            {"label": "/private/folder"}, {"label": "Outdoor", "available": False},
            {"label": "Cloud", "available": True}]},
    }
    queue.extend(["plan", "lookup", {"source": "models"}, "reply", "I can see Page Reader and Local Narrator."])
    answer = ask(desk, "What's already on this computer?", clip=None)
    assert "Page Reader" in answer["detail"] and answer["links"][0]["target"] == "models"
    assert answer["checked"] == ["Models (2) · Local Narrator, Page Reader"]
    assert all(name not in log[-1][1] for name in ("Cloud", "Web", "Absent"))
    assert "Page Reader" in log[-1][1] and "Local Narrator" in log[-1][1]
    assert "Outdoor" not in log[-1][1] and "/private" not in log[-1][1] and "/local" not in log[-1][1]
    assert "token" not in answer
    queue.extend(["plan", "lookup", {"source": "voices"}, "reply", {"kind": "tool", "name": "edit", "arguments": {}}])
    question = ask(desk, "What voices do I have?", clip=None)
    assert "Guest" in log[-1][1] and "token" not in question and "audio" not in question


def test_recipe_and_review_tools_work_without_an_english_or_mandarin_command(desk, sfx, local):
    queue, log = local
    before = stamp(desk)
    queue.extend(["plan", "task", {"recipe": "transcribe"}])
    card = ask(desk, "J'aimerais voir les paroles sur papier.")
    assert "transcribe" in log[-1][1] and "change-voice" not in log[-1][1]
    assert card["action"] == "transcribe" and card["token"], card
    assert not sfx.workflow.plans.jobs and stamp(desk) == before
    # On a timeline the review is a read: the model reads the Reviewer's findings and answers.
    queue.extend(["plan", "review", {}, "reply", "Nothing stands out."])
    quality = ask(desk, "このテイクに問題はありますか？")
    assert "token" not in quality and quality["detail"] == "Nothing stands out.", quality
    assert '"source":"review"' in log[-1][1] and "Review · Interview" in log[-1][1]
    queue.extend(["plan", "review"])
    check = book(desk, sfx, "La prise est-elle conforme ?")
    assert check["action"] == "book-review" and check["token"]
    assert not sfx.workflow.plans.jobs and stamp(desk) == before


@pytest.mark.parametrize("message,context,arguments", [
    ("Restore it", {}, {"recipe": "change-voice"}),
    ("Restore it", {}, {"recipe": "transcribe", "clip": "c2"}),
    ("Try this", {"rangeStart": .3, "rangeEnd": .7}, {"recipe": "clean-up"}),
    ("Try this", {"dirty": True}, {"recipe": "clean-up"}),
    ("Remove the music", {}, {"recipe": "random-plugin:exec"}),
])
def test_generated_task_names_never_authorize_params_or_other_recordings(desk, sfx, local, message, context, arguments):
    old = stamp(desk)
    local[0].extend([dict(kind="tool", name="task", arguments=arguments),
                     dict(kind="clarify", text="Which clip?")])
    result = ask(desk, message, **context)
    assert "token" not in result and not sfx.workflow.plans.jobs and stamp(desk) == old


def test_verified_folder_receives_the_same_contract_and_loses_it_if_replaced(tmp_path, desk, monkeypatch):
    from kakapo import director_profile

    folder = tmp_path / "arbitrary-display-name"
    folder.mkdir()
    for name in ("model.safetensors", "tokenizer.json", "config.json"):
        (folder / name).write_text("dummy")
    manifest = dict(version=1, tasks={agent.VERSION: True}, files=director_profile.fingerprint(folder))
    (folder / director_profile.PROFILE).write_text(json.dumps(manifest))
    calls = []

    class Chat:
        def __call__(self, prompt, schema, **kwargs):
            calls.append(schema)
            if "anyOf" in schema:
                frame = json.loads(prompt)
                assert frame["contract"] == "assistant/1" and frame["workspace"] == "timeline"
                assert "transcribe" in frame["tools"]["task"]["recipes"]
                return json.dumps(dict(kind="reply", text="Your guest sounds uncertain on paper.")), {}
            if "route" in schema["properties"]:
                return '{"route":"reply"}', {}
            return '{"answer":"This is ordinary chat."}', {}

    provider = Chat()
    provider.folder = folder
    monkeypatch.setattr(Director, "available", _available)
    monkeypatch.setattr(llm, "local_completion", lambda project: provider)
    assert "on paper" in ask(desk, "How does the script come across?")["detail"] and len(calls) == 1
    (folder / "tokenizer.json").write_text("different")
    assert "ordinary chat" in ask(desk, "What about now?")["detail"] and len(calls) == 3


def test_discuss_new_manuscript_before_splitting_without_creating_a_timeline(desk, studio, tmp_path, local):
    queue, log = local
    text = tmp_path / "letters.md"
    text.write_text("# The pier\n\nAt dawn a green parcel washed ashore.\n", encoding="utf-8")
    shelf = studio.workflow.shelf
    brand_new = shelf.add(text, text.name)["id"]
    before = [p.id for p in desk.store.list()]
    queue.extend(["reply", "Who sent the green parcel?"])
    answer = book(desk, studio, "Try another first sentence.", book=brand_new, line=None)
    assert "green parcel washed ashore" in log[-1][1] and str(text) not in log[-1][1]
    assert "Who sent" in answer["detail"] and "token" not in answer
    assert [p.id for p in desk.store.list()] == before


def test_model_may_read_the_scene_and_local_sources_before_placing_one_sound(desk, studio, local):
    queue, log = local
    original = rows(studio)
    queue.extend(["plan", "find", {"phrase": "deserted"},
                  "plan", "lookup", {"source": "voices"},
                  "plan", "sound", dict(role="ambience", source="room", description="A hush", passage=[3, 4])])
    answer = book(desk, studio, "The other place should sound hollow. Match the transition to the text.", line=None)
    assert "lines 3–4" in answer["detail"] and len(answer["audio"]) == 3
    assert answer["checked"] == [f"Chapter {studio.context['chapter']} · lines 3", "Voices (2) · Guest, Host"]
    assert '"matching_lines":[[3]]' in log[-1][1] and "deserted" not in log[-1][1]
    assert any(k == "source" and '"already_checked":[{"phrase":"deserted"}]' in value for k, value in log)
    assert "The station was deserted" in str(log) and '"local_names":["Guest","Host"]' in str(log)
    assert rows(studio) == original and not chapter_strip.shown(_project(studio))
    saved = act(desk, answer)
    assert len(chapter_strip.shown(_project(studio))) == 1 and rows(studio) == original
    act(desk, saved, undo=True)
    assert rows(studio) == original and not chapter_strip.shown(_project(studio))


@pytest.mark.parametrize("line,passage,message", [
    (None, [0, 1], "A faint hiss"),
    (None, [3, 5], "A faint hiss"),
    (None, [4, 2], "A faint hiss"),
    (3, [1, 2], "A faint hiss"),
    (None, [2, False], "A faint hiss"),
])
def test_inferred_passage_never_overrides_a_real_selection_or_address(desk, studio, local, line, passage, message):
    local[0].append(dict(kind="tool", name="sound", arguments=dict(role="ambience", source="room",
                                                               description="Soft room", passage=passage)))
    local[0].append("ask")  # Decline any alternative after a tool scope mismatch.
    r = book(desk, studio, message, line=line)
    assert "token" not in r and "audio" not in r and not chapter_strip.shown(_project(studio))


def test_local_model_can_read_a_page_of_the_chapter_before_answering(desk, studio, local):
    queue, log = local
    queue.extend(["plan", "excerpt", {"first": 2, "count": 2}, "reply", "The question comes first."])
    card = book(desk, studio, "Read the middle two lines. What happens?", line=None)
    facts, = json.loads(log[-1][1].splitlines()[-1])["observations"]
    assert [r["line"] for r in facts["excerpt"]] == [2, 3] and facts["lines"] == 4
    assert card["checked"] == ["Chapter 1 · lines 2, 3"] and "token" not in card
    queue.extend(["plan", "excerpt", {"first": 1, "count": 1300}, "reply", "Four lines."])
    again = book(desk, studio, "Read a much larger excerpt.", line=None)
    assert again["checked"] == ["Chapter 1 · lines 1, 2, 3, 4"] and "token" not in again


def test_local_chat_can_locate_a_relative_reference_without_a_keyword_match(desk, studio, local):
    queue, log = local
    queue.extend(["plan", "sound", dict(source="wind", role="ambience", description="Soft air", focus="previous_line")])
    result = book(desk, studio, "A gust under the preceding utterance.", playheadLine=3, line=None)
    assert '"previous_line":2' in log[-1][1] and "line 2" in result["detail"]
    assert result.get("token") and not chapter_strip.shown(_project(studio))
    queue.extend(["plan", "sound", dict(source="wind", role="ambience", description="Soft air", focus="previous_line")])
    bounded = book(desk, studio, "A gust in this selection.", playheadLine=3, line=3)
    assert not bounded.get("token") and not chapter_strip.shown(_project(studio))


def test_inferred_passage_is_invalidated_by_a_concurrent_manuscript_edit(desk, studio, monkeypatch):
    class Reader:
        def assistant_turn(self, frame, schema):
            changed = rows(studio)
            changed[2]["text"] = "The waiting room was crowded."
            studio.workflow.shelf.save_lines(studio.context["book"], 1, changed)
            return dict(kind="tool", name="sound", arguments=dict(role="ambience", source="room",
                                                                  description="Quiet space", passage=[3, 4]))

    monkeypatch.setattr(Director, "available", _available)
    monkeypatch.setattr(llm, "local_completion", lambda project: Reader())
    answer = book(desk, studio, "Underscore the arrival", line=None)
    assert "token" not in answer and not chapter_strip.shown(_project(studio))


def test_excess_queries_close_reads_but_preserve_proposals(desk, studio, monkeypatch):
    queries, expected = ["wind", "gate", "station", "orchard", "rain", "air", "door"], 6
    monkeypatch.setattr(harness, "MAX_READS", 6)
    requests = []

    class Reader:
        def assistant_turn(self, frame, schema):
            requests.append(frame)
            if "find" in frame["tools"]:
                return dict(kind="tool", name="find", arguments=dict(phrase=queries[len(requests) - 1]))
            assert "evidence" in frame and "cues" in frame["tools"]["plan"]["operations"]
            assert not {"lookup", "excerpt", "inspect"} & frame["tools"].keys()
            assert len(frame["observations"]) == expected
            return dict(kind="clarify", text="Which one did you mean?")

    monkeypatch.setattr(Director, "available", _available)
    monkeypatch.setattr(llm, "local_completion", lambda project: Reader())
    result = book(desk, studio, "Can we try a different texture?", line=None)
    assert result["action"] == "clarify" and "Which one" in result["detail"]
    assert len(requests) == min(len(queries), 6) + 1 and "token" not in result and "observations" not in requests[0]


def test_repeating_an_unchanged_read_counts_toward_the_turn_limit(desk, studio, monkeypatch):
    requests = []

    class Reader:
        def assistant_turn(self, frame, schema):
            requests.append(frame)
            if frame["tools"]:
                return dict(kind="tool", name="find", arguments=dict(phrase="Guest"))
            # The limit is a result the model sees. It answers in words with no tools.
            assert frame["evidence"]["code"] == "turn_limit"
            return dict(kind="clarify", text="Which one did you mean?")

    monkeypatch.setattr(Director, "available", _available)
    monkeypatch.setattr(llm, "local_completion", lambda project: Reader())
    result = book(desk, studio, "Can we try a different texture?", line=None)
    assert result["action"] == "clarify" and "Which one" in result["detail"] and "token" not in result
    full, *repeats = requests[-1]["observations"]
    assert len(requests) == 4 and not full.get("unchanged") and [r["unchanged"] for r in repeats] == [True, True]
    assert all(r["query"] == full["query"] and r["status"] == "ok" for r in repeats)


def test_user_can_request_a_plan_after_an_ambiguous_text_reply(desk, studio, local):
    queue, log = local
    queue.extend(["reply", "You could let in some wind.", "sound",
                  dict(role="ambience", source="wind", description="Quiet air")])
    message = "Let some air through"
    response = book(desk, studio, message)
    assert response["canPlan"] and "token" not in response
    ctx = dict(studio.context, enhance="auto", playheadLine=1)
    requested = desk.client.post("/api/assistant", json=dict(context=ctx, previous=response["turn"],
                                  message=message, intent="preview")).json()
    assert requested["token"] and len(requested["audio"]) == 3
    assert [key for key, _ in log] == ["route", "answer", "name", "description"]
    assert "line 2" in requested["detail"] and not chapter_strip.shown(_project(studio))
    assert desk.client.post("/api/assistant", json=dict(context=ctx, message=message, intent="execute")).status_code == 422


def test_editor_controls_are_per_turn_clicks_without_approval_tokens(desk, local):
    queue, log = local
    original = stamp(desk)
    ctx = dict(workspace="timeline", project=desk.p.id, clip="c1")
    body = dict(message="放大时间线", context=ctx, controls=["zoom_in", "open_models"])
    queue.extend(["plan", "control", "zoom_in"])
    result = desk.client.post("/api/assistant", json=body).json()
    assert result["action"] == "control" and result["command"] == "zoom_in"
    assert not {"token", "undo", "confirm", "links"} & result.keys()
    assert "zoom_in" in log[-1][1]
    queue.extend(["plan", "control", "delete_track"])
    refused = desk.client.post("/api/assistant", json=body).json()
    assert refused["action"] == "clarify" and "command" not in refused
    queue.extend(["plan", "control"])
    changed = desk.client.post("/api/assistant", json=dict(body, context=dict(ctx, direct=True))).json()
    assert "command" not in changed and "zoom_in" not in log[-1][1]
    invalid = dict(body, controls=["#project button"])
    assert desk.client.post("/api/assistant", json=invalid).status_code == 422
    assert stamp(desk) == original


def test_plan_only_writes_the_chosen_properties(desk, local):
    queue, log = local
    body = dict(message="Position this recording slightly left", controls=["show_review"],
                context=dict(workspace="timeline", project=desk.p.id, clip="c1"))
    before = stamp(desk)
    queue.extend(["plan", "plan", {"steps": ["timeline_clip"]}, {"fields": ["pan"]}, {"pan": -.4}, {"decision": "keep"}])
    preview = desk.client.post("/api/assistant", json=body).json()
    assert preview["action"] == "timeline_clip" and preview["token"]
    assert stamp(desk) == before
    assert "A reference" not in log[4][1]
    saved = act(desk, preview)
    assert desk.store.load(desk.p.id).clip("c1").pan == -.4
    act(desk, saved, undo=True)
    assert stamp(desk) == before
    # A permissive backend must not smuggle in a valid but unrequested field.
    queue.extend(["plan", "plan", {"steps": ["timeline_clip"]}, {"fields": ["pan"]}, {"pan": -.4, "gain_db": 9}])
    rejected = desk.client.post("/api/assistant", json=body).json()
    assert rejected["action"] == "clarify" and "token" not in rejected
    assert stamp(desk) == before


def test_first_call_timeout_cannot_become_an_unrequested_fallback(desk, studio, local):
    local[0].append(TimeoutError("private path"))
    card = book(desk, studio, "Add a breeze", line=None)
    assert card["action"] == "clarify" and "too long" in card["detail"]
    assert "token" not in card and "audio" not in card and "private" not in str(card)


def test_model_load_error_points_to_diagnostics_without_echoing_paths(desk, studio, monkeypatch):
    from kakapo import llm_builtin

    def missing(*args, **kwargs):
        raise llm_builtin.Unavailable("private model path")

    monkeypatch.setattr(Director, "available", property(lambda self: True))
    monkeypatch.setattr(Director, "ask", missing)
    result = book(desk, studio, "Hello again", line=None)
    assert result["links"][0]["target"] == "models"
    assert "Test model" in result["detail"] and "private model path" not in str(result)
