"""A sound can only occupy editable recorded time, including on a corrected page."""

import json
from copy import deepcopy

import pytest

from kakapo.studio import assistant_book_effect, chapter_strip
from kakapo.studio.conversation import harness
from kakapo.studio.conversation.preview import fingerprint
from tests.chapter_fixture import rows
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_chapter_effects import story
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book as ask
from tests.test_function_calls import call, response
from tests.test_function_calls import provider as provider

LINES = ["A pause. A distant train screeched.", "We ran up a flight of stairs.", "At the gate the bell rang."]


def opening(**kw):
    return dict(op="cues", cues=[dict(line=1, quote="screeched", sound="steel wheels on the rails", **kw)])


@pytest.mark.parametrize("end", ["locked", "selection", "chapter"])
def test_short_accent_does_not_leak(desk, studio, sfx, model, end):
    queue, log = model
    story(studio, LINES[:1] if end == "chapter" else LINES)
    if end == "locked":
        data = rows(studio)
        data[1]["locked"] = True
        studio.workflow.shelf.save_lines(studio.context["book"], 1, data)
    ctx = {"line": 1 if end == "selection" else None}
    queue.extend([plan(opening()), KEEP])
    reply = ask(desk, studio, "Try a short metallic squeal on the train", **ctx)
    assert reply.get("token"), reply

    def project():
        return chapter_strip.find_companion(desk.store, studio.context["book"], 1)

    before = fingerprint(project())
    preview = act(desk, reply)
    assert preview.get("token") and before == fingerprint(project())
    receipt = act(desk, preview)
    p = project()
    (track,) = chapter_strip.shown(p)
    start, duration = desk.store.times(p)[track.clips[0]]
    assert start < 2 and 0 < duration and start + duration <= 2.00001
    assert " s" in " ".join(reply["details"]) or "秒" in " ".join(reply["details"])
    act(desk, receipt, undo=True)
    assert before == fingerprint(project())


def test_an_overlong_cue_returns_its_window_and_the_full_replacement_is_checked(desk, studio, sfx, model):
    queue, log = model
    story(studio, LINES)
    earlier = dict(line=2, quote="We ran", sound="fast boots climbing")
    last = dict(line=3, quote="bell", sound="a brass bell", dur_s=2.5)
    queue.extend(
        [
            plan(dict(op="cues", cues=[earlier, last])),
            plan(dict(op="cues", cues=[earlier, dict(last, dur_s=0.3)])),
            KEEP,
        ]
    )
    reply = ask(desk, studio, "Place effects across this chapter", line=None)
    assert reply.get("token"), reply
    refusal, = log[1][0]["rejected"]
    assert refusal["status"] == "refused" and refusal["code"] == "duration" and refusal["nothing_ran"]
    limit, = refusal["limits"]
    assert limit["item"] == 1 and limit["position"] == 3 and 0 < limit["maximum"] < 2.5
    # The model sees its own call, so it can resend a corrected full list.
    assert refusal["calls"] == [dict(op="cues", cues=[earlier, last])]
    assert "first proposal was blocked" in reply["warning"]
    assert not studio.workflow.plans.jobs
    assert "2 sounds" in reply["detail"]


@pytest.mark.parametrize("lang", ["en", "zh"])
def test_cues_stay_visible_without_a_local_renderer(desk, studio, sfx, model, monkeypatch, lang):
    story(studio, LINES)
    queue, _ = model
    cues = [dict(line=1, quote="screeched", sound="steel wheels on the rails", dur_s=.4),
            dict(line=3, quote="bell", sound="one brass bell", dur_s=.2)]
    monkeypatch.setattr(assistant_book_effect, "_local", lambda *args: None)
    queue.append(plan(dict(op="cues", cues=cues)))
    before = rows(studio)
    card = ask(desk, studio, "Add effects.", lang=lang, line=None)
    assert not card.get("token") and card["links"][0]["target"] == "models"
    for cue in cues:
        line, = [item for item in card["details"] if cue["sound"] in item]
        assert str(cue["line"]) in line and str(cue["dur_s"]) in line
    assert not card.get("audio") and not studio.workflow.plans.jobs and rows(studio) == before


