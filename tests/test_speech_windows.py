"""A comment about dialogue can inform a mix; the card discloses whole-track and whole-chapter scope."""
import pytest

from kakapo.studio.conversation.preview import fingerprint
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_chapter_ops import add_music, project
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book


@pytest.mark.parametrize("wording,changes", [
    ("The narration is hard to hear. Lower the music by 2 dB.", dict(gain_change_db=-2)),
    ("Mute music only under the narration.", dict(mute=True)),
    ("只在有人说话的时候把配乐调低两分贝。", dict(gain_change_db=-2)),
])
def test_a_whole_chapter_backing_change_discloses_its_scope_before_approval(desk, studio, model, wording, changes):
    # Studio no longer reads speaking windows from the words. The card states the full-chapter
    # scope of the typed call, and nothing changes until the user approves it.
    add_music(studio)
    before = fingerprint(project(studio))
    queue, _ = model
    queue.extend([plan(dict(op="backing_track", layer="music", **changes)), KEEP])
    card = book(desk, studio, wording, line=None)
    assert fingerprint(project(studio)) == before
    assert card.get("token") and "full chapter" in card["detail"] and card.get("audio"), card.get("detail")
    applied = act(desk, card)
    act(desk, applied, undo=True)
    assert fingerprint(project(studio)) == before


@pytest.mark.parametrize("title", ["During narration", "对白期间"])
def test_track_names_are_not_time_limits(desk, model, title):
    desk.store.change_track(desk.p.id, "t2", name=title)
    before = stamp(desk)
    queue, _ = model
    queue.extend([plan(dict(op="timeline_track", track=title, mute=True)), KEEP])
    card = ask(desk, f"Mute track {title}.", clip=None)
    assert card.get("token") and "Entire track" in str(card["details"])
    assert [(i["kind"], i["id"]) for i in card["subjects"]] == [("track", "t2")]
    assert stamp(desk) == before


def test_context_can_inform_a_level_correction_in_mandarin(desk, studio, model):
    tid = add_music(studio)
    before = fingerprint(project(studio))
    queue, _ = model
    queue.extend([plan(dict(op="backing_track", layer="music", gain_change_db=-4)), KEEP])
    card = book(desk, studio, "按旁白的感觉，把配乐收一收，4 分贝吧。", line=None, lang="zh")
    assert card.get("token") and "整章" in card["detail"] and "整条背景轨道" in card["detail"]
    assert fingerprint(project(studio)) == before
    applied = act(desk, card)
    assert project(studio).track(tid).gain_db == -4
    act(desk, applied, undo=True)
    assert fingerprint(project(studio)) == before
