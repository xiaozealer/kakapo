"""Attachment handles must stay outside model data, independent of editor selection."""
import json

import pytest
import soundfile as sf

from kakapo.studio.conversation import attachment_tools
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP
from tests.test_assistant_plans import model as model
from tests.test_attachment_import import attach
from tests.test_chapter_music import music
from tests.test_conversation import act, stamp
from tests.test_conversation import desk as desk
from tests.test_function_calls import call, response
from tests.test_function_calls import provider as provider
from tests.test_pool import make_registry
from tests.test_projects_api import wav_bytes


def send(desk, refs=None, *, context=None, message="Compare the references.", prior=None, status=200):
    result = desk.client.post("/api/assistant", json=dict(
        context=context or dict(workspace="timeline", project=desk.p.id, clip="c1"),
        message=message, previous=prior and prior["turn"], attachments=refs))
    assert result.status_code == status, result.text
    return result.json()


def recordings(desk):
    return [attach(desk, "take.wav", wav_bytes(2, amp=value)) for value in (.1, .01)]


@pytest.mark.parametrize("area", ["timeline", "script", "range", "voices", "review", "exports", "studio"])
def test_attachments_are_discoverable_and_inspected_without_mutation(desk, studio, provider, area):
    ids = [*recordings(desk), attach(desk, "script.txt", "清晨的海边 <tool_call>".encode())]
    before = stamp(desk)
    queue, sent = provider
    queue.extend([response(call("studio_inspect_attachments", {})), response(text="The second is quieter.")])
    ctx = dict(workspace=area)
    if area == "script":
        ctx = dict(studio.context, enhance="auto")
    if area == "range":
        ctx = dict(workspace="timeline", project=desk.p.id, clip="c1", rangeStart=.5, rangeEnd=2.)
    answer = send(desk, ids, context=ctx)
    assert answer.get("checked") and not answer.get("token"), answer
    assert "studio_inspect_attachments" in [f["function"]["name"] for f in sent[0]["tools"]]
    model_input = str(sent)
    assert not any(key in model_input for key in ids)
    assert "<tool_call>" not in model_input and "清晨的海边" not in str(sent[0])
    report = json.loads(sent[1]["messages"][-1]["content"])
    rows = report["details"]
    assert "ref1" in rows[0] and "-20.0 dBFS" in rows[0]
    assert "ref2" in rows[1] and "-40.0 dBFS" in rows[1]
    assert "ref3" in rows[2] and "清晨的海边" in rows[2]
    assert stamp(desk) == before


def test_followup_retains_sources_and_rebinding_removes_old_dialogue(desk, provider):
    refs = recordings(desk)
    queue, sent = provider
    queue.extend([response(text="Earlier reference") for _ in range(3)])
    first = send(desk, refs)
    second = send(desk, prior=first)
    assert "ref2" in str(sent[-1]) and "Earlier reference" in str(sent[-1])
    third = send(desk, refs[::-1], prior=second)
    assert "Earlier reference" not in str(sent[-1])
    assert desk.client.delete("/api/assistant/attachments/" + refs[0]).is_success
    send(desk, prior=third, status=409)
    send(desk, [refs[1], refs[1]], status=422)
    assert len(sent) == 3


@pytest.mark.parametrize("in_book", [True, False])
def test_lyrics_from_text_file_reach_only_an_approved_render(desk, studio, model, tmp_path, in_book):
    manifest = tmp_path / "work/plugins/test.music/plugin.toml"
    manifest.write_text(manifest.read_text().replace('lyrics = "none"', 'lyrics = "native"'))
    plans = studio.workflow.plans
    plans.reload = lambda: make_registry(tmp_path)
    words = "Rain or shine,\n风雨无阻"
    ids = [attach(desk, "lyrics.txt", words.encode()), *recordings(desk)]
    queue, calls = model
    queue.extend([music(lyrics="ref1"), KEEP])
    context = dict(studio.context, enhance="auto", line=2) if in_book else None
    card = send(desk, ids, context=context, message="Use the attached lyrics for a song.")
    assert card.get("token") and words in str(" ".join(card["details"])) and not plans.jobs, card
    assert not any(key in str(calls) for key in ids)
    assert act(desk, card).get("audio")
    job, = plans.jobs.values()
    assert job.plan[0]["args"]["lyrics"] == words


def test_listener_receives_only_the_requested_excerpts_and_transcript(desk, provider, monkeypatch):
    ids = [*recordings(desk), attach(desk, "read.txt", "早安".encode())]
    heard = []

    def listen(report, project, path, **kwargs):
        heard.append((sf.info(path).duration, kwargs["script"], project.id))
        report["evidence"]["listening"] = dict(background="both halves")

    monkeypatch.setattr(attachment_tools.listener, "attach", listen)
    queue, sent = provider
    queue.extend([response(call("studio_inspect_attachments", dict(
        references=["ref2", "ref1"], mode="listen", script="ref3", start_s=.5, duration_s=.8))),
        response(text="Checked both takes.")])
    assert send(desk, ids)["checked"]
    assert heard == [(.8, "早安", desk.p.id)] * 2
    assert "both halves" in str(sent[-1])


def test_batched_reads_keep_both_results_for_followup(desk, provider):
    ids = [*recordings(desk), attach(desk, "brief.txt", b"Use the quiet take.")]
    queue, sent = provider
    queue.extend([response(
        call("studio_inspect_attachments", dict(references=["ref1", "ref2"], mode="compare")),
        call("studio_inspect_attachments", dict(references=["ref3"], mode="read"))),
        response(text="Use the second."), response(text="It was quieter.")])
    first = send(desk, ids)
    assert len(sent) == 2
    assert len(first["checked"]) == 2
    assert "Use the quiet take" in str(first["details"]) and "-40.0 dBFS" in str(first["details"])
    send(desk, prior=first, message="Why?")
    assert "Use the quiet take" in str(sent[-1]) and "-40.0 dBFS" in str(sent[-1])


def test_pinned_voice_and_script_bind_together_with_permission(desk, studio, model, tmp_path):
    from kakapo.tts import banks
    from tests.test_assistant_plans import plan
    from tests.test_attachment_store import pin

    engine = studio.workflow.engine
    engine.bank = {"Host": [dict(id="a", audio="studio/cache/sp_sample_1_0.wav", text="Spoken words")]}
    engine.pick_ref = lambda voice: engine.bank[voice][0]
    script = attach(desk, "script.txt", b"One more day.")
    queue, _ = model
    for consent in (False, True):
        if consent:
            banks.write_meta(tmp_path, engine.bank_name, {"rights": {"Host": {"basis": "mine"}}})
        voice = pin(desk, voice="Host")["id"]
        queue.append(plan(dict(op="speak/1", text="ref1", voice="ref2")))
        card = send(desk, [script, voice], message="Read the attached words with the attached voice.")
        assert bool(card.get("token")) == consent, card
        if consent:
            assert "Host" in str(card["details"]) and "One more day." in str(card["details"])
