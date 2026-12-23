"""The host and model share a pending preview, not its private approval or playback handles."""

import json

from kakapo.studio.conversation.director import Director
from kakapo.studio.conversation.planning import Args
from tests.scene_reader import reader
from tests.test_agent_loop import inspect
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_chapter_effects import REQUEST, story
from tests.test_conversation import act, ask
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book


def test_discuss_late_cues_and_return_to_the_exact_pending_preview(studio, desk, model, monkeypatch):
    story(studio, ["The door slammed."] + [f"They waited {i}." for i in range(22)] + ["站钟响了两声。", "They left."])
    read = reader({"The door slammed.": ("door", "slammed"), "站钟响了两声。": ("bell", "响了", 2)})
    monkeypatch.setattr(Director, "ask", lambda self, *a, **kw: read(*a, **kw))
    replies, calls = model
    replies.append(plan(dict(op="score", layers=["effects"])))
    draft = act(desk, book(desk, studio, REQUEST, line=None))
    assert len(calls) == 1
    assert "preview_items" not in calls[0][0]["tools"]["plan"]["operations"]
    replies.extend([inspect("preview_items"), dict(kind="reply", text="The bell has two strikes in the preview.")])
    reply = book(desk, studio, "Which cues are near the end?", draft, line=None)
    assert reply.get("resume") == "preview" and "token" not in reply
    frame = calls[-1][0]
    info = frame["draft"]
    assert info["mix_check"]["chapter"] == 1 and info["mix_check"]["end_s"] == 45
    levels = info["mix_check"]["layer_levels"]
    assert levels[0]["layer"] == "effects" and levels[0]["sampled_clips"] > 0
    assert info["preview_items"]["changes"] == 2
    cues = draft["auditions"]["items"][0]["cues"]
    details = frame["observations"][-1]["details"]
    assert len(details) == len(cues) and details[-1].endswith("Bell · 2/2")
    assert f"{cues[-1]['at']:.2f} s" in details[-1]
    assert "preview_items" in frame["tools"]["inspect"]["operations"]
    wire = json.dumps(frame)
    assert draft["token"] not in wire and not any(item["url"] in wire for item in draft["audio"])
    ctx = dict(studio.context, line=None, enhance="auto", playheadLine=1)
    resumed = desk.client.post("/api/assistant/resume", json=dict(turn=reply["turn"], context=ctx)).json()
    assert resumed["auditions"] == draft["auditions"] and resumed["audio"] == draft["audio"]
    act(desk, draft, status=409)
    act(desk, act(desk, resumed), undo=True)


def test_a_read_can_show_just_the_requested_chapter_without_executing_a_pace_edit(desk, studio, model):
    replies, calls = model
    replies.append(plan(dict(op="pace", direction="faster", percent=10)))
    draft = book(desk, studio, "Make all voices in this book 10% faster.", line=None, enhance="book")
    replies.extend([plan(dict(op="preview_items", first=2, chapter=2)), KEEP])
    report = book(desk, studio, "Which lines are affected there?", draft, line=None, enhance="book")
    assert report["resume"] == "preview" and "token" not in report
    assert len(report["details"]) == 3
    assert report["details"][0].startswith("Chapter 2 · line 2")
    assert report["details"][-1].startswith("Chapter 2 · line 4")
    assert calls[-1][0]["draft"]["preview_items"] == dict(kind="line", chapters=2, entries=8)
    assert report["details"] == calls[-1][0]["observations"][-1]["details"]
    assert "url" not in json.dumps(calls[-1][0]["observations"])
    act(desk, draft, status=409)


def test_only_public_report_details_survive_a_followup(desk, model):
    @desk.service.actions.action("show_sources", Args, group="library", description="Read library.", read_only=True)
    def show(chat, steps):
        return dict(action="show_sources", title="Library", detail="Library sources",
                    details=["Public example", "/Users/private/file.wav", "token: private", {"url": "private"}],
                    warning="https://private.invalid", discussion=True)

    replies, calls = model
    replies.extend([plan("show_sources"), KEEP, dict(kind="reply", text="Public example.")])
    report = ask(desk, "List library sources.")
    assert report["details"][0] == "Public example"
    ask(desk, "What was the example?", previous=report)
    history = calls[-1][0]["history"]
    assert "private" not in json.dumps(history)
    assert history[-1]["evidence"][0] == "Public example"
