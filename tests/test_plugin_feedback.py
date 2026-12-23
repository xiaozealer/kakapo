"""Scripted tools, disposable projects and protocol replies. No model or playback."""
import json

import pytest

from kakapo.runtime import protocol, recovery
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_function_calls import provider as provider
from tests.test_pool import make_registry


def cue(seconds, *, op="sfx/1", name="Test Effects"):
    return plan(dict(op=op, model=name, prompt="Low distant chimes", dur_s=seconds, start_s=0))


@pytest.mark.parametrize("op,provider,name", [("sfx/1", "test.sfx", "Test Effects"), ("music/1", "test.music", "Test Music")])
def test_registry_limits_reach_planner_and_correct_before_running(desk, model, studio, tmp_path, op, provider, name):
    executor = studio.workflow.plans
    manifest = tmp_path / "work/plugins" / provider / "plugin.toml"
    manifest.write_text(manifest.read_text().replace("[[op]]", '[[op]]\nauto = false\nmax_s = 3.5\nlanguages = ["en"]'))
    executor.registry = make_registry(tmp_path)
    queue, calls = model
    queue.extend([cue(n, op=op, name=name) for n in (9, 3)])
    before = stamp(desk)
    card = ask(desk, "用这个模型试听一段短音频")
    limits = calls[0][0]["model_controls_by_operation"][op][name]
    assert limits["max_s"] == 3.5 and limits["languages"] == ["en"] and "explicit" in limits["selection"]
    failure = calls[1][0]["rejected"][-1]
    assert failure["code"] == "model_unavailable" and failure["constraints"] == limits and failure["nothing_ran"]
    assert card["token"] and "dur_s=3.0" in str(card["details"])
    assert not executor.jobs and stamp(desk) == before


@pytest.mark.parametrize("batch", [True, False])
def test_unadvertised_limit_replans_once_and_waits_for_new_approval(desk, model, studio, monkeypatch, batch):
    queue, calls = model
    queue.extend([cue(7), cue(2)])
    before = stamp(desk)
    runs = []
    pool = studio.workflow.plans.pool
    original = pool.run

    def fail_first(plugin, op, items, **kw):
        runs.append(items[0]["dur_s"])
        if len(runs) > 1:
            return original(plugin, op, items, **kw)
        err = protocol.Invalid("/private/SECRET recording", dict(reason="too_long", most_s=2.5, log="SECRET"))
        if batch:
            raise err
        return {"items": [{"ok": False, "error": err.to_error()}]}

    monkeypatch.setattr(pool, "run", fail_first)
    first = ask(desk, "Try a brief chime")
    revised = act(desk, first)
    result = calls[1][0]["rejected"][-1]
    assert result["status"] == "failed" and result["calls"][0]["dur_s"] == 7
    assert result["worker"] == dict(code="invalid", reason="too_long", limits={"most_s": 2.5})
    assert "SECRET" not in json.dumps([calls, revised])
    assert "2.5" in revised["warning"] and revised["token"] != first["token"]
    assert stamp(desk) == before and runs == [7]
    act(desk, first, status=409)
    queue.append(KEEP)
    rendered = act(desk, revised)
    assert rendered["audio"] and runs == [7, 2] and stamp(desk) == before


def test_only_protocol_codes_and_bounded_numbers_are_public():
    error = protocol.WorkerError("secret", {"reason": ["secret"], "most_s": float("nan"), "max_s": True,
                                           "minimum": -1, "max_items": 10 ** 400, "private": "secret"}, "secret")
    assert recovery.problem(error) == {"code": "failed", "limits": {"minimum": -1}}
    assert recovery.problem(protocol.Cancelled()) is None


def test_automatic_selection_returns_limits_when_no_installed_model_fits(desk, model, studio, tmp_path):
    manifest = tmp_path / "work/plugins/test.music/plugin.toml"
    manifest.write_text(manifest.read_text().replace("[[op]]", '[[op]]\nmax_s = 12'))
    executor = studio.workflow.plans
    executor.registry = make_registry(tmp_path)
    queue, calls = model
    queue.extend(plan(dict(op="music/1", prompt="Slow waltz", dur_s=n, start_s=0)) for n in (18, 9))
    result = ask(desk, "Try a short intro")
    assert result["token"] and not executor.jobs
    assert calls[1][0]["rejected"][-1]["constraints_by_model"]["Test Music"]["max_s"] == 12


