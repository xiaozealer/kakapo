"""Scripted decisions distinguish export binding from model language skill."""

import pytest
import soundfile as sf

from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_exports import add_recording, output, timed
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book


@pytest.fixture
def typed(model):
    queue, _ = model

    def propose(**fields):
        queue.append(plan(dict(op="export", **fields)))

    return propose


@pytest.mark.parametrize("message", [
    "I'd like a WAV copy of this recording for my headphones.",
    "请给我一份选中片段的 WAV，方便我回去听。",
    "Une copie WAV, s’il vous plaît.",
])
def test_selection_is_bound_before_approval_without_a_command_verb(desk, typed, message):
    original = stamp(desk)
    typed(target="selected", format="wav")
    card = ask(desk, message)
    assert "Clip only" in card["detail"] and not list(output(desk).glob("*")), card
    act(desk, card)
    [path] = output(desk).glob("*.wav")
    assert sf.info(path).duration == pytest.approx(4.1, abs=.002)
    assert stamp(desk) == original
    act(desk, card, status=409)


def test_typed_project_mix_and_captions_keep_their_output_settings(desk, typed):
    typed(target="mix", format="wav", channels=1)
    card = ask(desk, "整个项目混音给我一份单声道 WAV。")
    assert "Mono" in card["detail"], card
    act(desk, card)
    [path] = output(desk).glob("*.wav")
    assert sf.info(path).channels == 1
    timed(desk)
    typed(target="selected", format="vtt")
    subtitles = ask(desk, "Could I get a WebVTT of the English captions?")
    assert "English" in subtitles["detail"], subtitles
    [item] = act(desk, subtitles)["links"]
    assert item["text"].startswith("WEBVTT") and "Before the trim" not in item["text"]


def test_typed_output_constraints_are_disclosed_before_anything_is_written(desk, typed):
    # The words reach only the model. The card states the format, channels and loudness it chose.
    typed(target="mix", format="mp3", channels=1)
    card = ask(desk, "A mono MP3 of this project would be ideal.")
    assert "Mono" in card["detail"] and "MP3" in card["detail"], card
    typed(target="recordings", format="wav", target_lufs=-17)
    card = ask(desk, "每段录音给我一份 -17 LUFS 的 WAV。")
    assert "-17 LUFS" in card["detail"] and "WAV" in card["detail"], card
    assert not list(output(desk).glob("*"))


def test_chapter_export_keeps_the_typed_mix_and_the_open_chapter(desk, studio, typed):
    sent = []

    def save(bid, n, payload):
        sent.append((bid, n, payload.mix))
        return {"url": "/chapter.mp3"}

    desk.service.export_chapter = save
    typed(mix="narration")
    card = book(desk, studio, "想要这一章的纯旁白 MP3。")
    assert card.get("token") and not sent, card
    act(desk, card)
    # The open chapter is the only target; words cannot move the export to another chapter.
    assert sent == [(studio.context["book"], studio.context["chapter"], "narration")]


def test_processing_is_explicitly_scoped_to_the_recordings(desk, typed):
    add_recording(desk)
    typed(target="recordings", format="wav", clean=True, target_lufs=-18)
    card = ask(desk, "Clean up all recordings, match their loudness at -18 LUFS, then give me separate WAVs.")
    assert "-18 LUFS" in card["detail"] and len(card["details"]) == 2, card
    assert not list(output(desk).glob("*"))
