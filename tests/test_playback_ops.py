"""Assistant navigation is local, non-writing, and bound to the active editor."""
import pytest

from tests.test_action_registry import actions, post
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import rows
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_conversation import ask, stamp
from tests.test_conversation import desk as desk


def context(desk):
    return dict(workspace="timeline", project=desk.p.id, clip="c1")


def test_playback_discovery_scope(desk, studio):
    book, project = studio.context, context(desk)
    specs = actions(desk, book)
    assert set(specs["seek_playback"]["parameters"]["properties"]) == {"seconds", "line", "cue"}
    assert specs["preview_speed"]["parameters"]["properties"]["rate"]["enum"] == [.85, 1, 1.05, 1.1, 1.15, 1.25, 1.5]
    assert "preview_speed" not in actions(desk, dict(book, line=None))
    assert "preview_speed" in actions(desk, dict(book, line=None, playheadLine=1))
    assert set(actions(desk, project)["seek_playback"]["parameters"]["properties"]) == {"seconds", "edge"}
    assert actions(desk, dict(project, clip=None))["seek_playback"]["parameters"]["required"] == ["seconds"]
    for ctx in (book, project):
        for changes in (dict(direct=True), dict(dirty=True), dict(workspace="review")):
            assert not {"preview_speed", "seek_playback"}.intersection(actions(desk, dict(ctx, **changes)))
        assert not {"preview_speed", "seek_playback"}.intersection(actions(desk, ctx, external=True))


@pytest.mark.parametrize("payload", [dict(rate=1.15), dict(rate=1), dict(cue=2), dict(line=3), dict(seconds=0)])
def test_typed_chapter_navigation_only_returns_local_coordinate(desk, studio, payload):
    before = rows(studio, 1)
    step = dict(op="preview_speed" if "rate" in payload else "seek_playback", **payload)
    result = post(desk, "preview", dict(studio.context, lang="zh"), steps=[step])
    assert result["action"] == "playback" and result["playback"] == payload
    assert not result.get("command") and not result.get("token") and "导出" in result["detail"]
    assert rows(studio, 1) == before


@pytest.mark.parametrize("payload", [dict(seconds=0), dict(seconds=2.125), dict(edge="end")])
def test_model_and_form_return_same_transport_command_without_edits(desk, model, payload):
    before = stamp(desk)
    step = dict(op="seek_playback", **payload)
    queue, _ = model
    queue.append(plan(step))
    answer = ask(desk, "Go there on the timeline")
    result = post(desk, "preview", context(desk), steps=[step])
    assert answer["action"] == result["action"] == "playback"
    assert answer["playback"] == result["playback"] == payload
    assert not result.get("token") and stamp(desk) == before


@pytest.mark.parametrize("args,status", [
    (dict(rate=True), 422), (dict(rate=1.18), 422), (dict(rate=1.25, line=3), 422),
    (dict(line=0), 422), (dict(cue=1.2), 422), (dict(seconds=-1), 422), (dict(command="pause"), 422),
    (dict(seconds=3, cue=1), 409), ({}, 409),
])
def test_no_programs_or_ambiguous_coordinates(desk, studio, args, status):
    step = dict(op="preview_speed" if "rate" in args else "seek_playback", **args)
    post(desk, "preview", studio.context, status, steps=[step])


def test_project_target_validation(desk):
    for args, status in [(dict(seconds=6), 409), (dict(edge="tip"), 422), (dict(cue=1), 422)]:
        post(desk, "preview", context(desk), status, steps=[dict(op="seek_playback", **args)])
