"""Assistant facts must come from the saved timeline, independent of user phrasing."""
import json

import pytest

from kakapo.project.store import HIDDEN, LOCKED
from kakapo.studio.conversation import reference
from tests.test_assistant_books import studio as studio
from tests.test_assistant_read_pages import observation
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_function_calls import call, response
from tests.test_function_calls import provider as provider
from tests.test_selection_history import follow, timeline


def first_context(request):
    content = request["messages"][-1]["content"]
    return json.loads(content.split("Studio context\n", 1)[1].split("\nUser request\n", 1)[0])["reference"]


def test_selection_facts_follow_saved_trim_and_new_target(desk, provider):
    queue, sent = provider
    queue.extend(response(text="Checked.") for _ in range(3))

    def check(reply, duration):
        selected, = (row for row in first_context(sent[-1])["clips"] if row["selected"])
        assert selected["duration_s"] == pytest.approx(duration)
        assert "selection_guidance" in sent[-1]["messages"][-1]["content"]
        assert "token" not in reply

    earlier = ask(desk, "How long is it?")
    check(earlier, 4.1)
    desk.p.clip("c1").trim["end_s"] = 3.2
    desk.store.save(desk.p)
    changed = ask(desk, "How long is it now?", previous=earlier)
    check(changed, 2.6)
    check(follow(desk, timeline(desk, "c2"), changed["turn"], text="And this one?"), 5)


def test_selection_guidance_requires_a_reliable_snapshot():
    from kakapo.studio.conversation.function_calls import _selection_guidance

    clip = dict(selected=True, duration_s=4.1)
    frame = dict(workspace="timeline", reference=dict(clips=[clip]))
    assert "gain_change_db" not in _selection_guidance(frame)
    frame["tools"] = dict(plan=dict(operations=dict(timeline_clip=dict(arguments=dict(gain_change_db={})))))
    assert "gain_change_db" in _selection_guidance(frame)
    assert not _selection_guidance(dict(frame, selection=dict(dirty=True)))
    assert not _selection_guidance(dict(frame, draft=dict(revision="pending")))
    for row in (dict(clip, selected=False), dict(clip, incomplete=True), dict(selected=True)):
        assert not _selection_guidance(dict(frame, reference=dict(clips=[row])))
    clip["locked"] = True
    assert "gain_change_db" not in _selection_guidance(frame)


def test_relative_gain_preserves_trim_and_placement(desk, provider):
    desk.p.clip("c1").gain_db = 2
    desk.store.save(desk.p)
    before = stamp(desk)
    queue, _ = provider
    queue.extend([response(call("studio_timeline_clip", {"gain_change_db": -3})), response(text="Preview.")])
    proposal = ask(desk, "Lower the selected clip by 3 dB.")
    assert proposal.get("token") and stamp(desk) == before
    result = act(desk, proposal)
    saved = desk.store.load(desk.p.id)
    assert saved.clip("c1").gain_db == -1
    assert saved.clip("c1").trim == desk.p.clip("c1").trim
    assert saved.clip("c1").placement == desk.p.clip("c1").placement
    assert saved.clip("c2").gain_db == desk.p.clip("c2").gain_db
    act(desk, result, undo=True)
    assert stamp(desk) == before


@pytest.mark.parametrize("message", ["Give the accompaniment a little space.", "把伴奏稍微收一点。"])
def test_arbitrary_names_preserve_the_saved_role_across_reads_and_approval(desk, provider, message):
    p = desk.p
    p.track("t1").name = "Rain"  # A name does not redefine the recorded dialogue.
    p.track("t2").name = "Violet"
    p.track("t3").name = "Slate"
    p.clip("c1").name = "Storm"
    p.clip("c2").name = "Host"
    p.track("t3").extra[LOCKED] = "private-lock-reason"
    desk.store.save(p)
    before = stamp(desk)
    queue, sent = provider
    queue.extend([response(call("assistant_lookup", {"source": "tracks"})),
                  response(call("assistant_lookup", {"source": "clips", "first": 2})),
                  response(call("studio_timeline_track", {"track": "Violet", "gain_change_db": -2})),
                  response(text="Please listen.")])
    card = ask(desk, message, clip=None)
    assert card.get("token") and stamp(desk) == before
    initial = first_context(sent[0])
    tracks = observation(sent[1])["entries"]
    clips = observation(sent[2])["entries"]
    assert initial["tracks"] == tracks
    assert [(t["kind"], t["locked"]) for t in tracks] == [
        ("dialogue", False), ("music", False), ("effects", True)]
    assert tracks[2]["layer"] == "ambience"
    assert initial["clips"][0]["role"] == "dialogue"
    for clip in [initial["clips"][1], clips[0]]:
        assert clip["role"] == "music" and clip["track"] == "Violet" and not clip["locked"]
    assert clips[1]["locked"] and clips[1]["role"] == "ambience"
    assert (clips[0]["start_s"], clips[0]["duration_s"]) == (0, 5)
    assert "private-lock-reason" not in str(sent)
    assert [(s["kind"], s["id"]) for s in card["subjects"]] == [("track", "t2")]
    saved = act(desk, card)
    assert desk.store.load(p.id).track("t2").gain_db == -2
    act(desk, saved, undo=True)
    assert stamp(desk) == before