def test_actual_audio_is_trimmed_to_declared_window(desk, studio, sfx, model, monkeypatch):
    story(studio, LINES)
    queue, _ = model
    generate = assistant_book_effect._generate

    def padding(bound, ch, work, worker_plan, renderer, cancel):
        padded = deepcopy(worker_plan)
        padded[0]["args"]["dur_s"] = 2.5
        return generate(bound, ch, work, padded, renderer, cancel)

    monkeypatch.setattr(assistant_book_effect, "_generate", padding)
    queue.extend([plan(opening(dur_s=0.2)), KEEP])
    reply = ask(desk, studio, "Try a .2 second scrape", line=1)
    card = act(desk, reply)
    receipt = act(desk, card)
    p = chapter_strip.find_companion(desk.store, studio.context["book"], 1)
    (track,) = chapter_strip.shown(p)
    (key,) = track.clips
    assert desk.store.times(p)[key][1] == pytest.approx(0.2)
    assert desk.store.take_dur(p.clip(key).take) > 0.2
    act(desk, receipt, undo=True)


def test_an_overlong_duration_returns_its_window_to_the_model(desk, studio, sfx, model):
    # Studio does not protect a length found in the words; it reports the available window and the model decides.
    story(studio, LINES[:1])
    queue, log = model
    queue.append(plan(opening(dur_s=2.5)))
    answer = ask(desk, studio, "Add a 2.5 s test sound", line=None)
    assert not answer.get("token") and len(log) == 2, answer
    refusal, = log[1][0]["rejected"]
    assert refusal["status"] == "refused" and refusal["code"] == "duration" and refusal["nothing_ran"]
    assert "line 1 · up to 0.57" in refusal["detail"] and not studio.workflow.plans.jobs


@pytest.mark.parametrize("duration, renders", [(0.000001, False), (0.0075, True)])
def test_an_explicit_accent_must_cover_a_sample_but_can_be_short(desk, studio, sfx, model, duration, renders):
    story(studio, LINES[:1])
    queue, _ = model
    queue.append(plan(opening(dur_s=duration)))
    if renders:
        queue.append(KEEP)
    reply = ask(desk, studio, "Try a very short click", line=1)
    assert bool(reply.get("token")) is renders, reply
    if renders:
        assert "0.0075 s" in " ".join(reply["details"])
    else:
        assert "one sample" in reply["detail"]
    assert not studio.workflow.plans.jobs


def test_a_replacement_that_still_overruns_is_refused_again(desk, studio, sfx, model):
    story(studio, LINES)
    queue, log = model
    earlier = dict(line=2, quote="We ran", sound="fast boots climbing")
    last = dict(line=3, quote="bell", sound="a brass bell", dur_s=2.5)
    queue.extend([plan(dict(op="cues", cues=[earlier, last])),
                  plan(dict(op="cues", cues=[earlier, dict(last, dur_s=8)]))])
    reply = ask(desk, studio, "Give the passage some sound.", line=None)
    assert not reply.get("token") and len(log) == 3 and not studio.workflow.plans.jobs
    assert [r["code"] for r in log[2][0]["rejected"]] == ["duration", "duration"]


def test_native_feedback_replays_the_call_with_its_window_and_keeps_the_full_menu(desk, studio, sfx, provider):
    story(studio, LINES)
    queue, sent = provider
    bad = dict(line=3, quote="the bell", sound="shiny brass bell", dur_s=2.3)
    queue.extend(
        [
            response(call("studio_cues", dict(cues=[bad]))),
            response(call("studio_cues", dict(cues=[dict(bad, dur_s=0.3)]))),
            response(text="Keep."),
        ]
    )
    reply = ask(desk, studio, "Let's add something to the end.", line=None)
    assert reply.get("token") and not studio.workflow.plans.jobs, reply
    assert "first proposal was blocked" in reply["warning"]
    msg = sent[1]["messages"][-1]
    assert msg["role"] == "tool"
    facts = json.loads(msg["content"])
    assert facts["status"] == "refused" and facts["code"] == "duration" and facts["nothing_ran"]
    limit, = facts["limits"]
    assert limit["item"] == 0 and limit["position"] == 3 and limit["property"] == "dur_s"
    assert 0 < limit["maximum"] < 2.3
    (attempt,) = sent[1]["messages"][-2]["tool_calls"]
    assert attempt["function"]["name"] == "studio_cues" and msg["tool_call_id"] == attempt["id"]
    assert json.loads(attempt["function"]["arguments"]) == {"cues": [bad]}
    # The retry sees the same tool definitions as the first call.
    assert [t["function"] for t in sent[1]["tools"]] == [t["function"] for t in sent[0]["tools"]]
    assert any("shiny brass bell" in r and "0.3 s" in r for r in reply["details"])


