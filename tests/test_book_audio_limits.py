"""A time, speaker or scene limit on a book mix must not become a chapter-wide edit."""



from kakapo.studio.assistant_book_edit import Bound
from kakapo.studio.book_scope import Scope
from tests.test_assistant_books import bed, run
from tests.test_assistant_books import studio as studio
from tests.test_conversation import desk as desk
from tests.test_conversation_protected import chat as chat
from tests.test_conversation_score import book as book


def test_repair_does_not_fall_back_to_an_unrelated_selected_speaker(studio):
    for speakers in (["Martin"], ["小红"], ["Nia", "Teo"]):
        assert run(studio, "repair", args=dict(speakers=speakers))["action"] == "refused", speakers
    assert run(studio, "repair", args=dict(speakers=["Teo"]))["title"] == "Chapter 1, line 4"
    assert run(studio, "repair")["title"] == "Chapter 1, line 2"
    assert run(studio, "repair", args=dict(first_line=2), lang="zh")["title"] == "第 1 章第 2 行"


def test_flags_and_speakers_are_joint_constraints(studio):
    bound = Bound(studio, Scope.of(studio.context, "review"))
    previous = dict(book=bound.bid, origin=1, version=bound.version, kind="review", flags=[(1, 1)])
    flagged = dict(flagged=True)
    assert run(studio, "repair", previous, dict(speakers=["Teo"]), flagged)["action"] == "refused"
    assert run(studio, "repair", previous, dict(speakers=["Nia"]), flagged)["title"] == "Chapter 1, line 2"
    assert run(studio, "repair", dict(previous, version="old"), None, flagged)["action"] == "refused"


def test_a_sound_binds_only_its_typed_lines(studio):
    assert bed(studio, "rain", args=dict(first_line=1))["state"]["first"] == 0
    other = bed(studio, "rain", args=dict(chapter=2, first_line=4))["state"]
    assert (other["chapter"], other["first"], other["last"]) == (2, 3, 3)
    assert bed(studio, "rain", args=dict(whole_book=True))["action"] == "refused"
