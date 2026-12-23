"""Invariants of the one recovery path, for every class of tool failure and every read.

- No exception text that carries a private path reaches the model or a log line.
- A failed call's result is always on the model's next decision, paired with its call.
- Reads always run: a repeat after a change returns the new value, and an identical
  repeat with an identical result comes back compactly as unchanged and is counted.
"""
import json
import logging

import pytest
from fastapi import HTTPException

from kakapo.project.model import ProjectError
from kakapo.studio.conversation import harness, results
from kakapo.studio.conversation.director import Director
from kakapo.studio.conversation.feedback import Issue, Preflight
from kakapo.studio.conversation.planning import Args, StepFailure
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_conversation import ask, stamp
from tests.test_conversation import desk as desk

PRIVATE = "/Users/someone/Private Projects/secret-take.wav"
MARKERS = ("/Users/someone", "Private Projects", "secret-take")


def _traceback():
    return RuntimeError(f'Traceback (most recent call last):\n  File "{PRIVATE}", line 3\nworker died')


# One factory per class of handler error, each carrying a private path in its text.
ERRORS = {
    "value_error": lambda: ValueError(f"Could not open {PRIVATE}"),
    "project_error": lambda: ProjectError(f"Missing source {PRIVATE}"),
    "refused_host_sentence": lambda: ProjectError.refused(f"The take at {PRIVATE} is locked.", code="locked"),
    "preflight": lambda: Preflight(f"No clip at {PRIVATE}.", Issue.TARGET, field="clip"),
    "http_client": lambda: HTTPException(409, f"Busy: {PRIVATE}"),
    "http_server": lambda: HTTPException(500, f"Crashed reading {PRIVATE}"),
    "os_error": lambda: FileNotFoundError(2, "No such file", PRIVATE),
    "worker_failure": _traceback,
    "step_failure": lambda: StepFailure([dict(op="enhance/1"), dict(op="sfx/1")], 1, lambda en, zh: f"{en} {PRIVATE}"),
    "timeout": lambda: TimeoutError(f"Timed out on {PRIVATE}"),
    "unknown": lambda: LookupError(f"Unexpected state in {PRIVATE}"),
}


def private(text):
    return [marker for marker in MARKERS if marker in text]


def everything_seen(log):
    return json.dumps([frame for frame, _ in log], ensure_ascii=False, default=str)


def register(desk, name, raised, *, read_only):
    @desk.service.actions.action(name, Args, group="library", description="Read the session state." if read_only
                                 else "Change the session state.", read_only=read_only)
    def prepare(chat, steps):
        raise raised()


def inspect(op):
    return dict(kind="tool", name="inspect", arguments=dict(op=op))


@pytest.mark.parametrize("kind", ERRORS)
def test_a_failed_read_returns_a_public_result_and_no_log_line_has_the_path(desk, model, caplog, kind):
    register(desk, "session_state", ERRORS[kind], read_only=True)
    queue, log = model
    queue.extend([inspect("session_state"), dict(kind="reply", text="The read failed.")])
    with caplog.at_level(logging.DEBUG):
        card = ask(desk, "What is the session state?")
    result = log[1][0]["observations"][-1]
    assert results.failed(result) and result["code"] and result["reason"]
    assert result["query"] == {"step": {"op": "session_state"}}
    assert not private(everything_seen(log)) and not private(caplog.text) and not private(json.dumps(card))


@pytest.mark.parametrize("kind", [k for k in ERRORS if k != "http_client" and k != "http_server"])
def test_a_failed_proposal_is_on_the_next_decision_without_the_path(desk, model, caplog, kind):
    register(desk, "session_change", ERRORS[kind], read_only=False)
    queue, log = model
    before = stamp(desk)
    queue.extend([plan("session_change"), dict(kind="reply", text="That change failed.")])
    with caplog.at_level(logging.DEBUG):
        card = ask(desk, "Change the session state.")
    refused, = log[1][0]["rejected"]
    assert results.failed(refused) and refused["code"] and refused["reason"]
    assert refused["calls"] == [dict(op="session_change")]
    assert "token" not in card and stamp(desk) == before
    assert not private(everything_seen(log)) and not private(caplog.text)


@pytest.mark.parametrize("bad, code", [
    (plan(dict(op="timeline_clip", pan=11)), "invalid_arguments"),
    (plan(dict(op="timeline_clip", pan=.2, path="hidden.wav")), "unknown_field"),
    (plan("no_such_tool"), "unavailable_tool"),
    (inspect("delete_clip"), "unavailable_tool"),
])
def test_every_refused_call_is_paired_with_its_result_on_the_next_decision(desk, model, bad, code):
    queue, log = model
    queue.extend([bad, dict(kind="reply", text="I could not do that.")])
    ask(desk, "Pan this clip.")
    refused, = log[1][0]["rejected"]
    assert refused["code"] == code and refused["nothing_ran"] and refused["calls"]