def test_a_refused_paged_collection_is_collected_again_before_one_approval(desk, studio, sfx, model):
    texts = [f"Train number {i} departed." for i in range(1, 20)]
    story(studio, texts)
    queue, log = model
    first = plan(dict(op="cues", cues=[dict(line=2, quote=texts[1], sound="brakes squealing")]))
    whistles = [dict(line=i, quote=texts[i - 1], sound=f"whistle number {i}", dur_s=10.0) for i in (18, 19)]
    queue.extend(
        [
            first,
            plan(dict(op="cues", cues=whistles)),
            first,
            plan(dict(op="cues", cues=[dict(whistles[0], dur_s=0.5), {k: v for k, v in whistles[1].items() if k != "dur_s"}])),
            KEEP,
        ]
    )
    reply = ask(desk, studio, "给整章加上同期音效。", line=None)
    assert reply.get("token") and not studio.workflow.plans.jobs, reply
    refusal, = log[2][0]["rejected"]
    assert refusal["code"] == "duration" and [x["position"] for x in refusal["limits"]] == [18, 19]
    assert [x["item"] for x in refusal["limits"]] == [1, 2]

    def saved():
        return chapter_strip.find_companion(desk.store, studio.context["book"], 1)

    before = fingerprint(saved())
    preview = act(desk, reply)
    assert preview.get("token") and fingerprint(saved()) == before
    changed = act(desk, preview)
    p = saved()
    (track,) = chapter_strip.shown(p)
    assert [p.clip(cid).name for cid in track.clips] == ["brakes squealing", "whistle number 18", "whistle number 19"]
    times = desk.store.times(p)
    assert [times[cid][1] for cid in track.clips] == pytest.approx([3, 0.5, 2])
    act(desk, changed, undo=True)
    assert fingerprint(saved()) == before


def test_a_manual_take_change_after_a_refusal_blocks_the_replacement(desk, studio, sfx, model, monkeypatch):
    story(studio, LINES[:1])
    queue, log = model
    queue.extend([plan(opening(dur_s=2)), plan(opening(dur_s=0.1)), KEEP])
    prior = harness.Loop.rejected

    def rejected(self, *args):
        accepted = prior(self, *args)
        story(studio, LINES[1:])
        return accepted

    monkeypatch.setattr(harness.Loop, "rejected", rejected)
    answer = ask(desk, studio, "Add the train sound.", line=None)
    assert len(log) == 1 and "changed" in answer["detail"] and not answer.get("token")
    assert not studio.workflow.plans.jobs


def test_collection_limit_is_one_bounded_retry(desk, studio, sfx, model):
    story(studio, LINES)
    queue, log = model
    queue.append(
        plan(dict(op="cues", cues=[dict(line=3, quote="gate", sound=f"hinge {n}", dur_s=5) for n in range(17)]))
    )
    answer = ask(desk, studio, "Spot all the sounds.", line=None)
    refusal, = log[1][0]["rejected"]
    assert len(log) == 2 and not answer.get("token") and "1 more" in refusal["detail"]
    assert len(refusal["limits"]) == 17 and not studio.workflow.plans.jobs


def test_an_overlong_duration_after_a_quote_moves_line_has_resolved_feedback(desk, studio, sfx, model):
    story(studio, LINES)
    queue, log = model
    queue.extend(
        [
            plan(dict(op="cues", cues=[dict(line=1, quote="the bell", sound="brass chime", dur_s=6)])),
            plan(dict(op="cues", cues=[dict(line=3, quote="the bell", sound="brass chime", dur_s=0.2)])),
            KEEP,
        ]
    )
    answer = ask(desk, studio, "Spot the sound.", line=None)
    assert answer.get("token") and "line 3" in answer["detail"]
    limit, = log[1][0]["rejected"][-1]["limits"]
    assert limit["item"] == 0 and limit["position"] == 3
    assert "0.2 s" in " ".join(answer["details"])