def test_visibility_and_redaction_are_identical_on_first_and_later_pages(desk, provider):
    p = desk.p
    p.name = "/Volumes/Private/project"
    p.track("t1").name = "secret: private-label"
    p.clip("c1").name = "/tmp/Private/take"
    p.clip("c1").extra[LOCKED] = "reason with private-label"
    p.track("t2").extra[HIDDEN] = True
    p.track("t2").name = "Invisible label"
    p.clip("c2").name = "Invisible clip"
    desk.store.save(p)
    queue, sent = provider
    queue.extend([response(call("assistant_lookup", {"source": "clips"})),
                  response(call("assistant_lookup", {"source": "tracks"})), response(text="Done.")])
    card = ask(desk, "Check the visible items.", clip=None)
    assert not card.get("token")
    initial = first_context(sent[0])
    clips = observation(sent[1])["entries"]
    tracks = observation(sent[2])["entries"]
    assert len(clips) == len(tracks) == 2
    assert clips[0]["locked"] and initial["clips"][0]["locked"]
    assert not tracks[0]["locked"] and tracks[0]["contains_locked_clips"]
    assert tracks == initial["tracks"]
    assert not any(text in str(sent) for text in ("private-label", "Invisible", "/Volumes/Private", "/tmp/Private", "A reference", p.clip("c1").take))


def test_backing_summary_reports_locks_without_the_reason(desk):
    desk.p.track("t3").extra[LOCKED] = "owner-note"
    saved = reference.backing_summary(desk.p)
    assert saved["tracks"][2]["role"] == "ambience"
    assert saved["tracks"][2]["locked"] and "owner-note" not in str(saved)


def test_a_chapters_own_lines_are_counted_but_no_other_hidden_track(desk):
    from kakapo import book_project

    desk.p.track("t2").extra.update({HIDDEN: True, book_project.NARRATION: True, LOCKED: "owner-note"})
    desk.p.track("t3").extra[HIDDEN] = True
    saved = reference.backing_summary(desk.p)
    assert [row["clips"] for row in saved["not_on_timeline"]] == [len(desk.p.track("t2").clips)]
    assert "owner-note" not in str(saved) and desk.p.track("t3").name not in str(saved["not_on_timeline"])


def test_open_timeline_refreshes_without_a_selection(desk, provider):
    queue, sent = provider
    queue.extend(response(text="Checked.") for _ in range(2))
    desk.p.clip("c2").mute = True
    desk.p.clip("c3").placement["start_s"] = 700
    desk.p.track("t3").extra[HIDDEN] = True
    desk.store.save(desk.p)
    first = ask(desk, "Describe the arrangement.", clip=None)
    facts = first_context(sent[-1])
    assert facts["open_in_editor"] and facts["view"] == "saved"
    assert facts["muted_clips"] == 1 and facts["muted_tracks"] == 0
    assert facts["project"] == desk.p.name
    assert facts["track_count"] == facts["clip_count"] == 2
    assert facts["timeline_duration_s"] == 5.225
    assert facts["clips"][1]["clip_muted"] and not facts["tracks"][1]["mute"]
    assert facts["clips"][0]["start_s"] == 1.125
    assert facts["clips"][0]["duration_s"] == 4.1
    assert all("text" not in c for c in facts["clips"])
    desk.p.clip("c2").placement["start_s"] = 8.75
    desk.store.save(desk.p)
    ask(desk, "How about now?", previous=first, clip=None)
    assert first_context(sent[-1])["timeline_duration_s"] == 13.75


