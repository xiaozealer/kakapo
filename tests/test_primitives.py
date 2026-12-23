"""General tools with handles: reads return handles, draft tools build one timeline draft with one approval."""

import json
from collections import deque
from types import SimpleNamespace

import pytest

from kakapo import llm
from kakapo.project.store import HIDDEN, LOCKED
from kakapo.studio.conversation import function_calls, handles, primitives
from kakapo.studio.conversation.director import Director
from kakapo.studio.conversation.planning import Caller
from tests.test_assistant_books import studio as studio
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import _available


def call(name, args):
    return dict(type="function", function=dict(name=name, arguments=args))


def response(*calls, text=""):
    return dict(role="assistant", content=text, tool_calls=list(calls))


@pytest.fixture
def native(desk, monkeypatch):
    """A scripted native function-calling model. An entry may be a function of the request it answers.

    After a proposal the model is asked once more for its message; an empty queue answers in text.
    """
    queue, sent = deque(), []

    def tool_chat(**kwargs):
        sent.append(json.loads(json.dumps(kwargs)))
        item = queue.popleft() if queue else response(text="Keep this preview.")
        return item(kwargs) if callable(item) else item

    monkeypatch.setattr(Director, "available", _available)
    monkeypatch.setattr(llm, "local_completion", lambda project: SimpleNamespace(tool_chat=tool_chat))
    return queue, sent


def results(request):
    return [json.loads(m["content"]) for m in request["messages"] if m["role"] == "tool"]


def record(result, alias):
    return next(r for r in result["records"] if r["alias"] == alias)


def handle(desk, kind, ident):
    return handles.make(kind, ident, handles.project_revision(desk.store.load(desk.p.id)))


def drafted(desk, card, kind, ident):
    """A handle as reads show it while this card's draft is pending: at the draft's own revision."""
    draft = desk.service.turns._entries[card["turn"]][2].state["draft"]
    return handles.make(kind, ident, handles.project_revision(draft.after))


def names(request):
    return [tool["function"]["name"] for tool in request["tools"]]


def test_handles_round_trip_and_staleness(desk, native):
    queue, sent = native
    queue.extend([
        response(call("studio_list", {})),
        lambda req: response(call("studio_list", {"handle": record(results(req)[-1], "Interview")["handle"]})),
        lambda req: response(call("studio_read", {"handle": results(req)[-1]["records"][0]["handle"]}),
                             call("studio_measure", {"handle": results(req)[-1]["records"][0]["handle"]})),
        response(text="Read."),
    ])
    before = stamp(desk)
    ask(desk, "What is on the timeline?")
    tracks, clips, (read, measured) = results(sent[1]), results(sent[2])[-1:], results(sent[3])[-2:]
    assert [r["alias"] for r in tracks[0]["records"]] == ["Interview", "Theme", "Room tone"]
    clip, = clips[0]["records"]
    assert clip["handle"] == handle(desk, "clip", "c1") and clip["start_s"] == 1.125 and clip["pan"] == -.2
    props = read["records"][0]
    assert props["handle"] == clip["handle"] and props["trim_start_s"] == .6 and props["fade_out_s"] == .3
    assert props["editable"]["gain_db"] == {"type": "number", "minimum": -60, "maximum": 24}
    assert "mute" not in props["editable"]
    assert -27 < measured["records"][0]["peak_dbfs"] < -25 and measured["records"][0]["seconds"] > 3
    assert stamp(desk) == before

    # The saved project changes: a read with a handle from before reads the clip as it is now, with a fresh
    # handle and a note; an edit with it is refused as stale. Unknown ids are refused too.
    old = clip["handle"]
    desk.store.change_track(desk.p.id, "t2", name="Score")
    queue.extend([response(call("studio_read", {"handle": old}),
                           call("studio_read", {"handle": handle(desk, "clip", "c99")})),
                  response(call("studio_read", {"handle": "c1"})),
                  response(call("studio_set", {"handle": old, "gain_db": -3})),
                  response(text="Changed.")])
    ask(desk, "Read it again")
    fresh, unknown, malformed = results(sent[-2])[-3:]
    stale = results(sent[-1])[-1]
    assert fresh["records"][0]["handle"] == handle(desk, "clip", "c1") != old
    assert "earlier revision" in fresh["view"]["handles"]
    assert stale["code"] == "stale_handle" and stale["nothing_ran"]
    assert unknown["code"] == "unknown_handle"
    assert malformed["status"] == "invalid"
    assert "c99" not in json.dumps(unknown)


