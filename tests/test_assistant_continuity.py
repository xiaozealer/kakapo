"""Changing the saved editor state keeps conversation text, never an earlier approval."""
from types import SimpleNamespace

import pytest

from kakapo.project.model import ProjectError
from kakapo.studio.conversation import function_calls, memory, model_catalog_ops
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_chapter_music import music
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book
from tests.test_pool import make_registry


def ask(desk, message, *, previous=None, clip="c1", status=200, **options):
    context = dict(workspace="timeline", project=desk.p.id, clip=clip)
    response = desk.client.post("/api/assistant", json=dict(
        context=context, message=message, previous=previous and previous["turn"], **options))
    assert response.status_code == status, response.text
    return response.json()


def test_history_budget_applies_to_every_turn_and_native_chat(desk, model):
    queue, calls = model
    prior = None
    for i in range(10):
        queue.append(KEEP)
        prior = ask(desk, f"Question {i}", previous=prior, historyTurns=8)
    frame, schema = calls[-1]
    assert [h["user"] for h in frame["history"]] == [f"Question {i}" for i in range(1, 9)]
    messages = function_calls.Menu(frame, schema).request["messages"]
    assert [m["role"] for m in messages] == ["system"] + ["user", "assistant"] * 8 + ["user"]
    assert "Question 1" in messages[1]["content"] and "Question 9" in messages[-1]["content"]
    queue.append(KEEP)
    ask(desk, "Continue", previous=prior, historyTurns=2)
    assert len(calls[-1][0]["history"]) == 2
    ask(desk, "Too large", historyTurns=65, status=422)


def test_manual_edit_reuses_text_but_neither_tickets_nor_callbacks(desk, model):
    queue, calls = model
    queue.extend([music(dur_s=2), KEEP])
    original = ask(desk, "Add 2 seconds of piano.")
    assert original.get("token")
    project = desk.store.load(desk.p.id)
    project.clip("c1").name = "New recording"
    desk.store.save(project)
    follow = ask(desk, "What changed?", previous=original, historyOnly=True)
    frame = calls[-1][0]
    assert frame["history"][-1]["user"] == "Add 2 seconds of piano."
    assert frame["history"][-1]["proposed_settings"][0]["dur_s"] == 2
    assert frame["editor_changed"] and "New recording" in str(frame["reference"])
    assert not follow.get("resume") and not frame.get("draft")
    act(desk, original, status=409)
    ask(desk, "Wrong clip", previous=follow, historyOnly=True, clip="c2", status=409)


def test_current_backing_is_observed_after_apply_and_undo(desk, studio, model):
    queue, calls = model
    queue.extend([music(), KEEP, KEEP, KEEP])
    proposal = book(desk, studio, "Add music", line=2)
    assert calls[0][0]["reference"]["saved_backing"]["total_clips"] == 0
    receipt = act(desk, act(desk, proposal))
    book(desk, studio, "Describe the saved mix", line=2)
    summary = calls[-1][0]["reference"]["saved_backing"]
    assert summary["total_clips"] == 1 and summary["clips_by_role"]["music"] == 1
    assert "soft instrumental piano" in str(summary)
    act(desk, receipt, undo=True)
    book(desk, studio, "What remains?", line=2)
    assert calls[-1][0]["reference"]["saved_backing"]["total_clips"] == 0


@pytest.mark.parametrize("workspace", ["book", "project"])
def test_sung_words_survive_followup_and_skip_instrumental_provider(desk, studio, model, tmp_path, workspace):
    plans = studio.workflow.plans
    manifest = tmp_path / "work/plugins/test.music/plugin.toml"
    manifest.write_text(manifest.read_text().replace('lyrics = "none"', 'lyrics = "native"'))
    plans.reload = lambda: make_registry(tmp_path)
    queue, calls = model
    lyrics = "夜风里有你的回声"
    queue.extend([KEEP, KEEP, KEEP, music(lyrics=lyrics, model="music/1_Test Music")])
    prior = None
    for message in [f"请唱“{lyrics}”", "Make it soulful", "Use a low voice", "Use Test Music"]:
        if workspace == "book":
            prior = book(desk, studio, message, previous=prior, line=2)
        else:
            prior = ask(desk, message, previous=prior)
    assert prior.get("token") and lyrics in str(prior["details"]), prior
    assert lyrics in calls[-1][0]["history"][0]["user"]
    assert calls[-1][0]["model_controls_by_operation"]["music/1"]["Test Music"]["lyrics"] == "native"
    assert not plans.jobs


