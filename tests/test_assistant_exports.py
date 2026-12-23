"""Export safety through the scripted assistant: generated tones and local subtitle files, no personal media."""
import shutil
from pathlib import Path

import pytest

from kakapo import exports
from tests.test_assistant_book_crowd import sfx as sfx  # noqa: F401
from tests.test_assistant_books import studio as studio  # noqa: F401
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model  # noqa: F401
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk  # noqa: F401
from tests.test_projects_api import wav_bytes


def output(desk):
    return Path(desk.service.workflow.engine.root) / exports.KEPT


def add_recording(desk, name="Guest"):
    key = desk.store.artifacts.put_bytes(wav_bytes(4, sr=24000, ch=2, freq=461, amp=.12), "wav")
    desk.p, c = desk.store.attach_media(desk.p.id, name + ".wav", key)
    return c


def timed(desk, **overrides):
    clip = desk.p.clip("c1")
    transcript = dict(take=clip.take, lang="en", segments=[
        dict(start=0, end=.4, text="Before the trim."),
        dict(start=.725, end=1.625, text="Look <here> &\n   listen!"),
        dict(start=2.8, end=4.1, text="Thank you."),
        dict(start=4.7, end=4.9, text="After the trim."),
    ])
    clip.checks["transcript"] = {**transcript, **overrides}
    desk.store.save(desk.p)


@pytest.fixture
def typed(model):
    """The scripted model proposes one export call. Any later review keeps the audition."""
    queue, log = model

    def propose(**fields):
        queue.clear()  # A new request starts a new script.
        queue.extend([plan(dict(op="export", **fields)), KEEP, KEEP])
        return log

    return propose


@pytest.mark.parametrize("extension", ["srt", "vtt"])
def test_approved_subtitles_are_clip_relative_and_plain_text(desk, typed, extension):
    timed(desk)
    before = stamp(desk)
    typed(target="selected", format=extension)
    draft = ask(desk, f"Export this clip's captions as {extension.upper()}")
    assert "links" not in draft and "Look" not in str(draft) and extension.upper() in draft["detail"], draft
    result = act(desk, draft)
    assert not result.get("audio") and not result.get("refresh")
    item, = result["links"]
    assert item["target"] == "subtitle" and item["filename"] == "Interview." + extension
    srt = "1\n00:00:00,125 --> 00:00:01,025\nLook &lt;here&gt; &amp; listen!\n\n2\n00:00:02,200 --> 00:00:03,500\nThank you.\n"
    assert item["text"] == (srt if extension == "srt" else "WEBVTT\n\n" + srt.replace(",", "."))
    assert stamp(desk) == before and not list(output(desk).glob("*"))
    act(desk, draft, status=409)


def test_subtitle_confirmation_binds_the_saved_text(desk, typed):
    timed(desk)
    typed(target="selected", format="srt")
    draft = ask(desk, "Export SRT")
    assert draft.get("token"), draft
    timed(desk, segments=[dict(start=1, end=2, text="Different.")])
    act(desk, draft, status=409)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_preview_and_save_each_recheck_current_takes(desk, typed):
    typed(target="selected", format="wav", clean=True)
    draft = ask(desk, "Clean up this recording and export it as WAV")
    assert draft.get("token"), draft
    desk.store.change_clip(desk.p.id, "c1", gain_db=-1)
    act(desk, draft, status=409)
    typed(target="selected", format="wav", target_lufs=-17)
    preview = act(desk, ask(desk, "Normalize the selected recording to -17 LUFS then export WAV"))
    assert "-17 LUFS" in preview["detail"]
    desk.store.change_clip(desk.p.id, "c1", gain_db=-2)
    act(desk, preview, status=409)
    assert not list(output(desk).glob("*"))


def test_separate_exports_and_attribution_do_not_clobber_prior_copies(desk, typed):
    add_recording(desk, "Interview")
    initial = stamp(desk)
    typed(target="recordings", format="wav")
    first = act(desk, ask(desk, "Export all recordings as WAVs"))
    assert len(first["audio"]) == 2
    folder = output(desk)
    files = sorted(folder.glob("*.wav"))
    assert len(files) == 2
    files[0].unlink()  # The remaining licence sidecar still owns this name.
    old = {path: path.read_bytes() for path in folder.iterdir()}
    typed(target="recordings", format="wav")
    result = act(desk, ask(desk, "Export all recordings as WAVs"))
    assert len(result["audio"]) == 2
    assert not files[0].exists() and len(list(folder.glob("*.wav"))) == 3
    assert all(path.read_bytes() == value for path, value in old.items())
    project, = exports.Library(desk.service.workflow.engine.root, None).projects()
    assert project["project"] == {"id": desk.p.id, "name": desk.p.name}
    assert len(project["items"]) == 3 and stamp(desk) == initial


def test_save_error_rolls_back_only_this_jobs_copies(desk, typed, monkeypatch):
    from kakapo.studio.conversation import recording_export
    add_recording(desk)
    typed(target="recordings", format="wav")
    draft = ask(desk, "Export all recordings as WAVs")
    assert draft.get("token"), draft
    folder = output(desk)
    folder.mkdir(parents=True, exist_ok=True)
    old = folder / "Already mine.wav"
    old.write_bytes(b"mine")
    original = recording_export.os.link

    def fail_second_audio(src, dst, *args, **kwargs):
        if Path(dst).parent == folder and str(dst).endswith(".wav") and len(list(folder.glob("*.wav"))) > 1:
            raise OSError("synthetic disk error")
        return original(src, dst, *args, **kwargs)

    monkeypatch.setattr(recording_export.os, "link", fail_second_audio)
    act(desk, draft, status=500)
    assert list(folder.iterdir()) == [old] and old.read_bytes() == b"mine"


def test_export_cannot_be_redirected_using_a_workspace_symlink(desk, typed):
    folder = output(desk)
    outside = folder.parent / "elsewhere"
    outside.mkdir()
    folder.symlink_to(outside, target_is_directory=True)
    typed(target="selected", format="wav")
    draft = ask(desk, "Export selected clip as WAV")
    assert draft.get("token"), draft
    act(desk, draft, status=409)
    assert not list(outside.iterdir())


def test_edited_copy_cannot_silently_drop_ai_attribution(desk, typed):
    key = desk.store.artifacts.put_bytes(wav_bytes(3, freq=171), "wav", origin="made", op="speak/1")
    desk.p, _ = desk.store.attach_media(desk.p.id, "Synth.wav", key)
    log = typed(target="recordings", format="wav", clean=True)
    reply = ask(desk, "Clean up all recordings and export WAVs")
    assert "token" not in reply and not list(output(desk).glob("*")), reply
    refusal = log[-1][0]["rejected"][-1]
    assert refusal["status"] == "refused" and refusal["nothing_ran"] and "imported" in refusal["reason"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
def test_audio_bytes_changed_after_preview_are_never_published(desk, typed):
    typed(target="selected", format="wav", clean=True)
    preview = act(desk, ask(desk, "Clean up the selected recording and export as WAV"))
    before = stamp(desk)
    path = desk.store.recording_path(desk.p.clip("c1").take)
    path.write_bytes(wav_bytes(3, freq=919))
    act(desk, preview, status=409)
    assert stamp(desk) == before and not list(output(desk).glob("*"))