def test_set_refuses_undeclared_and_out_of_range_properties(desk, native):
    queue, sent = native
    clip, project = handle(desk, "clip", "c1"), handle(desk, "project", desk.p.id)
    queue.extend([response(call("studio_set", {"handle": clip, "mute": True})),
                  response(call("studio_set", {"handle": clip, "gain_db": 40})),
                  response(call("studio_set", {"handle": project, "gain_db": -3})),
                  response(text="Nothing changed.")])
    before = stamp(desk)
    card = ask(desk, "Mute this clip")
    undeclared, out_of_range, wrong_kind = (results(sent[i])[-1] for i in (1, 2, 3))
    assert undeclared["code"] == "not_editable" and undeclared["status"] == "refused"
    assert out_of_range["status"] == "invalid"
    assert wrong_kind["code"] == "not_editable"
    assert "token" not in card and stamp(desk) == before


def test_several_primitives_build_one_draft_and_one_approval(desk, native):
    queue, sent = native
    before = stamp(desk)
    queue.append(response(call("studio_set", {"handle": handle(desk, "clip", "c1"), "gain_db": -3}),
                          call("studio_place", {"handle": handle(desk, "clip", "c3"), "start_s": 2.0}),
                          call("studio_set", {"handle": handle(desk, "track", "t2"), "mute": True}),
                          call("studio_timeline_clip", {"pan": .5})))
    card = ask(desk, "Lower the interview, move the room tone, mute the music and pan this right.", clip="c1")
    assert card["token"] and len(card["details"]) == 4 and stamp(desk) == before

    # A follow-up extends the pending draft: one new approval for every change; the old one is retired.
    queue.append(response(call("studio_set", {"handle": drafted(desk, card, "clip", "c2"), "gain_db": -6})))
    stacked = ask(desk, "Also lower the theme.", previous=card)
    assert stacked["token"] and len(stacked["details"]) == 5
    act(desk, card, status=409)
    done = act(desk, stacked)
    p = desk.store.load(desk.p.id)
    assert p.clip("c1").gain_db == -3 and p.clip("c1").pan == .5 and p.clip("c2").gain_db == -6
    assert p.clip("c3").placement["start_s"] == 2.0 and p.track("t2").mute
    act(desk, done, undo=True)
    assert stamp(desk) == before


def test_remove_by_handle_asks_to_remove_from_the_timeline(desk, native):
    queue, _ = native
    before = stamp(desk)
    queue.append(response(call("studio_remove", {"handle": handle(desk, "clip", "c3")})))
    card = ask(desk, "Remove the room tone.", clip=None)
    assert card["confirm"] == "Remove from timeline"
    done = act(desk, card)
    assert "c3" not in desk.store.load(desk.p.id).clips
    act(desk, done, undo=True)
    assert stamp(desk) == before


