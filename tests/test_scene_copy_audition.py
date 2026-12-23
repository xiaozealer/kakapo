"""An editable dialogue copy can be auditioned through its last selected line."""
import io
import wave

import numpy as np
import pytest
import soundfile as sf

from kakapo.studio.chapter_strip import EXPORT_SR
from kakapo.studio.conversation import mix_audio
from kakapo.studio.conversation.preview import sample
from tests.chapter_fixture import rows
from tests.test_assistant_books import studio as studio
from tests.test_book_settings_actions import preview
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_production_ops import book as book


@pytest.fixture
def passage(studio, book):
    script = rows(studio)
    path = "studio/cache/sp_long_scene.wav"
    time = np.arange(45 * EXPORT_SR) / EXPORT_SR
    sf.write(studio.workflow.engine.root / path, .12 * np.sin(2 * np.pi * 213 * time), EXPORT_SR)
    script[1]["res"] = dict(script[1]["res"], path=path, dur=45)
    studio.workflow.shelf.save_lines(book["book"], 1, script)
    return dict(book, startLine=2, endLine=4)


def test_audition_tail_before_creating_a_copy_then_compare_with_saved_scene(desk, studio, passage):
    def snapshot():
        return rows(studio), {p.id: p.to_dict() for p in desk.store.list()}, desk.store.artifacts.keys()

    before = snapshot()
    draft = preview(desk, passage, "copy_scene", spatial=True)
    item, = draft["audio"]
    url = item["url"]
    assert isinstance(desk.service.turns.read_audio(url.rsplit("/", 1)[1]), mix_audio.Track)
    probe = desk.client.get(url, headers={"Range": "bytes=0-1"})
    assert probe.status_code == 206 and probe.content == b"RI"
    header = desk.client.get(url, headers={"Range": "bytes=0-43"})
    with wave.open(io.BytesIO(header.content)) as wav:
        assert wav.getframerate() == EXPORT_SR and wav.getnchannels() == wav.getsampwidth() == 2
        frames = wav.getnframes()
    start = frames - EXPORT_SR
    assert start > 45 * EXPORT_SR
    tail = desk.client.get(url, headers={"Range": f"bytes={44 + 4 * start}-"})
    assert tail.status_code == 206 and len(tail.content) == 4 * EXPORT_SR
    audio = np.frombuffer(tail.content, "<i2").reshape(-1, 2)
    left, right = np.std(audio, axis=0)
    assert right > left > 1000  # Teo, the final selected speaker, sits to the right.
    assert snapshot() == before

    receipt = act(desk, draft)
    copy, = [p for p in desk.store.list() if p.id not in before[1]]
    assert [clip.payload["source"]["line"] for clip in copy.clips.values()] == [2, 3, 4]
    assert frames / EXPORT_SR == pytest.approx(desk.store.duration_s(copy), abs=1 / EXPORT_SR)
    saved = sample(copy, desk.store.artifacts, start / EXPORT_SR, 1)
    np.testing.assert_allclose(audio, sf.read(io.BytesIO(saved), dtype="int16")[0], atol=1)
    act(desk, receipt, undo=True)
    assert snapshot() == before
