"""Listen to the assistant's full chapter mixes without narrowing the approved edit."""

import io
import wave

import numpy as np
import pytest
import soundfile as sf

from kakapo.studio import chapter_strip
from kakapo.studio.conversation.preview import fingerprint, sample
from kakapo.studio.conversation.score_edit import listening_view
from tests.chapter_fixture import measured, rows
from tests.scene_reader import reader
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_chapter_effects import REQUEST, cues, story
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_conversation_protected import chat as chat
from tests.test_conversation_score import book as book
from tests.test_conversation_score import project, speech

# The scripted model proposes the score; Studio renders, binds and applies it for real.
EVERYTHING = dict(op="score", music_mood="auto", layers=["music", "ambience", "effects"])


def score(model, chat, step, message=REQUEST, **context):
    queue, _ = model
    queue.extend([plan(step), KEEP])
    return chat(message, **context)


def listen(desk, book, draft, index=0, *, status=200, **context):
    body = dict(context=dict(book.context, **context), turn=draft["turn"], index=index)
    reply = desk.client.post("/api/assistant/audition", json=body)
    assert reply.status_code == status, reply.text
    if reply.is_success:
        assert set(reply.json()) == {"audio"}
        return {item["label"]: item["url"] for item in reply.json()["audio"]}


def seek(client, url, duration, at):
    # WebKit probes two bytes, then seeks past the initial sample on the full mix clock.
    probe = client.get(url, headers={"Range": "bytes=0-1"})
    assert probe.status_code == 206 and probe.content == b"RI"
    header = client.get(url, headers={"Range": "bytes=0-43"})
    with wave.open(io.BytesIO(header.content)) as wav:
        rate, width = wav.getframerate(), wav.getnchannels() * wav.getsampwidth()
        assert wav.getnframes() / rate == pytest.approx(duration, abs=1 / rate)
        assert wav.getsampwidth() == 2
        size = 44 + wav.getnframes() * width
    assert probe.headers["content-range"] == f"bytes 0-1/{size}"
    start = 44 + round(at * rate) * width
    stop = start + rate // 8 * width
    audio = client.get(url, headers={"Range": f"bytes={start}-{stop - 1}"})
    assert audio.status_code == 206 and len(audio.content) == stop - start
    assert audio.headers["content-range"] == f"bytes {start}-{stop - 1}/{size}"
    return np.frombuffer(audio.content, "<i2").astype(np.int32)


def test_seek_both_late_bells_then_apply_and_undo_the_entire_chapter(book, desk, chat, model):
    story(book, ["The door slammed."] + [f"Nothing moved {i}." for i in range(22)] +
          ["站钟响了两声。", "Nobody moved."])
    book.model.ask = reader({"The door slammed.": ("door", "slammed"), "站钟响了两声。": ("bell", "响了", 2)})
    original, voices = fingerprint(project(book)), speech(book)
    # The whole chapter is a selection the editor sends; the words no longer widen the scope.
    proposal = score(model, chat, dict(op="score", layers=["effects"]), enhance="chapter")
    assert "all 2 passages" in " ".join(proposal["details"])
    assert any("line 1 · door" in detail for detail in proposal["details"])
    assert any("lines 21–25" in detail for detail in proposal["details"])
    draft = act(desk, proposal)
    menu = draft["auditions"]
    assert menu["kind"] == "mix" and menu["selected"] == 0
    chapter, = menu["items"]
    assert chapter["changes"] == 2 and chapter["chapter"] == 1
    assert [c["change"] for c in chapter["cues"] if "change" in c] == ["Effect · Door", "Effect · Bell"]
    assert "Chapter 1 · 0.0–45.0 s" in draft["details"][-1]
    excerpt = desk.client.get(draft["audio"][1]["url"])
    assert sf.info(io.BytesIO(excerpt.content)).duration == chapter["sample"]["end"] == 45
    first, second = [cue for cue in chapter["cues"] if "Bell" in cue["label"]]
    assert first["label"].endswith("1/2") and second["label"].endswith("2/2")
    assert first["group"] == second["group"] != chapter["cues"][0].get("group")
    assert chapter["cues"][0]["at"] < 45 < first["at"] < second["at"] < chapter["duration"]
    full = listen(desk, book, draft, enhance="chapter")
    for hit in (first, second):
        dry, mix, backing = [seek(desk.client, full[name], chapter["duration"], hit["at"])
                             for name in ("Before", "Preview mix", "Backing alone")]
        lead = seek(desk.client, full["Backing alone"], chapter["duration"], hit["at"] - .125)
        assert np.max(np.abs(backing)) > max(1000, 1.5 * np.max(np.abs(lead)))
        np.testing.assert_allclose(mix - dry, backing, atol=2)
    assert fingerprint(project(book)) == original
    receipt = act(desk, draft)
    listen(desk, book, draft, status=409, enhance="chapter")
    saved = project(book)
    assert cues(saved) == [("Door", voices[0][0]), ("Bell", voices[23][0])]
    track, = chapter_strip.shown(saved)
    start = measured(draft)
    assert all(saved.clip(cid).gain_db == pytest.approx(start[1, cid]) for cid in track.clips)
    assert book.store.times(saved)[track.clips[-1]][0] == pytest.approx(first["at"], abs=.0001)
    assert speech(book) == voices
    act(desk, receipt, undo=True)
    assert fingerprint(project(book)) == original


