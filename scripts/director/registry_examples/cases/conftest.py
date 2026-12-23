"""Replay original tool labels through the public discovery, form and chat APIs.

These cases run explicitly via pytest in a disposable workspace. Only model-facing
frames, versioned schemas, labels and non-sensitive assertions may leave the fixture.
"""
from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path

import pytest

from kakapo.action_schema import versioned
from kakapo.studio.conversation import agent
from kakapo.studio.conversation.director import Director
from tests import conftest as fixtures

one_request_at_a_time = fixtures.one_request_at_a_time


def send(desk, url, **payload):
    r = desk.client.post("/api/" + url, json=payload)
    assert r.status_code == 200, (url, r.status_code, r.text[:280])
    return r.json()


def _commands(desk, ctx, busy):
    """Match actual editor state before looking at any expected answer."""
    source = os.getenv("STUDIO_CASE_CONTROLS")
    if not source or ctx.get("dirty") or ctx.get("direct") or ctx.get("voice"):
        return []
    if ctx.get("rangeStart") is not None or ctx.get("startLine") or ctx.get("enhance") not in (None, "auto"):
        return []
    captures = json.loads(Path(source).read_text(encoding="utf-8"))
    workspace = ctx.get("workspace", "studio")
    name = None
    if workspace == "timeline" and ctx.get("clip"):
        project = desk.store.load(ctx["project"])
        clip = project.clip(ctx["clip"])
        track = project.track(clip.track)
        if clip.kind != "audio" or not clip.take or track.extra.get("locked"):
            return []
        transcript = clip.checks.get("transcript") or {}
        name = "selected" if transcript.get("segments") else track.kind
    matching = [
        sample["controls"] for sample in captures
        if sample["workspace"] == workspace
        and (sample["name"] == "busy") == busy
        and (not name or sample["name"] == name)
        and all(sample[k] == bool(ctx.get(k)) for k in ("clip", "book", "project", "line", "reviewSession"))
    ]
    assert len(matching) <= 1, (workspace, name, "Ambiguous editor state")
    if busy or ctx.get("reviewSession"):
        assert matching, "Missing active job or review fixture"
    return matching[0] if matching else []