@pytest.mark.parametrize("workspace", ["book", "project"])
def test_song_uses_the_typed_lyrics_exactly_in_preview_and_render(desk, studio, model, tmp_path, workspace):
    plans = studio.workflow.plans
    manifest = tmp_path / "work/plugins/test.music/plugin.toml"
    manifest.write_text(manifest.read_text().replace('lyrics = "none"', 'lyrics = "native"'))
    plans.reload = lambda: make_registry(tmp_path)
    queue, _ = model
    original = "Starlight,  你还在吗？"
    message = f'Use “Test Music” for a gentle song with lyrics “{original}”'
    # The model's typed lyrics are the authority; the card shows them exactly before anything renders.
    queue.extend([music(lyrics=original, model="Test Music"), KEEP])
    card = book(desk, studio, message, line=2) if workspace == "book" else ask(desk, message)
    assert card.get("token") and original in str(card["details"]) and not plans.jobs, card
    assert act(desk, card).get("audio")
    job, = plans.jobs.values()
    assert job.plan[0]["args"]["lyrics"] == original


def test_typed_words_are_used_as_given_and_only_their_length_is_bounded():
    # Studio no longer matches the words against quotes in the request. It only bounds their size.
    chat = SimpleNamespace(message="Read them in order", t=lambda en, zh: en)
    assert memory.check_words(chat, ["回家", "meet me there"]) == ["回家", "meet me there"]
    for bad in ([""], ["   "], ["x" * 2001]):
        with pytest.raises(ProjectError):
            memory.check_words(chat, bad)


def test_instrumental_worker_cannot_silently_drop_singing(desk, studio, model):
    queue, _ = model
    queue.extend([music(lyrics="Daylight"), KEEP])
    proposal = book(desk, studio, 'Sing "Daylight"', line=2)
    assert not proposal.get("token") and not studio.workflow.plans.jobs


def test_model_identifier_requires_unambiguous_version():
    workers = [SimpleNamespace(id="a", name="Studio Composer 3.2"), SimpleNamespace(id="b", name="Studio Composer 3.1")]
    plans = SimpleNamespace(candidates=lambda op: workers)
    def choose(name):
        return model_catalog_ops.requested_worker(plans, "music/1", name, {"a", "b", "c"}, lambda en, zh: en)
    assert choose("Studio 3.2") == "a"
    assert choose("music/1_Studio Composer 3.1") == "b"
    workers.append(SimpleNamespace(id="c", name="Studio Piano 3.2"))
    with pytest.raises(ProjectError):
        choose("Studio 3.2")


def test_full_chat_reaches_native_messages_past_64_and_can_be_reduced(desk, model):
    queue, calls = model
    prior = None
    for i in range(67):
        queue.append(KEEP)
        prior = ask(desk, f"Turn {i}", previous=prior, historyTurns="full")
    frame, schema = calls[-1]
    assert len(frame["history"]) == 66
    messages = function_calls.Menu(frame, schema).request["messages"]
    assert len(messages) == 134
    assert "Turn 0" in messages[1]["content"]
    queue.append(KEEP)
    ask(desk, "Limit", previous=prior, historyTurns=2)
    assert [e["user"] for e in calls[-1][0]["history"]] == ["Turn 65", "Turn 66"]
    queue.append(KEEP)
    ask(desk, "New", historyTurns="full")
    assert not calls[-1][0]["history"]
    ask(desk, "Invalid", historyTurns="forever", status=422)


