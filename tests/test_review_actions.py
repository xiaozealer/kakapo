"""Studio review actions operate on saved media, not model-supplied handles."""
import io

import pytest
import soundfile as sf

from tests.test_action_registry import actions, post
from tests.test_action_registry import context as context
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import local as local


def test_profile_rejects_incompatible_fields_before_approval(desk, context):
    old = stamp(desk)
    for field in (dict(duration_s=3), dict(mood="reflective"), dict(target_lufs=-14)):
        end = dict(op="review/1", workflow="recording", **field)
        post(desk, "preview", context, 422, steps=[end])
    assert stamp(desk) == old


def test_unrequested_targets_never_enter_argument_schema(desk, local, context):
    queue, log = local
    queue.extend(["plan", "review/1", {"steps": ["review/1"]}, {"fields": []}, {"workflow": "recording"}, {"decision": "keep"}])
    card = ask(desk, "帮我检查音频里有没有爆音。")
    assert card.get("detail") == "recording · review/1", (card, [key for key, _ in log])
    assert not card.get("details")
    result = act(desk, card)
    assert "signal" in str(result["details"])


def test_paired_review_uses_trimmed_output_and_independent_reference(desk, context):
    old = stamp(desk)
    assert "compare_output" in actions(desk, context)
    for change in (dict(direct=True), dict(rangeStart=0, rangeEnd=1), dict(dirty=True)):
        assert "compare_output" not in actions(desk, dict(context, **change))
    card = post(desk, "preview", context, steps=[dict(
        op="compare_output", workflow="separation", source_name="Theme", source_take=1)])
    assert "Theme" in str(card["details"]) and "Interview" in card["scope"]
    receipt = act(desk, card)
    assert "alignment" in str(receipt["details"])
    lengths = [sf.info(io.BytesIO(desk.client.get(item["url"]).content)).duration for item in receipt["audio"]]
    assert lengths == pytest.approx([4.1, 5.0], abs=.01)
    assert "undo" not in receipt and stamp(desk) == old


@pytest.mark.parametrize("values", [
    dict(workflow="voice_clone", reference_name="Interview"),
    dict(workflow="voice_clone", reference_name="Unknown"),
    dict(workflow="voice_clone", reference_name="Theme", reference_take=2),
    dict(workflow="voice_clone", source_name="Theme"),
    dict(workflow="separation", reference_name="Theme"),
    dict(workflow="cleanup"),
])
def test_reject_bad_reference_or_unsupported_role(desk, context, values):
    post(desk, "preview", context, 409, steps=[dict(op="compare_output", **values)])


def test_comparison_source_cannot_change_after_preview(desk, context):
    step = dict(op="compare_output", workflow="audiobook", source_name="Theme")
    card = post(desk, "preview", context, steps=[step])
    desk.store.change_clip(desk.p.id, "c2", name="Replacement")
    act(desk, card, status=409)


def test_full_mix_requires_an_independent_reference(desk, context):
    desk.service.workflow.plans.ready = set
    desk.service.workflow.plans.local_choice = lambda *args, **kwargs: None
    full = dict(context, clip=None)
    step = dict(op="compare_output", workflow="voiceover", reference_name="Theme")
    post(desk, "preview", full, 409, steps=[step])
    desk.store.change_track(desk.p.id, "t2", mute=True)
    before = stamp(desk)
    card = post(desk, "preview", full, steps=[step])
    assert "Theme" in str(card["details"])
    receipt = act(desk, card)
    assert len(receipt["audio"]) == 2 and stamp(desk) == before


def test_session_actions_need_a_chapter_report_and_have_no_backend_write_authority(desk, studio):
    ctx = dict(studio.context, workspace="review", lang="zh", line=None)
    tools = {"preview_repairs", "forget_review", "set_review_pace"}
    assert not tools.intersection(actions(desk, ctx))
    ctx.update(reviewSession=1)
    assert tools.issubset(actions(desk, ctx))
    assert not tools.intersection(actions(desk, ctx, external=True))
    for narrow in (dict(line=1), dict(startLine=1, endLine=3), dict(enhance="book"), dict(dirty=True)):
        assert not tools.intersection(actions(desk, dict(ctx, **narrow)))
    for bad in [dict(op="set_review_pace", unit="words", minimum=181, clear=True),
                dict(op="set_review_pace", unit="han"), dict(op="preview_repairs", lines=[1, 1])]:
        post(desk, "preview", ctx, 409, steps=[bad])
    for operation in [dict(op="set_review_pace", unit="han", minimum=246),
                      dict(op="set_review_pace", unit="words", clear=True),
                      dict(op="preview_repairs", lines=[1, 3]), dict(op="forget_review")]:
        card = post(desk, "preview", ctx, steps=[operation])
        assert card["action"] == card["command"] == operation["op"]
        assert "token" not in card and "undo" not in card


def test_selected_repair_can_be_checked_without_making_up_a_prompt(desk, studio):
    ctx = dict(studio.context, workspace="script", line=2)
    op = "repair"
    assert not actions(desk, ctx)[op]["needs_message"]
    proposal = post(desk, "preview", ctx, steps=[dict(op=op)])
    assert proposal["action"] == "book-repair" and "token" in proposal
    post(desk, "preview", dict(ctx, line=None), 422, steps=[dict(op=op)])


@pytest.mark.parametrize("selection, message", [
    (dict(line=3), "Preview a more polished retake for the narrator here."),
    (dict(line=None, startLine=3, endLine=3, lang="zh"), "请为旁白重录一个备选版本，我想先听效果。"),
    # The Review inbox's finding, with full-width parentheses read like ASCII ones.
    (dict(line=3, workspace="review", lang="zh"), "请只针对第 3 句的复听标记（文字不符 · 1.9 秒）提出修复建议。"),
])
def test_explicit_speaker_and_single_selection_ground_a_repair(desk, studio, model, selection, message):
    ctx = dict(studio.context, **selection)
    queue, _ = model
    queue.append(plan("repair"))
    card = desk.client.post("/api/assistant", json=dict(context=ctx, message=message)).json()
    assert card["action"] == "book-repair" and card["token"] and "3" in card["title"]


@pytest.mark.parametrize("scope", [
    dict(speakers=["Lou"]), dict(speakers=["narrator", "Teo"]), dict(speakers=["Teo"]),
    dict(first_line=9), dict(line_ids=["missing"]),
])
def test_repair_cannot_bind_another_speaker_or_address_to_the_selection(desk, studio, model, scope):
    queue, calls = model
    queue.append(plan(dict(op="repair", **scope)))
    ctx = dict(studio.context, line=3)
    card = desk.client.post("/api/assistant", json=dict(context=ctx, message="Repair this.")).json()
    assert "token" not in card, card
    assert calls[1][0]["rejected"][0]["status"] == "refused"


    # Choosing a particular source take is refused whatever numbers the request contains.
