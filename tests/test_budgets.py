"""The assistant's resource budgets (kakapo/budgets.py): charged where work happens, refused before it starts
with public facts, stopped mid-render at the limit, approved work charged but not refused by soft budgets, hard
limits for everyone, Settings overrides, and nothing private in facts or events."""
import json
import threading
from types import SimpleNamespace

import pytest

from kakapo import budgets
from kakapo.project.artifacts import ArtifactStore
from kakapo.runtime import sandbox
from kakapo.studio.conversation import results
from kakapo.studio.conversation.director import Director
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, ask
from tests.test_conversation import desk as desk
from tests.test_pool import install_plugins, make_pool, make_registry, speak_item
from tests.test_projects_api import wav_bytes


class Log:
    def __init__(self):
        self.events = []

    def event(self, kind, **body):
        self.events.append((kind, body))

    def kinds(self):
        return [kind for kind, _ in self.events]


@pytest.fixture
def ws(tmp_path):
    return str(tmp_path)


@pytest.fixture
def ledger(ws):
    budgets._LEDGERS.clear()
    return budgets.ledger("c-" + ws[-6:], ws)


def numbers_only(body):
    return all(isinstance(v, (int, float, bool)) or (k == "budget" and v in budgets.LABELS) for k, v in body.items())


# ---------------- limits


def test_defaults_come_from_the_machine_and_settings_override_them(ws, monkeypatch):
    monkeypatch.setattr(budgets, "machine_memory_gb", lambda: 48.0)
    base = budgets.defaults(ws)
    assert base.memory_gb == 48.0 and base.min_free_bytes >= budgets.GiB and base.storage_bytes >= budgets.GiB
    described = budgets.save(ws, {"render_s": 120, "memory_gb": 400, "audio_s": None})
    assert described["limits"]["render_s"] == 120
    assert described["limits"]["memory_gb"] == 48.0  # never above what the machine allows
    assert described["overrides"] == {"render_s": 120.0, "memory_gb": 400.0}
    with pytest.raises(ValueError):
        budgets.save(ws, {"min_free_bytes": 1})  # the free-disk floor is not the user's to lower
    with pytest.raises(ValueError):
        budgets.save(ws, {"render_s": -1})
    assert budgets.save(ws, {})["overrides"] == {}


def test_the_settings_routes_read_and_change_limits(desk):
    shown = desk.client.get("/api/assistant/limits").json()
    assert set(shown["editable"]) == set(budgets.EDITABLE) and "min_free_bytes" in shown["limits"]
    saved = desk.client.post("/api/assistant/limits", json=dict(limits=dict(decisions=7))).json()
    assert saved["limits"]["decisions"] == 7
    assert desk.client.post("/api/assistant/limits", json=dict(limits=dict(min_free_bytes=1))).status_code == 422
    assert desk.client.post("/api/assistant/limits", json=dict(limits=dict(decisions=None))).json()["overrides"] == {}


def test_only_this_computer_changes_the_limits(desk):
    # A phone with the studio's key, or a request passed on by a proxy, cannot raise the assistant's budgets.
    r = desk.client.post("/api/assistant/limits", json=dict(limits=dict(decisions=999)),
                         headers={"x-forwarded-for": "100.64.0.9"})
    assert r.status_code == 403
    assert "decisions" not in desk.client.get("/api/assistant/limits").json()["overrides"]
    assert desk.client.get("/api/assistant/limits", headers={"x-forwarded-for": "100.64.0.9"}).is_success


# ---------------- nothing is charged or refused outside the assistant


def test_outside_a_scope_nothing_is_charged_or_refused(ledger):
    budgets.charge("render_s", 10)
    budgets.require("render_s", 1e12)
    budgets.require_memory(1e6)
    assert budgets.allow("render_s", 1e12)
    assert ledger.used["render_s"] == 0


# ---------------- charge points


@pytest.fixture
def pool(ws):
    install_plugins(ws)
    p = make_pool(ws)
    yield p, make_registry(ws).get("test.tone")
    p.stop_all()


def test_a_worker_run_charges_render_time(ws, ledger, pool):
    p, tone = pool
    log = Log()
    with budgets.using(ledger, recording=log):
        p.run(tone, "speak/1", [speak_item(ws, "a")])
    assert ledger.used["render_s"] > 0
    kind, body = log.events[-1]
    assert kind == "budget/charge" and body["budget"] == "render_s" and numbers_only(body)


def test_a_used_up_render_budget_refuses_before_the_worker_starts(ws, ledger, pool):
    p, tone = pool
    budgets.save(ws, {"render_s": 5})
    ledger.add("render_s", 5)
    log = Log()
    with budgets.using(ledger, recording=log), pytest.raises(budgets.BudgetExceeded) as refused:
        p.run(tone, "speak/1", [speak_item(ws, "a")])
    assert tone.id not in p.clients  # no worker was started
    facts = results.from_exception(refused.value).public()
    assert facts["status"] == "refused" and facts["code"] == "budget_exceeded"
    assert {k: facts[k] for k in ("budget", "used", "limit", "hard")} == dict(budget="render_s", used=5.0, limit=5.0, hard=False)
    assert facts["nothing_ran"]
    assert log.kinds() == ["budget/refused"] and numbers_only(log.events[0][1])