def test_locked_and_hidden_tracks_refuse(desk, native):
    queue, sent = native
    p = desk.store.load(desk.p.id)
    p.track("t2").extra[LOCKED] = "Managed elsewhere"
    p.track("t3").extra[HIDDEN] = True
    desk.store.save(p)
    before = stamp(desk)
    attempts = [call("studio_set", {"handle": handle(desk, "track", "t2"), "gain_db": -3}),
                call("studio_set", {"handle": handle(desk, "clip", "c2"), "gain_db": -3}),
                call("studio_remove", {"handle": handle(desk, "track", "t2")}),
                call("studio_place", {"handle": handle(desk, "clip", "c1"), "start_s": 1,
                                      "track": handle(desk, "track", "t2")})]
    queue.extend([response(call("studio_list", {}), call("studio_read", {"handle": handle(desk, "track", "t3")})),
                  *(response(attempt) for attempt in attempts), response(text="Those are protected.")])
    card = ask(desk, "Change the music and the room tone.", clip=None)
    listed, hidden = results(sent[1])
    assert [r["alias"] for r in listed["records"]] == ["Interview", "Theme"]
    assert record(listed, "Theme")["locked"] and "editable" not in str(listed)
    assert hidden["code"] == "unknown_handle"
    codes = [results(request)[-1].get("code") for request in sent[2:]]
    assert codes == ["protected"] * 4
    assert "token" not in card and stamp(desk) == before


def test_a_recipe_and_primitives_share_one_draft(desk, native):
    queue, _ = native
    before = stamp(desk)
    sound = dict(source="synth", prompt="sin(440*pi*t)*exp(-2*t)", dur_s=.3, start_s=.2)
    queue.append(response(call("studio_arrange_audio", {"events": [sound]})))
    card = ask(desk, "Add a soft chime.", clip=None)
    draft = act(desk, card)
    assert draft["token"] and stamp(desk) == before
    queue.append(response(call("studio_set", {"handle": drafted(desk, draft, "clip", "c1"), "gain_db": -4})))
    both = ask(desk, "And lower the interview.", clip=None, previous=draft)
    assert both["token"] and len(both["details"]) == 2, both
    act(desk, draft, status=409)
    done = act(desk, both)
    p = desk.store.load(desk.p.id)
    assert p.clip("c1").gain_db == -4 and len(p.clips) == 4
    act(desk, done, undo=True)
    assert stamp(desk) == before


def test_tool_list_is_fixed_for_the_session(desk, native, monkeypatch):
    monkeypatch.setenv("KAKAPO_TOOL_DISCOVERY", "off")
    queue, sent = native
    queue.extend([response(text="One."), response(text="Two.")])
    first = ask(desk, "What can I do?")
    second = ask(desk, "And now?", previous=first)
    # The tool part of the prompt is byte-identical across turns with the same selection.
    assert json.dumps(sent[0]["tools"]) == json.dumps(sent[1]["tools"])
    assert {"studio_list", "studio_set", "studio_timeline_clip"} <= set(names(sent[0]))

    # Another selection keeps the same list in the same order; a tool that cannot run there is refused.
    queue.extend([response(call("studio_timeline_clip", {"gain_db": -3})), response(text="Select a clip first.")])
    moved = desk.client.post("/api/assistant", json=dict(
        context={"workspace": "timeline", "project": desk.p.id}, message="Lower it.", historyFrom=second["turn"]))
    third = moved.json()
    assert names(sent[2])[:len(names(sent[0]))] == names(sent[0])
    refused, = results(sent[3])
    assert refused["code"] == "unavailable_here" and refused["nothing_ran"]
    assert "token" not in third

    # A fresh conversation starts its own list.
    queue.append(response(text="Fresh."))
    ask(desk, "Hello", clip=None)
    assert "studio_timeline_clip" not in names(sent[4])


def test_native_function_calling_replays_primitives(desk, native):
    queue, sent = native
    target = handle(desk, "clip", "c2")
    queue.extend([response(call("studio_read", {"handle": target})),
                  response(call("studio_set", {"handle": target, "pan": 3})),
                  response(text="Pan must be between -1 and 1.")])
    ask(desk, "Read the theme and pan it far right.", clip=None)
    attempts = [m for m in sent[2]["messages"] if m.get("tool_calls")]
    assert [[c["function"]["name"] for c in m["tool_calls"]] for m in attempts] == [["studio_read"], ["studio_set"]]
    assert json.loads(attempts[0]["tool_calls"][0]["function"]["arguments"]) == {"handle": target}
    read, refused = results(sent[2])
    assert read["records"][0]["handle"] == target and refused["status"] == "invalid"