@pytest.mark.parametrize("repeat", [True, False])
def test_recovery_stops_on_duplicate_or_second_failure(desk, model, studio, monkeypatch, repeat):
    def fail(*args, **kwargs):
        raise protocol.Unsupported("private details")

    monkeypatch.setattr(studio.workflow.plans.pool, "run", fail)
    queue, calls = model
    queue.extend([cue(6), cue(6 if repeat else 4)])
    before = stamp(desk)
    first = ask(desk, "Try a short transition")
    if repeat:
        act(desk, first, status=409)
    else:
        revised = act(desk, first)
        act(desk, revised, status=409)
    assert len(calls) == 2 and stamp(desk) == before


def test_chapter_worker_limit_can_be_revised_without_applying(desk, model, studio, monkeypatch):
    from tests.test_chapter_effects import STORY, story
    from tests.test_conversation_dialogue import book

    def fail(*args, **kwargs):
        raise protocol.Invalid("private details", dict(reason="too_long", max_s=1))

    story(studio, STORY)
    monkeypatch.setattr(studio.workflow.plans.pool, "run", fail)
    queue, calls = model
    queue.extend(plan(dict(op="cues", cues=[dict(line=1, sound="birds singing", quote="chirping", dur_s=n)]))
                 for n in (1.5, .5))
    first = book(desk, studio, "按情节加音效", line=None)
    second = act(desk, first)
    assert calls[1][0]["rejected"][-1]["worker"]["limits"] == {"max_s": 1}
    assert second["token"] != first["token"] and len(studio.workflow.plans.jobs) == 1


def test_native_tools_receive_failure_and_pause_even_in_autonomous_mode(desk, studio, provider, sfx, monkeypatch):
    from kakapo.action_schema import function_name
    from tests.test_assistant_modes import ask as run
    from tests.test_assistant_modes import wait
    from tests.test_function_calls import call, response

    def fail(*args, **kwargs):
        raise protocol.Invalid("private notes", {"most_s": 1.2})

    monkeypatch.setenv("KAKAPO_TOOL_DISCOVERY", "off")
    monkeypatch.setattr(studio.workflow.plans.pool, "run", fail)
    queue, sent = provider
    queue.extend(response(call(function_name("sfx/1"), dict(model="Test Effects", prompt="Drum roll", dur_s=n, start_s=0)))
                 for n in (2, 1))
    reply = wait(desk, run(desk, "Try drums", mode="autonomous", session="new"))
    assert reply.get("token") and not reply.get("audio"), reply
    assert len(sent) == 2 and len(studio.workflow.plans.jobs) == 1
    messages = sent[-1]["messages"]
    failure = next(json.loads(m["content"]) for m in messages if m["role"] == "tool")
    assert failure["worker"]["limits"]["most_s"] == 1.2 and "private notes" not in str(messages)


def test_provider_specific_ranges_in_a_shared_menu(desk, model, studio, tmp_path):
    from tests.test_assistant_model_options import configure
    from tests.test_pool import install_plugins

    folder = install_plugins(tmp_path, ("test.b", "test.music", []))
    second = folder / "test.b/plugin.toml"
    second.write_text(second.read_text().replace("Test Music", "Other Music"))
    configure(tmp_path / "work/plugins/test.music", maximum=5)
    configure(tmp_path / "work/plugins/test.b", minimum=8, maximum=14)
    studio.workflow.plans.registry = make_registry(tmp_path)
    queue, calls = model
    queue.extend(plan(dict(op="music/1", model="Test Music", prompt="Harp", dur_s=5, setting_steps=n)) for n in (10, 4))
    card = ask(desk, "Play a short piece")
    assert card.get("token") and not studio.workflow.plans.jobs, card
    assert calls[1][0]["rejected"][-1]["settings_by_model"] == {
        "Test Music": {"steps": {"type": "integer", "minimum": 1, "maximum": 5}}}