def test_auditioning_the_second_chapter_keeps_both_in_apply_and_undo(book, desk, chat, model):
    chapters = (1, 2)
    original = [fingerprint(project(book, n)) for n in chapters]
    voices = [speech(book, n) for n in chapters]
    draft = act(desk, score(model, chat, EVERYTHING, "Make this entire book cinematic", enhance="book"))
    menu = draft["auditions"]
    assert menu["selected"] == 0
    assert [entry["chapter"] for entry in menu["items"]] == [1, 2]
    listen(desk, book, draft, 1, status=409, chapter=2, enhance="book")
    listen(desk, book, draft, 1, status=409, dirty=True, enhance="book")
    listen(desk, book, draft, 2, status=409, enhance="book")
    mixes = {}
    for index, entry in enumerate(menu["items"]):
        assert entry["changes"] == len(entry["cues"]) == 3
        url = listen(desk, book, draft, index, enhance="book")["Preview mix"]
        mixes[entry["chapter"]] = sf.read(io.BytesIO(desk.client.get(url).content), dtype="int16")[0]
    assert not np.array_equal(mixes[1], mixes[2])
    assert [fingerprint(project(book, n)) for n in chapters] == original
    receipt = act(desk, draft)
    assert [speech(book, n) for n in chapters] == voices
    engine = book.workflow.engine
    for n in chapters:
        saved = project(book, n)
        assert len(cues(saved)) == 3
        layout = chapter_strip.layout(engine.root, rows(book, n), engine.pace)
        applied = sample(listening_view(saved, layout), book.store.artifacts)
        np.testing.assert_allclose(mixes[n], sf.read(io.BytesIO(applied), dtype="int16")[0], atol=1)
    act(desk, receipt, undo=True)
    assert [fingerprint(project(book, n)) for n in chapters] == original


def test_locking_one_chapter_invalidates_the_whole_menu_and_approval(book, desk, chat, model):
    draft = act(desk, score(model, chat, EVERYTHING, "Make this entire book cinematic", enhance="book"))
    edited = rows(book, 2)
    edited[0]["locked"] = True
    book.workflow.shelf.save_lines(book.bid, 2, edited)
    before = [fingerprint(project(book, n)) for n in (1, 2)]
    for index in (0, 1):
        listen(desk, book, draft, index, status=409, enhance="book")
    act(desk, draft, status=409)
    assert [fingerprint(project(book, n)) for n in (1, 2)] == before
    assert rows(book, 2)[0]["locked"]
