"""Music direction can propose an arc and nothing else."""

import json
from types import SimpleNamespace

import pytest

from kakapo import llm, llm_builtin
from kakapo.cinematic.direction import suggest
from kakapo.services import steps


def _choose(*answers):
    queue = list(answers)

    def complete(prompt, schema, max_tokens):
        assert "别怕" in prompt and max_tokens == 100
        assert schema["additionalProperties"] is False
        return json.dumps(queue.pop(0)), {}

    answer = suggest([("NARRATOR", "别怕"), ("A", "The lights are back on.")], complete)
    assert not queue
    return answer


def test_agreement_never_requests_a_third_pass_or_returns_pause_decisions():
    assert _choose(dict(mood="grief"), dict(event="loss", pause="bereavement", line="2")) == "grief"
    assert _choose(dict(mood="ordinary"), dict(event="ordinary", pause="no", line="1")) is None


def test_tie_break_and_abstention():
    event = dict(event="secret", pause="confession", line="1")
    assert _choose(dict(mood="urgency"), event, dict(music="revelation", bare=1)) == "revelation"
    assert _choose(dict(mood="urgency"), event, dict(music="release", bare=1)) is None
    assert _choose(dict(mood="grief"), dict(event="ordinary", pause="no", line="2"),
                   dict(music="grief", bare=0)) == "grief"


def test_untrusted_responses_cannot_place_effects_or_supply_free_text():
    assert _choose(dict(mood="grief", effect="bell"), dict(event="loss", pause="unknown", line="1")) is None
    assert _choose(None, {"foobar": "urgency"}) is None
    assert _choose(dict(mood=["grief"]), dict(event="decision", pause="no", line="1"),
                   dict(music="resolve", bare=True)) is None
    assert suggest([("A", "Hi"), ("B", "Hello")], lambda *a, **kw: ("{", {})) is None


def _plugin(monkeypatch, variant):
    plugin = SimpleNamespace(id="writer", variant=variant, manifest=SimpleNamespace(licence=SimpleNamespace(verified=False)))
    monkeypatch.setattr(llm, "_plugin", lambda: plugin)
    monkeypatch.setattr(llm, "_problem", lambda p: "")
    monkeypatch.setattr(steps, "chosen", lambda step: "writer")
    return plugin


@pytest.mark.parametrize("variant", [None, SimpleNamespace(backend="remote", network="none"),
                                     SimpleNamespace(backend="mlx", network="run")])
def test_cannot_choose_a_network_plugin(monkeypatch, variant):
    _plugin(monkeypatch, variant)
    assert llm.local_completion(SimpleNamespace(policy="personal", remote=True)) is None


def test_eligible_worker_is_pinned_before_reading_the_script(monkeypatch):
    plugin = _plugin(monkeypatch, SimpleNamespace(backend="mlx", network="setup"))
    monkeypatch.setattr(steps, "pool", lambda: SimpleNamespace(client=lambda p: SimpleNamespace(loaded=True)))
    monkeypatch.setattr(llm, "_on_worker", lambda p, *_: p)
    assert llm.local_completion(SimpleNamespace(policy="commercial-safe")) is None
    project = SimpleNamespace(policy="personal")
    answer = llm.local_completion(project)
    monkeypatch.setattr(steps, "chosen", lambda step: "changed")
    assert llm.local_completion(project) is None
    monkeypatch.setattr(llm, "_plugin", lambda: None)
    assert answer("hello", {}, max_tokens=10) is plugin


def test_personal_folder_is_pinned_and_never_claims_commercial_clearance(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "_plugin", lambda: None)
    monkeypatch.setattr(steps, "chosen", lambda step: None)
    monkeypatch.setattr(llm.config, "llm_path", lambda: tmp_path)
    monkeypatch.setattr(llm_builtin, "problem", lambda path: "")
    monkeypatch.setattr(llm_builtin, "loaded_path", lambda: tmp_path)
    monkeypatch.setattr(llm_builtin, "complete", lambda *a, **kw: kw["path"])
    assert llm.local_completion(SimpleNamespace(policy="commercial-safe")) is None
    answer = llm.local_completion(SimpleNamespace(policy="personal"))
    monkeypatch.setattr(llm.config, "llm_path", lambda: None)
    assert answer("hello", {}, max_tokens=10) == tmp_path
