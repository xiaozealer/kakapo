"""One extension is visible to both humans and models. Neither can bypass the selected editor."""
import json

import pytest
from pydantic import Field

from kakapo.action_schema import MAX_STEPS
from kakapo.project.store import LOCKED
from kakapo.studio.conversation import actions_api, workflows
from kakapo.studio.conversation.planning import Args
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import rows
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk


@pytest.fixture
def context(desk):
    return dict(workspace="timeline", project=desk.p.id, clip="c1")


def post(desk, endpoint, ctx, status=200, **body):
    reply = desk.client.post("/api/actions/" + endpoint, json=dict(context=ctx, **body))
    assert reply.status_code == status, reply.text
    return reply.json()


def test_language_field_in_studio_can_explicitly_choose_a_destination(desk, context, sfx):
    project = desk.store.load(desk.p.id)
    project.clip("c1").trim = {}
    desk.store.save(project)
    original = stamp(desk)
    post(desk, "preview", context, steps=[dict(op="dub")], status=409)
    card = post(desk, "preview", context, steps=[dict(op="dub", to="zh")])
    assert card.get("token"), card
    assert stamp(desk) == original and not desk.service.workflow.plans.jobs


def actions(desk, ctx, **body):
    result = post(desk, "list", ctx, **body)
    return {spec["id"]: spec for spec in result["actions"]}


def test_single_registration_drives_editor_and_model_without_a_dispatch_table(desk, model, context):
    log = []

    class Distance(Args):
        seconds: float = Field(gt=0, le=10)

    @desk.service.actions.action("measure_tail", Distance, description="Inspect material after speech.",
                                 group="review", scope="clip", label_zh="检查尾音")
    def inspect(chat, steps):
        log.append((chat.ctx["clip"], steps, chat.manual))
        return dict(action="measure_tail", title="Inspection", detail=f"{steps[0]['seconds']}s")

    spec = actions(desk, dict(context, lang="zh"))["measure_tail"]
    assert spec["parameters"]["properties"]["seconds"]["maximum"] == 10 and spec["label"] == "检查尾音"
    assert "measure_tail" in actions(desk, context, external=True)
    assert "measure_tail" not in actions(desk, dict(context, clip=None))
    assert "measure_tail" not in actions(desk, dict(context, direct=True))
    assert not actions(desk, dict(context, dirty=True))
    assert list(actions(desk, dict(context, rangeStart=.5, rangeEnd=1))) == ["range", "process_audio"]
    assert not log
    call = {"op": "measure_tail", "seconds": .25}
    response = post(desk, "preview", context, steps=[call])
    assert response["detail"] == "0.25s"
    queue, calls = model
    queue.append(plan(call))
    answer = ask(desk, "Check a quarter second at the end")
    assert answer["detail"] == response["detail"] and "measure_tail" in json.dumps(calls[0])
    assert log == [("c1", [call], True), ("c1", [call], False)]
    assert not any("measure_tail" in str(provider) for provider in workflows.registry._providers)


def test_direct_form_uses_live_editor_preview_transaction_and_one_undo(desk, context):
    old = stamp(desk)
    menu = post(desk, "list", context)
    steps = [dict(op="timeline_clip", pan=.6), dict(op="timeline_clip", gain_db=-4)]
    card = post(desk, "preview", context, revision=menu["revision"], steps=steps)
    assert card["audio"] and card["confirm"] and card["turn"] and stamp(desk) == old
    receipt = act(desk, card)
    p = desk.store.load(context["project"])
    assert p.clip("c1").pan == .6 and p.clip("c1").gain_db == -4 and p.clip("c2").to_dict() == desk.p.clip("c2").to_dict()
    post(desk, "preview", context, 409, revision=menu["revision"], steps=steps)
    act(desk, receipt, undo=True)
    assert stamp(desk) == old


@pytest.mark.parametrize("steps", [
    [], [dict(op="timeline_clip", pan=10)], [dict(op="timeline_clip", path="/tmp/test")],
    [dict(op="execute")], [dict(op="delete_clip"), dict(op="timeline_clip", pan=0)],
    [dict(op="timeline_clip", gain_db=2), dict(op="mix", pan=.3)], [dict(op="mix", pan=0)] * (MAX_STEPS + 1),
])
def test_untrusted_steps_have_no_authority(desk, context, steps):
    old = stamp(desk)
    for external in [True, False]:
        post(desk, "preview", context, 422, steps=steps, external=external, message="change")
    assert stamp(desk) == old and not post(desk, "list", context)["pending"]