def test_only_the_model_gets_general_tools():
    model = SimpleNamespace(caller=Caller.RULES, model=object())
    assert primitives.offered(model)
    for origin in (Caller.FORM, Caller.EXTERNAL):
        assert not primitives.offered(SimpleNamespace(caller=origin, model=object()))
    assert not primitives.offered(SimpleNamespace(ctx={}))


def test_handles_parse_strictly():
    assert str(handles.parse("clip:c1@0123abcd")) == "clip:c1@0123abcd"
    for bad in ("clip:c1", "clip:c1@XYZ", "file:/etc/passwd@0123abcd", "clip:../x@0123abcd", "", None):
        with pytest.raises(ValueError):
            handles.parse(bad)
    with pytest.raises(ValueError, match="track"):
        handles.parse("clip:c1@0123abcd", ("track",))


def test_fixed_list_appends_and_updates_in_place():
    tool = lambda name, text="x": dict(type="function", function=dict(name=name, description=text, parameters={}))
    session = "test-fixed-list"
    shown, unavailable = function_calls.fixed(session, [tool("a"), tool("b")])
    assert [t["function"]["name"] for t in shown] == ["a", "b"] and not unavailable
    shown, unavailable = function_calls.fixed(session, [tool("c"), tool("a", "y")])
    assert [t["function"]["name"] for t in shown] == ["a", "b", "c"] and unavailable == {"b"}
    assert shown[0]["function"]["description"] == "y"
    assert function_calls.fixed(None, [tool("z")]) == ([tool("z")], set())




def test_book_chapters_and_lines_have_handles(desk, studio, native):
    from tests.test_conversation_dialogue import book

    queue, sent = native
    queue.extend([
        response(call("studio_list", {})),
        lambda req: response(call("studio_list", {"handle": results(req)[-1]["records"][0]["handle"]})),
        lambda req: response(call("studio_read", {"handle": results(req)[-1]["records"][1]["handle"]})),
        response(text="Read."),
    ])
    book(desk, studio, "What does the second line say?", line=None)
    chapters, lines, line = (results(sent[i])[-1] for i in (1, 2, 3))
    assert chapters["records"][0]["handle"].startswith("chapter:1@")
    assert lines["records"][1]["handle"].startswith("line:") and lines["records"][1]["line"] == 2
    assert line["records"][0]["handle"] == lines["records"][1]["handle"] and line["records"][0]["text"]
    assert not {"studio_set", "studio_place", "studio_remove"} & set(names(sent[0]))


def test_takes_are_named_by_clip_and_number(desk, native):
    queue, sent = native
    queue.extend([response(call("studio_list", {"handle": handle(desk, "clip", "c1")})),
                  lambda req: response(call("studio_read", {"handle": results(req)[-1]["records"][0]["handle"]})),
                  response(text="One take.")])
    ask(desk, "Which takes are there?")
    takes, take = results(sent[1])[-1], results(sent[2])[-1]
    assert takes["records"][0]["handle"] == handle(desk, "asset", "c1.1") and takes["records"][0]["chosen"]
    assert take["records"][0]["clip"] == handle(desk, "clip", "c1")
    key = desk.store.load(desk.p.id).clip("c1").take
    assert key not in json.dumps([takes, take])