def test_an_unapproved_render_stops_when_render_time_runs_out(ws, ledger, pool):
    p, tone = pool
    p.run(tone, "speak/1", [speak_item(ws, "warm up")])  # the worker is loaded outside the budget
    budgets.save(ws, {"render_s": 1})
    log = Log()
    with budgets.using(ledger, recording=log), pytest.raises(budgets.BudgetExceeded) as stopped:
        p.run(tone, "speak/1", [speak_item(ws, "slow and long")])  # about 3 s
    assert stopped.value.budget == "render_s" and ledger.used["render_s"] < 2.5
    assert ("budget/refused", dict(stopped.value.facts(), stopped=True)) in log.events
    assert p.runs(tone) == []


def test_approved_work_is_charged_but_not_stopped_by_a_soft_budget(ws, ledger, pool):
    p, tone = pool
    budgets.save(ws, {"render_s": 1})
    ledger.add("render_s", 50)
    with budgets.using(ledger, approved=True):
        assert budgets.allow("render_s", 100)
        r = p.run(tone, "speak/1", [speak_item(ws, "a")])
    assert r["items"][0]["ok"] and ledger.used["render_s"] > 50


def test_the_memory_ceiling_refuses_even_approved_work(ws, ledger, pool, monkeypatch):
    p, tone = pool  # declares memory_gb = 1.0
    monkeypatch.setattr(budgets, "machine_memory_gb", lambda: 0.5)
    with budgets.using(ledger, approved=True), pytest.raises(budgets.BudgetExceeded) as refused:
        p.run(tone, "speak/1", [speak_item(ws, "a")])
    assert refused.value.facts() == dict(budget="memory_gb", used=0.0, limit=0.5, hard=True, need=1.0)


def test_stored_files_charge_storage_and_generated_audio(ws, ledger):
    store = ArtifactStore(ws)
    data = wav_bytes(2, sr=24000)
    with budgets.using(ledger):
        store.put_bytes(data, "wav", origin="made", op="speak/1", plugin="test.tone")
        store.put_bytes(wav_bytes(1, sr=24000, freq=300), "wav")  # imported: storage only
    assert ledger.used["audio_s"] == pytest.approx(2, abs=.05)
    assert ledger.used["storage_bytes"] > len(data)


def test_draft_storage_and_free_disk_refuse_writes(ws, ledger, monkeypatch):
    store = ArtifactStore(ws)
    budgets.save(ws, {"storage_bytes": 1000})
    with budgets.using(ledger), pytest.raises(budgets.BudgetExceeded) as refused:
        store.put_bytes(wav_bytes(1, sr=24000), "wav", origin="made")
    assert refused.value.budget == "storage_bytes"
    with budgets.using(ledger, approved=True):
        store.put_bytes(wav_bytes(1, sr=24000), "wav", origin="made")  # approved: charged, not refused
        monkeypatch.setattr(budgets.shutil, "disk_usage", lambda _: SimpleNamespace(total=10 ** 12, free=10, used=0))
        with pytest.raises(budgets.BudgetExceeded) as full:
            store.put_bytes(wav_bytes(1, sr=24000, freq=500), "wav", origin="made")
    assert full.value.budget == "min_free_bytes" and full.value.hard
    assert not list(store.root.glob("**/*.tmp"))


def test_scopes_follow_a_job_into_another_thread(ledger):
    box = {}
    with budgets.using(ledger, approved=True):
        scope = budgets.current()

    def work():
        box["outside"] = budgets.current()
        with budgets.resume(scope):
            budgets.charge("render_s", 2)

    t = threading.Thread(target=work)
    t.start()
    t.join()
    assert box["outside"] is None and ledger.used["render_s"] == 2


# ---------------- the autonomous-render question


def test_allow_answers_whether_another_autonomous_render_fits(ws, ledger):
    budgets.save(ws, {"render_s": 60})
    assert budgets.allow("render_s", 30, ledger_=ledger)
    ledger.add("render_s", 40)
    assert not budgets.allow("render_s", 30, ledger_=ledger)
    assert budgets.allow("render_s", 20, ledger_=ledger)
    with budgets.using(ledger):
        assert not budgets.allow("render_s", 30)


# ---------------- in a conversation


def test_the_model_sees_its_budget_and_decisions_are_charged(desk, model):
    queue, log = model
    queue.append(KEEP)
    reply = ask(desk, "Hello")
    frame = log[-1][0]
    assert frame["budget"]["decisions"][0] == 0 and set(frame["budget"]) == set(budgets.SOFT)
    assert reply["usage"] == [dict(budget="decisions", used=1.0, limit=budgets.Limits().decisions)]


