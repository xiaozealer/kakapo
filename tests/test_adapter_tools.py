"""Every phase 3-5 tool through each adapter: callable, or refused as unavailable_here. Never a crash or a silent drop.

Two adapters reach the same tool layer: the schema-constrained turn (Director.assistant_turn with the decision schema)
and the frozen staged adapter for chat models without native tool calling (route, choose, fill). The model is scripted;
the tool layer, harness, checks and cards are real.
"""
import json
import re

import pytest

from kakapo.studio.conversation import run_code
from kakapo.studio.conversation.director import Director
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_modes import GAIN, ask
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import desk as desk

# Each tool with the arguments a model would send. Plan operations go through the plan tool.
HELPERS = {
    "todo": dict(items=[dict(title="Check the levels", status="in_progress")]),
    "job_status": {},
    "job_cancel": dict(job="job1"),
    "ask_user": dict(question="Which clip?", options=["Interview", "Theme"]),
    "propose_plan": dict(summary="Lower the interview.", stages=[dict(title="Lower it", detail="Preview -3 dB.")]),
    "set_goal": dict(objective="Balance the interview."),
    "delegate": dict(kind="reviewer", task="Check the interview's level."),
    "run_code": dict(code="result = 1"),
    "skill": dict(name="creative-edits"),
    "review": {},
}
OPERATIONS = {
    "draft_fork": dict(name="quieter"),
    "draft_switch": dict(branch="main"),
    "list": {},
    "read": dict(handle="clip:c1@REV"),
    "measure": dict(handle="clip:c1@REV"),
    "set": dict(handle="clip:c1@REV", gain_db=-6),
    "place": dict(handle="clip:c1@REV", start_s=2),
    "split": dict(handle="clip:c1@REV", offset_s=1),
    "remove": dict(handle="clip:c3@REV"),
}
TOOLS = [*HELPERS, *OPERATIONS]
# Tools that draft or change the project: refused in Plan mode, whatever the adapter. On a timeline `review`
# is a read of the current view (review-on-draft), so it runs in every mode; the chapter review is a draft.
DRAFTS = {"run_code", "draft_fork", "draft_switch", "set", "place", "split", "remove"}
FINISH = dict(summary="The interview is level.")
_REVISION = re.compile(r'"revision":"([0-9a-f]{8})"')


def revised(value, text):
    """Handles carry the revision the model read (the pending draft's), as a model copies them from its reads."""
    found = _REVISION.search(text)
    return json.loads(json.dumps(value).replace("@REV", "@" + found.group(1))) if found else value


class Staged:
    """A chat model without native tool calling: every assistant_turn declines, and converse answers each stage."""

    def __init__(self, name):
        self.name, self.called = name, False

    def __call__(self, director, prompt, schema, **_):
        props = schema.get("properties", {})
        subagent = '"subagent"' in prompt or '"finish"' in prompt
        if "route" in props:
            return dict(route="reply" if self.called and not subagent else "plan")
        if "answer" in props:
            return dict(answer="Done.")
        if prompt.startswith("Select how to handle the full request"):
            names = props["name"]["enum"]
            if self.name in names and not subagent:
                return dict(name=self.name)
            return dict(name="finish" if "finish" in names else "unavailable")
        if "steps" in props and props["steps"].get("type") == "array" and "enum" in props["steps"].get("items", {}):
            return dict(steps=[self.name])
        if "fields" in props:
            wanted = OPERATIONS.get(self.name, {})
            return dict(fields=[k for k in props["fields"]["items"]["enum"] if k.split(".")[-1] in wanted])
        if "summary" in props and "findings" in props:
            return FINISH
        self.called = True
        args = {**HELPERS.get(self.name, {}), **OPERATIONS.get(self.name, {})}
        return revised({k: v for k, v in args.items() if k in props}, prompt)


def call(name):
    if name in OPERATIONS:
        return plan(dict(op=name, **OPERATIONS[name]))
    return dict(kind="tool", name=name, arguments=HELPERS[name])


def outcome(name, log, reply):
    """What became of the call: observed, refused (with its code), a card for the user, or dropped.

    A result counts only when it names the call: a refusal with no calls would leave the model guessing."""
    for frame, _ in log[1:]:
        for item in [*frame.get("observations", ()), *frame.get("rejected", ())]:
            query = item.get("query") if isinstance(item.get("query"), dict) else {}
            calls = item.get("calls") if isinstance(item.get("calls"), list) else []
            named = {item.get("helper"), item.get("op"), query.get("helper"), query.get("op"),
                     (query.get("step") or {}).get("op"), *(c.get("op") or c.get("helper") for c in calls)}
            if name in named:
                status = item.get("status", "ok")
                return status if status == "ok" else f"{status}:{item.get('code')}"
    if reply.get("token") or reply.get("planReview") or reply.get("choices") or reply.get("goal"):
        return "card"
    if reply.get("action") == "clarify" and name == "ask_user":
        return "card"
    return "dropped"


@pytest.fixture
def pending(desk, model):
    """A pending timeline draft on the selection, so its alternatives (draft_fork, draft_switch) are offered."""
    queue, _ = model
    queue.append(GAIN)
    return ask(desk, "Lower the interview by 3 dB.", session="new")


@pytest.mark.parametrize("mode", ["interactive", "plan"])
@pytest.mark.parametrize("adapter", ["schema", "staged"])
@pytest.mark.parametrize("name", TOOLS)
def test_every_tool_is_callable_or_refused_as_unavailable_here(desk, model, pending, monkeypatch, adapter, name, mode):
    queue, log = model
    monkeypatch.setattr(run_code, "offered", lambda director: True)
    del log[:]
    if adapter == "schema":
        queue.extend([call(name), dict(kind="tool", name="finish", arguments=FINISH), KEEP]
                     if name == "delegate" else [call(name), KEEP])
        scripted = Director.assistant_turn
        monkeypatch.setattr(Director, "assistant_turn", lambda self, frame, schema: revised(
            scripted(self, frame, schema), json.dumps(frame.get("draft") or {}, separators=(",", ":"))))
    else:
        script = Staged(name)
        monkeypatch.setattr(Director, "converse", lambda self, prompt, schema, **kw: script(self, prompt, schema, **kw))
        queue.extend([NotImplemented] * 6)
    reply = ask(desk, "Work on the interview.", previous=pending, session=pending["session"], mode=mode)
    # The tool is offered on the one list both adapters read.
    offered = log[0][0]["tools"]
    assert name in {*offered, *offered.get("plan", {}).get("operations", {})}
    result = outcome(name, log, reply)
    if mode == "plan" and name in DRAFTS:
        assert result == "refused:unavailable_here", (adapter, name, result)
    else:
        # It ran: a result the model reads (its own refusal included, such as an unknown job) or a card for the user.
        assert result in ("ok", "card") or result.startswith("refused:"), (adapter, name, result)
        assert result != "refused:unavailable_here", (adapter, name, result)