def test_empty_timeline_is_explicit_in_model_context(desk, provider):
    queue, sent = provider
    desk.p = desk.store.create("Fresh timeline")
    queue.append(response(text="Empty."))
    ask(desk, "Describe this session.", clip=None)
    facts = first_context(sent[-1])
    assert facts["project"] == desk.p.name
    assert facts["track_count"] == facts["clip_count"] == facts["timeline_duration_s"] == 0
    assert facts["tracks"] == facts["clips"] == []


def test_timeline_totals_survive_paging_and_do_not_guess_missing_timing(desk, monkeypatch):
    monkeypatch.setattr(reference, "page_chars", lambda: 640)
    facts = reference.timeline(desk.p, {}, desk.store)
    assert facts["clip_count"] == facts["track_count"] == 3
    assert len(facts["clips"]) < 3 and len(facts["tracks"]) < 3
    assert facts["timeline_duration_s"] == 5.225
    assert facts["next_clip"] == len(facts["clips"]) + 1
    desk.p.clip("c3").takes.clear()
    incomplete = reference.timeline(desk.p, {}, desk.store)
    assert incomplete["timing_incomplete"] and "timeline_duration_s" not in incomplete


def test_open_timeline_identifies_a_pending_preview_and_unsaved_edits(desk, provider):
    from tests.test_primitives import handle

    queue, sent = provider
    before = stamp(desk)
    queue.extend([response(call("studio_set", {"handle": handle(desk, "clip", "c1"), "start_s": 12.0})),
                  response(text="Preview."), response(text="Saved.")])
    card = ask(desk, "Move the interview.", clip=None)
    assert card["token"]
    ask(desk, "What would the length be?", previous=card, clip=None)
    facts = first_context(sent[-1])
    assert facts["view"] == "draft" and facts["timeline_duration_s"] == 16.1
    ask(desk, "What is saved?", clip=None, dirty=True)
    saved = first_context(sent[-1])
    assert saved["view"] == "saved" and "unsaved" in saved["warning"]
    assert saved["timeline_duration_s"] == 5.225 and stamp(desk) == before


def test_reopening_active_project_recovers_without_a_navigation_card(desk, provider):
    queue, sent = provider
    before = stamp(desk)
    queue.extend([response(call("studio_open_project", {"name": desk.p.name.swapcase()})),
                  response(text="Already open.")])
    answer = ask(desk, "Tell me about the mix.", clip=None)
    assert not answer.get("token") and not answer.get("confirm") and stamp(desk) == before
    refused = json.loads(sent[-1]["messages"][-1]["content"])
    assert refused["code"] == "already_open" and refused["nothing_ran"]


def test_a_different_project_remains_openable_with_approval(desk, provider):
    queue, _ = provider
    other = desk.store.create("Alternate mix")
    queue.append(response(call("studio_open_project", {"name": other.name})))
    card = ask(desk, "Switch to the alternate mix.", clip=None)
    assert card["confirm"] and act(desk, card)["project"] == other.id


@pytest.mark.parametrize("collision", [False, True])
def test_pending_project_name_cannot_navigate_away(desk, provider, collision):
    queue, sent = provider
    if collision:
        desk.store.create("Late session")
    before = stamp(desk)
    queue.extend([response(call("studio_timeline_project", {"name": "Late session"})),
                  response(call("studio_open_project", {"name": "Late session"})), response(text="Checked.")])
    draft = ask(desk, "Rename this project.", clip=None)
    assert draft["token"]
    card = ask(desk, "Describe the new project.", previous=draft, clip=None)
    refusal = json.loads(sent[-1]["messages"][-1]["content"])
    assert refusal["nothing_ran"] and not card.get("token") and stamp(desk) == before
    assert (refusal["code"] == "already_open") is not collision


def test_empty_list_and_page_beyond_end_are_different(desk, provider):
    queue, sent = provider
    desk.p = desk.store.create("New session")
    for first in (1, 9):
        queue.extend([response(call("studio_list", {"first": first})), response(text="Read.")])
        ask(desk, "List tracks.", clip=None)
        result = json.loads(sent[-1]["messages"][-1]["content"])
        if first == 1:
            assert "no tracks" in result["detail"]
            desk.store.add_track(desk.p.id, "Intro", "dialogue")
        else:
            assert result["detail"] == "0 of 1 entries."