def test_a_used_up_decision_budget_ends_the_turn_in_words(desk, model):
    queue, log = model
    desk.client.post("/api/assistant/limits", json=dict(limits=dict(decisions=1)))
    queue.append(dict(kind="reply", text="First."))
    first = ask(desk, "Hello")
    queue.append(dict(kind="reply", text="Limit reached; raise it in Settings."))
    second = ask(desk, "Again", previous=first)
    # The limit is a result the model reads, like any other refusal.
    evidence = log[-1][0]["evidence"]
    assert evidence["code"] == "budget_exceeded" and evidence["reason"].startswith("This conversation's budget of model decisions")
    assert second["usage"][0]["used"] == 1.0


def test_an_approved_render_is_charged_and_reported(desk, model):
    queue, _ = model
    desk.client.post("/api/assistant/limits", json=dict(limits=dict(render_s=0.001)))
    queue.append(plan("separate/1"))
    request = ask(desk, "Remove music from this recording")
    preview = act(desk, request)  # approved: the soft render budget does not refuse it
    assert preview.get("audio"), preview
    used = {item["budget"]: item for item in preview["usage"]}
    assert used["render_s"]["used"] > used["render_s"]["limit"] and used["audio_s"]["used"] > 0
    assert used["decisions"]["used"] == 1  # the same conversation's ledger as the turn that proposed it
    text = json.dumps(preview["usage"])
    assert desk.store.root.as_posix() not in text and "test.split" not in text


@pytest.mark.skipif(not sandbox.available()[0], reason="no OS sandbox on this platform")
def test_run_code_is_charged_and_refused_when_program_time_is_used_up(desk, model, monkeypatch):
    queue, log = model
    monkeypatch.setattr(Director, "writes_code", property(lambda self: True))
    code = dict(kind="tool", name="run_code", arguments=dict(code="result = 1"))
    queue.extend([code, dict(kind="reply", text="Ran.")])
    first = ask(desk, "Compute something.")
    assert {item["budget"] for item in first["usage"]} >= {"code_s"}
    desk.client.post("/api/assistant/limits", json=dict(limits=dict(code_s=0.0001)))
    queue.extend([code, dict(kind="reply", text="Out of program time.")])
    ask(desk, "Compute again.", previous=first)
    refused = log[-1][0]["observations"][-1]
    assert refused["status"] == "refused" and refused["code"] == "budget_exceeded"
    assert refused["budget"] == "code_s" and refused["hard"] is False and refused["nothing_ran"]


def test_a_refusal_is_a_typed_result_with_public_facts():
    """A refusal reaches the model as a typed result with numbers and a host sentence, never a path or plugin."""
    exc = budgets.BudgetExceeded("render_s", 61, 60)
    facts = results.from_exception(exc).public()
    assert facts["reason"].startswith("This conversation has used its render time budget")
    assert "Settings" in facts["reason"] and facts["limit"] == 60


def test_an_approved_render_over_the_memory_ceiling_is_refused_with_its_sentence(desk, model):
    queue, _ = model
    desk.client.post("/api/assistant/limits", json=dict(limits=dict(memory_gb=0.1)))  # the stand-in needs 0.5 GB
    queue.append(plan("separate/1"))
    request = ask(desk, "Remove music from this recording")
    r = desk.client.post("/api/assistant/confirm", json=dict(token=request["token"]))
    while r.is_success and r.json().get("job"):
        r = desk.client.get("/api/assistant/jobs/" + r.json()["job"])
    assert r.status_code == 409 and "more model memory than this computer allows" in r.text


@pytest.mark.skipif(not sandbox.available()[0], reason="no OS sandbox on this platform")
def test_an_actions_form_is_never_charged_or_refused_by_assistant_budgets(desk, model, monkeypatch):
    # The assistant's ceilings: memory below the stand-in's need, and a free-disk floor no write could meet.
    desk.client.post("/api/assistant/limits", json=dict(limits=dict(memory_gb=0.1)))
    scoped = []
    original = budgets.charge

    def charge(kind, amount):
        if budgets.current() is not None:
            scoped.append(kind)
        return original(kind, amount)

    monkeypatch.setattr(budgets, "charge", charge)
    ctx = dict(workspace="timeline", project=desk.p.id, clip="c1")
    response = desk.client.post("/api/actions/preview", json=dict(context=ctx, message="Remove music",
                                                                  steps=[dict(op="separate/1")]))
    assert response.is_success, response.text
    preview = act(desk, response.json())  # the user's own form: approved, and never an assistant budget
    assert preview.get("audio") and "usage" not in preview, preview
    # No assistant scope was ever active around the form's work: nothing charged, nothing refused.
    assert scoped == []