def test_split_and_rename_by_handle(desk, native):
    queue, _ = native
    before = stamp(desk)
    queue.append(response(call("studio_split", {"handle": handle(desk, "clip", "c3"), "offset_s": 1.5}),
                          call("studio_set", {"handle": handle(desk, "track", "t3"), "name": "Air", "position": 1}),
                          call("studio_set", {"handle": handle(desk, "project", desk.p.id), "name": "Desk two"})))
    card = ask(desk, "Split the room tone, rename its track and the project.", clip=None)
    done = act(desk, card)
    p = desk.store.load(desk.p.id)
    assert len(p.track("t3").clips) == 2 and p.tracks[0].name == "Air" and p.name == "Desk two"
    act(desk, done, undo=True)
    assert stamp(desk) == before


def test_a_removal_among_other_edits_keeps_the_removal_confirmation(desk, native):
    queue, _ = native
    before = stamp(desk)
    queue.append(response(call("studio_set", {"handle": handle(desk, "clip", "c1"), "gain_db": -3}),
                          call("studio_remove", {"handle": handle(desk, "clip", "c3")})))
    card = ask(desk, "Lower the interview and drop the room tone.", clip=None)
    assert card["confirm"] == "Remove from timeline"
    assert any("Remove clip" in line for line in card["details"]), card["details"]
    # A follow-up that only sets a gain still carries the pending removal, and its confirmation.
    queue.append(response(call("studio_set", {"handle": drafted(desk, card, "clip", "c2"), "gain_db": -6})))
    stacked = ask(desk, "Also lower the theme.", previous=card, clip=None)
    assert stacked["confirm"] == "Remove from timeline" and stamp(desk) == before


def _staged(desk, studio, step, **ctx):
    from kakapo.studio.conversation.preview import Edit
    from kakapo.studio.conversation.timeline_ops import _Draft

    p = ctx.pop("project", None) or desk.store.load(desk.p.id)
    chat = SimpleNamespace(t=lambda en, zh: en, ctx=dict(project=p.id, lang="en", **ctx), project=p, studio=studio)
    edit = Edit(studio, p, chat.t)
    rev = handles.project_revision(p)
    step = {k: handles.make(*v, rev) if isinstance(v, tuple) else v for k, v in step.items()}
    return primitives.stage(edit, _Draft(edit), chat, step, title="Remove")


def test_remove_reaches_only_what_delete_track_and_delete_clip_reach(desk, studio):
    from kakapo import book_project
    from kakapo.project.model import ProjectError

    # A fixed clip selection: never its whole track, never another clip.
    with pytest.raises(ProjectError) as refused:
        _staged(desk, studio, dict(op="remove", handle=("track", "t1")), clip="c1", _fixed_selection="clip")
    assert refused.value.feedback["code"] == "protected"
    assert _staged(desk, studio, dict(op="remove", handle=("clip", "c1")), clip="c1", _fixed_selection="clip")
    # A chapter's timeline: clips may go, whole tracks stay, as with delete_track.
    p = desk.store.load(desk.p.id)
    p.kind = book_project.KIND
    with pytest.raises(ProjectError):
        _staged(desk, studio, dict(op="remove", handle=("track", "t2")), project=p, clip=None)
    # A direct selection gets no removals at all.
    with pytest.raises(ProjectError):
        _staged(desk, studio, dict(op="remove", handle=("clip", "c3")), clip=None, direct=True)
    # The open project, unconstrained, may remove a track.
    assert _staged(desk, studio, dict(op="remove", handle=("track", "t3")), clip=None)


def test_a_tool_unavailable_here_keeps_no_earlier_selection_text():
    tool = lambda name, text, speakers=(): dict(type="function", function=dict(
        name=name, description=text, parameters={"type": "object", "properties": {"speaker": {"enum": list(speakers)}}}))
    session = "test-fixed-stale"
    function_calls.fixed(session, [tool("voice", "Voice for speaker Ana", ["Ana"]), tool("b", "x")])
    shown, unavailable = function_calls.fixed(session, [tool("b", "x")])
    assert unavailable == {"voice"} and [t["function"]["name"] for t in shown] == ["voice", "b"]
    assert "Ana" not in json.dumps(shown)
