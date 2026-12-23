"""An editor change while inference is running must not become the basis of an old proposal."""

import pytest

from kakapo import book_project
from kakapo.studio.conversation.director import Director
from tests.chapter_fixture import rows
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_chapter_ops import add_music, project
from tests.test_conversation import ask
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book


def change_during(monkeypatch, call, edit):
    respond = Director.assistant_turn
    count = 0

    def answer(*args, **kwargs):
        nonlocal count
        reply = respond(*args, **kwargs)
        count += 1
        if count == call:
            edit()
        return reply

    monkeypatch.setattr(Director, "assistant_turn", answer)


@pytest.mark.parametrize("lang", ["en", "zh"])
@pytest.mark.parametrize("workspace", ["timeline", "script"])
def test_manual_mix_during_a_model_call_retires_the_proposal(desk, studio, model, monkeypatch, workspace, lang):
    queue, log = model
    store = studio.workflow.plans.store
    if workspace == "script":
        tid = add_music(studio)
        pid = project(studio).id
        step = dict(op="backing_track", layer="music", gain_change_db=-2)
    else:
        tid, pid = "t2", desk.p.id
        step = dict(op="timeline_track", track="Theme", gain_db=24)
    change_during(monkeypatch, 1, lambda: store.change_track(pid, tid, gain_db=-7))
    queue.append(plan(step))
    msg = "Lower the music by another 2 dB." if workspace == "script" else "Set the music to +24 dB."
    if workspace == "script":
        result = book(desk, studio, msg, line=None, lang=lang)
        expected = "saved book" if lang == "en" else "书籍内容"
    else:
        result = ask(desk, msg, clip=None, lang=lang)
        expected = "timeline changed" if lang == "en" else "时间线已更改"
    assert "token" not in result and "audio" not in result
    assert expected in result["detail"]
    assert len(log) == 1 and store.load(pid).track(tid).gain_db == -7


@pytest.mark.parametrize("whole", [True, False], ids=["whole-book", "current-chapter"])
def test_book_scope_only_rechecks_relevant_chapters(desk, studio, model, monkeypatch, whole):
    shelf = studio.workflow.shelf
    other = shelf.chapters.find(studio.context["book"], 2)
    change_during(monkeypatch, 1, lambda: shelf.chapters.store.add_track(other.id, "Manual layer", "music"))
    before = rows(studio)
    queue, _ = model
    queue.extend([plan(dict(op="pace", speakers=["narrator"], direction="faster", percent=10)), KEEP])
    # The editor's scope decides which chapters the request tracks: the book, or the open chapter.
    scope = dict(enhance="book") if whole else {}
    result = book(desk, studio, "Make the narrator 10% faster.", line=None, **scope)
    assert bool(result.get("token")) == (not whole)
    if whole:
        assert "saved book" in result["detail"]
    assert rows(studio) == before
    assert any(t.name == "Manual layer" for t in shelf.chapters.store.load(other.id).tracks)


def test_passive_speech_checks_are_not_edits(desk, studio, model, monkeypatch):
    add_music(studio)

    def update():
        saved = project(studio)
        clip = book_project.narration_clips(saved)[0]
        clip.checks["transcript"] = dict(take=clip.take, text="Current take")
        studio.workflow.plans.store.save(saved)

    change_during(monkeypatch, 1, update)
    queue, _ = model
    queue.extend([plan(dict(op="backing_track", layer="music", gain_change_db=-3)), KEEP])
    result = book(desk, studio, "把本章配乐调低3分贝。", line=None, lang="zh")
    assert result.get("token") and result.get("audio")
