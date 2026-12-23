"""The book tools bind their typed scope arguments and the editor selection. Request words are never read."""

from types import SimpleNamespace

import pytest

from kakapo.action_schema import ToolError
from kakapo.studio.assistant_book_sound import scene_indices
from kakapo.studio.book_scope import Clarify, Scope

BOOK = dict(chapters=[dict(n=n, include=n != 2) for n in (1, 2, 3)])
LINES = [dict(id="a", label="NARRATOR", text="At the garden."), dict(id="b", label="Kay", text="Wait!"),
         dict(id="c", label="NARRATOR", text="On the pier.")]


@pytest.mark.parametrize("mode,args,numbers,indices", [
    ("book", {}, [1, 3], [0, 1, 2]),
    ("chapter", {}, [1], [0, 1, 2]),
    ("scene", {}, [1], [1, 2]),
    ("scene", dict(first_line=1), [1], [0]),
    ("scene", dict(chapter=1), [1], [0, 1, 2]),
    ("book", dict(chapter=3), [3], [0, 1, 2]),
    ("chapter", dict(first_line=2), [1], [1]),
    ("chapter", dict(line_ids=["b", "c"]), [1], [1, 2]),
    ("chapter", dict(whole_book=True), [1, 3], [0, 1, 2]),
])
def test_book_chapter_and_scene_selection(mode, args, numbers, indices):
    req = Scope.of(dict(chapter=1, line=1, enhance=mode, startLine=2, endLine=3), "score", args=args)
    assert req.chapters(BOOK) == numbers
    assert scene_indices(SimpleNamespace(req=req), SimpleNamespace(n=numbers[0], lines=LINES)) == indices


@pytest.mark.parametrize("args", [
    dict(chapter=2, whole_book=True),
    dict(chapter=9),
    dict(whole_book=True, first_line=1),
])
def test_an_invalid_chapter_scope_is_refused(args):
    with pytest.raises(Clarify):
        Scope.of(dict(chapter=1), "score", args=args).chapters(BOOK)


def test_a_direct_selection_cannot_widen_to_another_chapter():
    for args in (dict(chapter=3), dict(whole_book=True)):
        with pytest.raises(Clarify):
            Scope.of(dict(chapter=1, line=2, direct=True), "pace", args=args).chapters(BOOK)
    with pytest.raises(Clarify):
        Scope.of(dict(chapter=1, line=2, direct=True), "pace", args=dict(first_line=1, last_line=2)).span(1, LINES)


@pytest.mark.parametrize("args", [
    dict(first_line=3, last_line=2), dict(first_line=4), dict(last_line=2),
    dict(line_ids=["a", "c"]), dict(line_ids=["z"]), dict(line_ids=["a"], first_line=2),
])
def test_invalid_lines_are_refused(args):
    with pytest.raises(Clarify):
        Scope.of(dict(chapter=1), "score", args=args).span(1, LINES)


def test_a_fixed_passage_limits_typed_lines():
    ctx = dict(chapter=1, startLine=1, endLine=2, _fixed_selection="passage")
    assert Scope.of(ctx, "pace", args=dict(first_line=2)).span(1, LINES) == [1]
    with pytest.raises(Clarify):
        Scope.of(ctx, "pace", args=dict(first_line=3)).span(1, LINES)


@pytest.mark.parametrize("args,expected", [
    ({}, ["NARRATOR", "Kay", "Lin Mei", "Lin"]),
    (dict(speakers=["Lin Mei"]), ["Lin Mei"]),
    (dict(speakers=["narrator"]), ["NARRATOR"]),
    (dict(speakers=["dialogue"]), ["Kay", "Lin Mei", "Lin"]),
    (dict(speakers=["dialogue"], exclude_speakers=["Lin Mei"]), ["Kay", "Lin"]),
    (dict(exclude_speakers=["narrator"]), ["Kay", "Lin Mei", "Lin"]),
])
def test_typed_speakers_filter_the_saved_cast_exactly(args, expected):
    lines = [dict(label=label) for label in ("NARRATOR", "Kay", "Lin Mei", "Lin")]
    matches, _ = Scope.of(dict(chapter=1), "pace", args=args).speaker_filter(lines)
    assert [line["label"] for line in lines if matches(line)] == expected


def test_an_unknown_or_contradictory_speaker_is_refused():
    lines = [dict(label="NARRATOR"), dict(label="Kay")]
    with pytest.raises(Clarify) as error:
        Scope.of(dict(chapter=1), "pace", args=dict(speakers=["Mei"])).speaker_filter(lines)
    assert error.value.tool_error is ToolError.SPEAKER
    with pytest.raises(Clarify):
        Scope.of(dict(chapter=1), "pace", args=dict(speakers=["Kay"], exclude_speakers=["Kay"])).speaker_filter(lines)


def test_the_pace_factor_is_typed():
    assert Scope.of({}, "pace", pace_direction="faster", pace_percent=10).factor() == 1.1
    assert Scope.of({}, "pace", pace_direction="slower", pace_percent=5).factor() == .95
    for direction, percent in ((None, 10), ("faster", None), ("faster", 100), ("slower", .5)):
        with pytest.raises(Clarify):
            Scope.of({}, "pace", pace_direction=direction, pace_percent=percent).factor()