def test_a_limit_is_itself_a_result_the_model_sees_before_it_answers(desk, model):
    queue, log = model
    before = stamp(desk)
    bad = plan(dict(op="timeline_clip", pan=11))
    queue.extend([bad, bad, dict(kind="reply", text="I could not set that pan.")])
    card = ask(desk, "Pan this clip far right.")
    final = log[-1][0]
    assert final["evidence"]["code"] == "turn_limit" and final["tools"] == {}
    assert [item["calls"] for item in final["rejected"]] == [bad["arguments"]["steps"]] * 2
    assert card["detail"] == "I could not set that pan." and "token" not in card and stamp(desk) == before


class State:
    """Mutable state outside the saved selection, such as a background job."""

    def __init__(self):
        self.value = "running"


@pytest.fixture
def job(desk):
    state = State()

    @desk.service.actions.action("job_status", Args, group="library", description="Read the job status.", read_only=True)
    def read(chat, steps):
        return dict(action="job_status", title="Job", detail=f"Status: {state.value}")

    return state


def test_a_read_repeated_after_a_change_returns_the_current_value(desk, model, job, monkeypatch):
    queue, log = model
    respond = Director.assistant_turn

    def turn(self, frame, schema):
        if len(log) == 1:
            job.value = "cancelled"  # The state changes while the model decides its next call.
        return respond(self, frame, schema)

    monkeypatch.setattr(Director, "assistant_turn", turn)
    queue.extend([inspect("job_status"), inspect("job_status"), dict(kind="reply", text="It was cancelled.")])
    ask(desk, "Cancel check: what is the job status now?")
    first, second = log[-1][0]["observations"]
    assert "running" in first["detail"] and "cancelled" in second["detail"] and not second.get("unchanged")
    assert "evidence" not in log[-1][0]


def test_an_identical_read_with_an_unchanged_result_is_compact_and_counted(desk, model, job):
    queue, log = model
    queue.extend([inspect("job_status")] * 3 + [dict(kind="reply", text="Still running.")])
    card = ask(desk, "Keep checking the job.")
    full, repeat, again = log[-1][0]["observations"]
    assert "running" in full["detail"]
    assert repeat == dict(query={"step": {"op": "job_status"}}, source="inspect", unchanged=True, status="ok",
                          code="unchanged", reason=harness._UNCHANGED)
    assert again["unchanged"]
    # The second unchanged repeat makes no progress again: the turn stops, and the model answers in words.
    assert log[-1][0]["evidence"]["code"] == "turn_limit" and log[-1][0]["tools"] == {}
    assert card["detail"] == "Still running." and card["checked"] == ["Job status"]


@pytest.mark.parametrize("text, kept", [
    ("Missing /Users/a/b/take.wav", "Missing"),
    ("See ~/Music/x.wav", "See"),
    ("Open C:\\Users\\a\\take.wav", "Open"),
    ("From file:///Users/a/b and https://example.invalid/x?token=1", "From"),
    ("token: abc123 api_key=xyz Bearer abcdefghijkl hf_abcdefghijklmnop", "token"),
    ('Traceback (most recent call last):\n  File "/srv/w.py", line 1', ""),
])
def test_redact_scrubs_paths_urls_secrets_and_tracebacks(text, kept):
    scrubbed = results.redact(text)
    assert kept in scrubbed
    for secret in ("/Users", "~/Music", "C:\\", "file:", "https:", "abc123", "xyz", "abcdefghijkl", "/srv"):
        assert secret not in scrubbed


@pytest.mark.parametrize("text", ["Lower the music by 3 dB at 0:05.", "Qwen3-4B-Instruct-2507-4bit and/or 24/7",
                                  "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855", "p-123456 c1"])
def test_redact_keeps_ordinary_text(text):
    assert results.redact(text) == text


def test_public_results_are_redacted_but_the_models_own_calls_are_echoed():
    out = results.ToolResult(results.REFUSED, "x", f"At {PRIVATE}.", dict(detail=PRIVATE, rows=[PRIVATE])).public(
        calls=[dict(op="timeline_clip", path=PRIVATE)])
    assert not private(json.dumps({k: v for k, v in out.items() if k != "calls"}))
    assert out["calls"] == [dict(op="timeline_clip", path=PRIVATE)]


@pytest.mark.parametrize("kind", ERRORS)
def test_every_exception_class_maps_to_a_structured_public_result(kind):
    result = results.from_exception(ERRORS[kind]())
    out = result.public()
    assert out["status"] in results.STATUSES and out["status"] != results.OK and out["code"] and out["reason"]
    assert not private(json.dumps(out))