@pytest.fixture
def record(desk, monkeypatch):
    # Pytest can otherwise put the calling checkout's pythonpath before the archive.
    for module, folder in ((agent, "src"), (fixtures, "tests")):
        assert Path(module.__file__).resolve().is_relative_to(Path.cwd() / folder), "The replay loaded another checkout"
    monkeypatch.setattr(Director, "palette", lambda *args, **kwargs: None)

    def forbidden(*args, **kwargs):
        raise AssertionError("A scripted case requested live model inference")

    monkeypatch.setattr(Director, "complete", forbidden)
    native = None
    original = Director.assistant_turn
    if os.getenv("STUDIO_CASE_FUNCTIONS"):
        from function_provider import FunctionProvider

        from kakapo import llm

        native = FunctionProvider()
        for role in ("assistant_completion", "local_completion", "reviewer_completion"):
            monkeypatch.setattr(llm, role, lambda project: native)
    else:
        monkeypatch.setattr(Director, "available", property(lambda self: True))

    def case(ctx, family, step, en, zh, *, split="train", verify=None, busy=False):
        assert split in {"train", "eval"}
        control = step[3:] if isinstance(step, str) and step.startswith("ui.") else None
        steps = step if isinstance(step, list) else [step]
        if control:
            answer = dict(kind="tool", name="control", arguments=dict(command=control))
        elif isinstance(step, dict) and "kind" in step:
            answer = step
        else:
            answer = dict(kind="tool", name="plan", arguments=dict(steps=steps))
        planning = answer.get("name") == "plan"
        for lang, message in (("en", en), ("zh", zh)):
            offered_answer = answer
            if answer["kind"] != "tool":
                offered_answer = dict(answer, text=answer["text"][lang])
            context = {**ctx, "lang": lang}
            if context.get("book") and not context.get("project") and not context.get("direct"):
                context.setdefault("enhance", "auto")
            selections = _commands(desk, context, busy)
            if control:
                assert control in selections, (control, "Run registry_examples/run.py to verify this editor state.")
            menu = send(desk, "actions/list", context=context)
            public = versioned(menu["actions"])
            assert public["schema_hash"] == menu["schema_hash"]
            frames = []

            def choose(frame):
                if frame.get("phase") == "review":
                    assert frame.get("observations", {}).get("status") not in {"render_failed", "unavailable"}
                    return dict(kind="reply", text="Keep this preview for listening.")
                if frames and frame.get("observations"):
                    # Validate the feedback path without labelling a second
                    # synthetic answer as another training or evaluation case.
                    observation, = frame["observations"]
                    assert planning and len(steps) == 1
                    assert frames[0]["tools"]["plan"]["operations"][steps[0]["op"]]["read_only"]
                    assert observation["query"]["step"]["op"] == steps[0]["op"]
                    assert observation.get("status") != "unavailable"
                    return dict(kind="reply", text="Report attached." if lang == "en" else "已附上检查结果。")
                assert not frames, ("additional model request", family, message)
                frames.append(frame)
                return deepcopy(offered_answer)

            diagnostics = {}

            def turn(self, frame, schema):
                first = not frames
                decision = choose(frame)
                if first and os.getenv("STUDIO_CASE_WIRE"):
                    # Capture the actual decoding contract, never infer it from the form.
                    required = {}
                    for variant in schema["anyOf"]:
                        fields = variant["properties"]
                        if fields.get("name", {}).get("enum") == ["plan"]:
                            for step_schema in fields["arguments"]["properties"]["steps"]["items"]["anyOf"]:
                                name, = step_schema["properties"]["op"]["enum"]
                                required[name] = [k for k in step_schema["required"] if k != "op"]
                    diagnostics["wire_required"] = required
                if not native:
                    if first:
                        self.calls += 1
                        self.produced = True
                    return decision
                native.start(decision)
                result = original(self, frame, schema)
                if first:
                    diagnostics["searches"] = len(native.model.searched)
                return result

            monkeypatch.setattr(Director, "assistant_turn", turn)
            if planning:
                offered = {x["id"] for x in menu["actions"]}
                assert all(s["op"] in offered for s in steps), (family, steps, sorted(offered))
                form = send(desk, "actions/preview", context=context, steps=steps,
                            revision=menu["revision"], message=message)
            card = send(desk, "assistant", context=context, message=message, controls=selections)
            key = (family, message, card.get("action"), card.get("title"), card.get("detail"), card.get("details"))
            assert len(frames) == 1 and card.get("used") == "model", key
            frame, = frames
            assert frame["contract"] == agent.VERSION and frame["user"] == message
            if planning:
                visible = frame["tools"]["plan"]["operations"]
                # The exporter checks the model-only primitives and rejects any other extras.
                assert offered <= visible.keys(), (key, "missing from model", offered - visible.keys())
                assert all(s["op"] in visible for s in steps), (key, "not offered to model", steps)
                for s in steps:
                    if s["op"] == "edit_clip_phrase":
                        selected = [r for r in frame["reference"]["clips"] if r["selected"]]
                        assert len(selected) == 1 and s["phrase"] in selected[0]["text"]
                for field in ("action", "command", "commandArgs", "confirm", "scope", "clip", "project",
                              "playback", "chapters", "queueRevision", "auditionRequired"):
                    assert card.get(field) == form.get(field), (key, field, card.get(field), form.get(field))
                assert not card.get("undo") and not form.get("undo"), (key, "applied without approval")
                assert card["action"].split("-")[-1] not in {"clarify", "unavailable", "discussion", "unsupported", "error"}, key
                assert bool(card.get("token")) == bool(form.get("token")), key
            if control:
                assert control in frame["tools"]["control"]["commands"]
                assert card["action"] == "control" and card["command"] == control, key
            if offered_answer["kind"] != "tool":
                assert card["detail"] == offered_answer["text"] and not card.get("token"), key
            if verify:
                verify(card)
            if filename := os.getenv("STUDIO_CASE_ROWS"):
                sample = dict(family=family, split=split, lang=lang, menu=public, frame=frame, answer=offered_answer,
                              stage=card["action"], confirmation=bool(card.get("token")), command=card.get("command"))
                sample.update(diagnostics)
                with Path(filename).open("a", encoding="utf-8") as output:
                    print(agent.data(sample), file=output)
    return case
