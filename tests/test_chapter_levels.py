"""Typed level changes should work across phrasings, with literal controls checked per track."""
import pytest

from kakapo.studio.conversation.preview import fingerprint
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_chapter_ops import add_music, project
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book


@pytest.mark.parametrize("msg,fields,expected", [
    ("把音乐减弱3分贝。", dict(gain_change_db=-3), -8),
    ("请将配乐衰减两点五分贝。", dict(gain_change_db=-2.5), -7.5),
    ("I'd like to lower the music by 3 dB.", dict(gain_change_db=-3), -8),
    ("For the music, can we shave off .5 decibels?", dict(gain_change_db=-.5), -5.5),
    ("Baja la música 3 dB.", dict(gain_change_db=-3), -8),
    ("Nudge the music up 2 dB.", dict(gain_change_db=2), -3),
    ("音乐设为－７分贝。", dict(gain_db=-7), -7),
    ("Music level −3 dB.", dict(gain_db=-3), -3),
    ("I'd like to attenuate it 3 dB.", dict(gain_change_db=-3), -8),
    ("Please attenuate it by ３ dB.", dict(gain_change_db=-3), -8),
    ("Set the music to +2 dB.", dict(gain_db=2), 2),
    ("This music is too loud. Take off another 2 dB.", dict(gain_change_db=-2), -7),
    ("Take it down 2 dB.", dict(gain_change_db=-2), -7),
])
def test_typed_level_changes_apply_whatever_the_phrasing(desk, studio, model, msg, fields, expected):
    tid = add_music(studio)
    desk.store.change_track(project(studio).id, tid, gain_db=-5)
    before = fingerprint(project(studio))
    queue, log = model
    step = plan(dict(op="backing_track", layer="music", **fields))
    queue.append(step)
    result = book(desk, studio, msg, line=None)
    assert fingerprint(project(studio)) == before
    assert result.get("token") and result.get("audio"), result.get("detail")
    saved = act(desk, result)
    assert project(studio).track(tid).gain_db == expected
    act(desk, saved, undo=True)
    assert fingerprint(project(studio)) == before


def test_the_models_magnitude_is_previewed_and_applied_only_on_approval(desk, studio, model):
    tid = add_music(studio)
    before = fingerprint(project(studio))
    queue, log = model
    queue.append(plan(dict(op="backing_track", layer="music", gain_change_db=-4)))
    card = book(desk, studio, "把配乐收一收，4 分贝吧。", line=None, lang="zh")
    assert not log[0][0].get("rejected")
    assert card.get("audio") and card.get("token") and fingerprint(project(studio)) == before
    saved = act(desk, card)
    assert project(studio).track(tid).gain_db == -4
    act(desk, saved, undo=True)
    assert fingerprint(project(studio)) == before