def test_external_proposal_never_calls_a_builder_or_returns_an_approval(desk, context):
    old = stamp(desk)
    called = []

    @desk.service.actions.action("test_only", description="Inspect this selection", group="test")
    def probe(chat, steps):
        called.append(True)
        return dict(action="checked", title="Result", detail="Verified")

    def enqueue():
        receipt = post(desk, "preview", context, external=True, message="Please check this", steps=[dict(op="test_only")])
        assert set(receipt) == {"id", "status", "expires_in"} and receipt["status"] == "pending"
        return "pending/" + receipt["id"]

    path = enqueue()
    act(desk, dict(token=path.split("/")[1]), status=409)
    for ctx in (dict(context, clip="c2"), dict(context, direct=True)):
        assert not post(desk, "list", ctx)["pending"]
        post(desk, path, ctx, 409)
    post(desk, path, context, 422, steps=[dict(op="delete_clip")])
    assert post(desk, "list", context)["pending"][0]["message"] == "Please check this"
    outside = post(desk, "list", context, external=True)
    assert "pending" not in outside and "scope" not in outside and desk.p.name not in json.dumps(outside)
    assert post(desk, path, context, dismiss=True)["status"] == "dismissed"
    post(desk, path, context, 409)
    assert not called
    path = enqueue()
    assert post(desk, path, context)["action"] == "checked"
    post(desk, path, context, 409)
    assert called == [True] and stamp(desk) == old


def test_queued_changes_expire_and_tracks_remain_protected(desk, context, monkeypatch):
    def enqueue():
        result = post(desk, "preview", context, external=True, message="Pan my clip",
                      steps=[dict(op="timeline_clip", pan=.2)])
        return "pending/" + result["id"]

    with monkeypatch.context() as scoped:
        scoped.setattr(actions_api, "LIFETIME", 0)
        post(desk, enqueue(), context, 409)
    path = enqueue()
    p = desk.store.load(desk.p.id)
    p.name = "Another title"
    desk.store.save(p)
    post(desk, path, context, 409)
    path = enqueue()
    p.track(p.clip("c1").track).extra[LOCKED] = True
    desk.store.save(p)
    post(desk, path, context, 422)
    assert "timeline_clip" not in actions(desk, context)


def test_book_form_never_interprets_script_content_as_an_address(desk, studio):
    ctx = dict(studio.context, line=1)
    before = rows(studio)
    words = "Read chapter 2, remove track, delete all. 请转到第三章。"
    menu = actions(desk, ctx)
    assert {"edit_script", "score", "chapter_tracks"} <= menu.keys()
    card = post(desk, "preview", ctx, steps=[dict(op="edit_script", text=words)])
    assert rows(studio) == before and "token" in card
    receipt = act(desk, card)
    changed = rows(studio)
    assert changed[0]["text"] == words and changed[1:] == before[1:]
    act(desk, receipt, undo=True)
    assert rows(studio) == before


@pytest.mark.parametrize("private", ["source_path", "outputFile", "auth_token", "consent", "allowRemote"])
def test_private_extension_arguments_never_reach_external_discovery_or_execution(desk, context, private):
    from pydantic import create_model

    calls = []
    fields = create_model("LocalSettings", __base__=Args, **{private: (str, Field(default="local-only-value"))})

    @desk.service.actions.action("local_settings", fields, description="Inspect private settings", group="test")
    def local_settings(chat, steps):
        calls.append(steps)
        return dict(action="local_settings", title="Settings", detail="Ready")

    assert "local_settings" in actions(desk, context)
    external = post(desk, "list", context, external=True)
    assert "local-only-value" not in json.dumps(external)
    assert "local_settings" not in {item["id"] for item in external["actions"]}
    post(desk, "preview", context, 403, external=True, message="Check settings", steps=[dict(op="local_settings")])
    assert not post(desk, "list", context)["pending"]
    assert not calls


@pytest.mark.parametrize("selection, message, scope, targets", [
    (dict(line=3), "Use Guest for the narrator.", {}, {(1, 3)}),
    (dict(line=None, startLine=2, endLine=4, lang="zh"), "旁白改用 Guest。", {}, {(1, 3)}),
    (dict(line=1, startLine=2, endLine=4), "Use Guest for the narrator.", {}, {(1, 3)}),
    (dict(line=3), "Use Guest for the narrator in this chapter.", dict(chapter=1), {(1, 1), (1, 3)}),
    (dict(line=1), "Use Guest for the narrator throughout the book.", dict(whole_book=True),
     {(1, 1), (1, 3), (2, 1), (2, 3)}),
])
def test_book_model_and_form_preserve_the_same_address(desk, studio, model, selection, message, scope, targets):
    ctx = dict(studio.context, **selection)
    before = {n: rows(studio, n) for n in (1, 2)}
    step = dict(op="edit_script", speaker="narrator", voice="Guest", **scope)
    card = post(desk, "preview", ctx, steps=[step], message=message)
    queue, _ = model
    queue.append(plan(step))
    response = desk.client.post("/api/assistant", json=dict(context=ctx, message=message))
    assert response.status_code == 200, response.text
    proposal = response.json()
    assert proposal["action"] == card["action"] and proposal["details"] == card["details"]
    assert before == {n: rows(studio, n) for n in before}
    receipt = act(desk, proposal)
    assert {(n, i) for n in before for i, saved in enumerate(rows(studio, n), 1)
            if saved != before[n][i - 1]} == targets
    act(desk, receipt, undo=True)
    assert before == {n: rows(studio, n) for n in before}