@pytest.mark.parametrize("workspace", ["book", "project"])
def test_original_lyrics_are_a_proposal_shown_before_any_render(desk, studio, model, tmp_path, workspace):
    manifest = tmp_path / "work/plugins/test.music/plugin.toml"
    manifest.write_text(manifest.read_text().replace('lyrics = "none"', 'lyrics = "native"'))
    plans = studio.workflow.plans
    plans.reload = lambda: make_registry(tmp_path)
    queue, calls = model
    lyrics = "Last boat home\n" + "沿岸的灯照着空杯子\n" * 30 + "See you at the pier"
    queue.extend([music(lyrics=lyrics, dur_s=1), KEEP, KEEP])
    message = "Write a song for a low male voice about a ferry."
    proposal = book(desk, studio, message, line=2) if workspace == "book" else ask(desk, message)
    assert proposal.get("token") and lyrics in "\n".join(proposal["details"])
    assert not plans.jobs
    preview = act(desk, proposal)
    assert preview.get("audio")
    job, = plans.jobs.values()
    assert job.plan[0]["args"]["lyrics"] == lyrics
    if workspace == "book":
        book(desk, studio, "Keep those lyrics", line=2, previous=preview)
    else:
        ask(desk, "Keep those lyrics", previous=preview)
    assert lyrics in "\n".join(calls[-1][0]["history"][-1]["evidence"])
    chat = SimpleNamespace(message=message, t=lambda en, zh: en)
    with pytest.raises(ProjectError):
        memory.check_lyrics(chat, " " * 3)


@pytest.mark.parametrize("workspace,message", [
    ("book", "不要吉他，添加钢琴伴奏"),
    ("project", "Add music with no guitar"),
    ("book", "No vocals please — add soft piano"),
    ("project", "不要人声的钢琴曲"),
])
def test_typed_creation_is_not_reclassified_from_a_negated_instrument(desk, studio, model, workspace, message):
    queue, _ = model
    queue.extend([music(dur_s=1), KEEP])
    card = book(desk, studio, message, line=2) if workspace == "book" else ask(desk, message)
    assert card.get("token") and not studio.workflow.plans.jobs, card
    preview = act(desk, card)
    assert preview.get("token") and preview.get("audio"), preview
    job, = studio.workflow.plans.jobs.values()
    assert job.plan[0]["args"]["prompt"] == "soft instrumental piano"
    receipt = act(desk, preview)
    act(desk, receipt, undo=True)


def test_long_prompt_and_generated_name_are_preserved_until_approval(desk, model):
    queue, calls = model
    queue.extend([plan(dict(op="timeline_clip", name="Late departure")), KEEP])
    before = desk.store.load(desk.p.id)
    message = "Pick a short title for this clip from this brief. " + "A journey. " * 420 + "The train was late."
    card = ask(desk, message)
    assert calls[0][0]["user"] == message and card.get("token"), card
    assert desk.store.load(desk.p.id).clip("c1").name == before.clip("c1").name
    receipt = act(desk, card)
    assert desk.store.load(desk.p.id).clip("c1").name == "Late departure"
    act(desk, receipt, undo=True)
    assert desk.store.load(desk.p.id).clips == before.clips


def test_a_refused_follow_up_logs_which_check_refused_it_without_any_text(desk, model, capsys):
    queue, _ = model
    queue.extend([KEEP, KEEP])
    first = ask(desk, "Keep my secret words")
    ask(desk, "Other clip", previous=first, clip="c2", status=409)
    line = capsys.readouterr().out.strip().splitlines()[-1]
    assert line.startswith("assistant: follow-up refused (selection changed: turn ")
    assert "'c1'" in line and "'c2'" in line and line.endswith("sent as previous, auto")
    used = ask(desk, "Used up", previous=first, historyOnly=True)
    assert used["turn"]
    ask(desk, "Again", previous=first, historyOnly=True, status=409)
    line = capsys.readouterr().out.strip().splitlines()[-1]
    assert "no live turn" in line and "sent as previous, history only" in line
    assert "secret" not in line and "Again" not in line