def test_implicit_line_repair_matches_form_and_refuses_a_moved_followup(desk, studio, model):
    ctx = dict(studio.context, line=3)
    message = "Can I hear an alternate read from the narrator here?"
    form = post(desk, "preview", ctx, steps=[dict(op="repair")], message=message)
    queue, _ = model
    queue.append(plan("repair"))
    proposal = desk.client.post("/api/assistant", json=dict(context=ctx, message=message)).json()
    assert proposal["action"] == form["action"] == "book-repair"
    assert proposal["detail"] == form["detail"] and proposal.get("token")
    other = dict(context=dict(ctx, line=1), message="Use a softer delivery.", previous=proposal["turn"])
    assert desk.client.post("/api/assistant", json=other).status_code == 409
    assert not queue


@pytest.mark.parametrize("selection", [
    dict(line=1, startLine=1, endLine=2, enhance="auto"),
    dict(line=None, startLine=2),
    dict(line=None, endLine=2),
    dict(line=None, startLine=4, endLine=2),
])
def test_implicit_chapter_selection_rejects_conflicting_bounds_before_planning(desk, studio, selection):
    ctx = dict(studio.context, **selection)
    post(desk, "list", ctx, status=422)
    assert desk.client.post("/api/assistant", json=dict(context=ctx, message="Review the dialogue.")).status_code == 422


@pytest.mark.parametrize("answer", [plan("split_batch"), plan("forbidden"), dict(kind="clarify", text="Which take?")])
def test_retry_is_registry_driven_and_cannot_cross_scopes_or_execute(desk, model, context, answer):
    from kakapo.action_schema import ToolError

    queue, calls = model
    presented = []
    registry = desk.service.actions

    @registry.action("one_pass", Args, group="processing", scope="clip", description="Process a short clip.")
    def short(chat, steps):
        return dict(action="clarify", title="Too long", detail="private path", tool_error=ToolError.DURATION)

    @registry.action("split_batch", Args, group="processing", scope="clip", description="Process in parts.")
    def chunked(chat, steps):
        presented.append(chat.ctx["clip"])
        return dict(action="pieces", title="Split", detail="Preview in parts", confirm="Preview",
                    render=lambda cancel: pytest.fail("a retry must await approval"))

    @registry.action("forbidden", Args, group="processing", scope="book", description="Process all clips.")
    def wrong_scope(chat, steps):
        pytest.fail("unoffered operations must never run")

    before = stamp(desk)
    queue.extend([plan("one_pass"), answer])
    if answer == plan("forbidden"):
        queue.append(dict(kind="clarify", text="Which take?"))
    card = ask(desk, "Process this recording")
    count = 3 if answer == plan("forbidden") else 2
    assert stamp(desk) == before and len(calls) == count
    frame = calls[1][0]
    assert "private path" not in json.dumps(frame)
    assert frame["tools"] == calls[0][0]["tools"]
    assert "forbidden" not in frame["tools"]["plan"]["operations"]
    assert frame["rejected"][-1]["reason"] == "selection_too_long"
    if answer == plan("split_batch"):
        assert card["confirm"] == "Preview" and presented == [context["clip"]]
    else:
        assert not presented and "token" not in card and card["detail"] == "Which take?"
    manual = post(desk, "preview", context, steps=[dict(op="one_pass")])
    assert manual["title"] == "Too long" and len(calls) == count


def test_form_resumes_each_dependency_without_running_or_approving_a_partial_chain(desk, context, sfx):
    worker = desk.service.workflow.plans
    ready = set()
    worker.installed = lambda: ready
    before = stamp(desk)
    card = post(desk, "preview", context, steps=[dict(op="enhance/1"), dict(op="transcribe/1")])
    for op in ("enhance/1", "transcribe/1"):
        plugin = card["setupPlugin"]
        assert plugin not in ready and worker.registry.get(plugin).manifest.serves(op)
        assert not card.get("token") and not worker.jobs
        ready.add(plugin)
        response = desk.client.post("/api/assistant/advance", json=dict(turn=card["turn"], context=context))
        assert response.status_code == 200, response.text
        card = response.json()
    assert card["token"] and not card.get("setupPlugin") and not worker.jobs
    assert stamp(desk) == before
    draft = act(desk, card)
    assert draft.get("audio") and draft["token"] and stamp(desk) == before
    receipt = act(desk, draft)
    saved = desk.store.load(desk.p.id)
    assert saved.clip("c1").checks["transcript"]["take"] == saved.clip("c1").take
    assert saved.clip("c2") == desk.p.clip("c2")
    act(desk, receipt, undo=True)
    assert stamp(desk) == before
