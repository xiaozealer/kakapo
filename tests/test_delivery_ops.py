"""Typed exports use the regular assistant approval and the Studio export owners."""
import json
import shutil
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from fastapi import FastAPI

from kakapo import exports
from kakapo.studio import books_api, chapter_strip
from tests.test_action_registry import actions, post
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_book_effect import _offer
from tests.test_assistant_books import rows
from tests.test_assistant_books import studio as studio
from tests.test_assistant_exports import add_recording, output, timed
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_projects_api import wav_bytes


def context(desk, **kwargs):
    return {"project": desk.p.id, "workspace": "timeline", "clip": "c1", **kwargs}


def offer(desk, *, ctx=None, message="", status=200, **fields):
    return post(desk, "preview", ctx or context(desk), status, steps=[dict(op="export", **fields)], message=message)


def test_discover_current_workflow_and_do_not_offer_direct_or_dirty_exports(desk, studio):
    menu = actions(desk, context(desk))
    assert menu["export"]["preset"] == dict(target="selected", format="wav")
    assert menu["export"]["needs_message"] is False
    assert actions(desk, context(desk, clip=None))["export"]["preset"]["target"] == "mix"
    chapter = actions(desk, studio.context)["export"]
    assert chapter["preset"] == dict(mix="current")
    assert set(chapter["parameters"]["properties"]) == {"mix"}
    for ctx in (context(desk, dirty=True), context(desk, direct=True), context(desk, rangeStart=0, rangeEnd=1),
                dict(studio.context, direct=True), dict(workspace="studio")):
        assert "export" not in actions(desk, ctx)


@pytest.mark.parametrize("target,duration", [("selected", 4.1), ("mix", 5.225)])
def test_direct_audio_is_staged_until_confirmed(desk, target, duration):
    before = stamp(desk)
    proposed = offer(desk, ctx=context(desk, lang="zh"), target=target, format="wav")
    assert proposed.get("token") and not list(output(desk).glob("*"))
    result = act(desk, proposed)
    assert result["refresh"] == "exports" and len(result["audio"]) == 1
    [path] = output(desk).glob("*.wav")
    assert sf.info(path).duration == pytest.approx(duration, abs=.002)
    info = json.loads(Path(str(path) + exports.SIDE).read_text())
    assert len(info["sources"]) == (1 if target == "selected" else 3)
    assert stamp(desk) == before
    act(desk, proposed, status=409)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_processed_batch_requires_review_and_separate_save(desk):
    add_recording(desk, "Interview")
    before = stamp(desk)
    card = offer(desk, target="recordings", format="mp3", clean=True, target_lufs=-17)
    assert "-17 LUFS" in card["detail"]
    assert [line.split(" ")[0] for line in card["details"]] == ["c1", "c4"]
    preview = act(desk, card)
    assert len(preview["audio"]) == 4 and not list(output(desk).glob("*"))
    result = act(desk, preview)
    assert len(result["audio"]) == 2
    files = list(output(desk).glob("*.mp3"))
    assert len(files) == 2 and all(sf.info(f).duration > 3.95 for f in files)
    for path in files:
        info = json.loads(Path(str(path) + exports.SIDE).read_text())
        assert info["processing"]["target"] == -17 and info["processing"]["training_allowed"] is False
    assert stamp(desk) == before


@pytest.mark.parametrize("fmt", ["srt", "vtt"])
def test_captions_only_from_selected_timed_transcript(desk, fmt):
    timed(desk)
    before = stamp(desk)
    card = offer(desk, target="selected", format=fmt)
    assert "Look" not in str(card)
    [subtitle] = act(desk, card)["links"]
    assert subtitle["target"] == "subtitle" and subtitle["filename"].endswith("." + fmt)
    assert "Look &lt;here&gt;" in subtitle["text"] and "Before the trim" not in subtitle["text"]
    assert stamp(desk) == before and not list(output(desk).glob("*"))


@pytest.mark.parametrize("bad", [
    {"target": "selection"}, {"target": "mix", "format": "zip"}, {"target": "mix", "out": "/tmp/bad"},
    {"target": "selected", "clip": "c2"}, {"target": "selected", "clean": "true"},
    {"target": "recordings", "target_lufs": -55}, {"target": "selected", "target_lufs": True},
    {"target": "mix", "mix": "narration"}, {"target": "selected", "speaker": "someone"},
])
def test_untrusted_values_excluded_by_schema(desk, bad):
    offer(desk, status=422, **bad)
    assert not list(output(desk).glob("*"))


@pytest.mark.parametrize("bad", [
    dict(target="mix", clean=True), dict(target="recordings", format="vtt"),
    dict(target="selected", format="srt", target_lufs=-20), dict(target="mix", format="srt"),
    dict(format="wav"), dict(target="selected", format="vtt"),
])
def test_no_substitution_when_requested_combination_is_unavailable(desk, bad):
    offer(desk, status=409, **bad)
    assert not list(output(desk).glob("*"))


def test_no_widening_or_wrong_clip_processing(desk):
    offer(desk, status=409, ctx=context(desk, clip=None), target="selected")
    offer(desk, status=409, ctx=context(desk, clip="c2"), target="selected", clean=True)
    offer(desk, status=409, ctx=context(desk, clip="c3"), target="selected", target_lufs=-16)
    assert not list(output(desk).glob("*"))


@pytest.mark.parametrize("target,fmt", [("mix", "wav"), ("selected", "wav"), ("selected", "vtt")])
@pytest.mark.parametrize("stale", ["bytes", "project"])
def test_stale_media_and_project_fail_before_publish(desk, target, fmt, stale):
    timed(desk)
    card = offer(desk, target=target, format=fmt)
    if stale == "bytes":
        desk.store.recording_path(desk.p.clip("c1").take).write_bytes(wav_bytes(5, sr=24000, ch=2, freq=717))
    else:
        desk.store.change_clip(desk.p.id, "c1", pan=.7)
    act(desk, card, status=409)
    assert not list(output(desk).glob("*"))


def install_chapter_export(studio, desk):
    workflow = studio.workflow
    engine = workflow.engine
    workflow.checks = workflow.takes = None
    workflow.export_chapter = lambda bid, n, mix: chapter_strip.export_chapter(
        engine.root, bid, n, workflow.plans.store, pace=engine.pace, mix=mix)
    library = exports.Library(engine.root, workflow.shelf)
    _, desk.service.export_chapter = books_api.mount(FastAPI(), workflow, library, studio.url_of)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_real_chapter_versions_preserve_takes_and_the_current_export(desk, studio):
    install_chapter_export(studio, desk)
    original = rows(studio)
    _offer(studio, "Add wind to line 3", bed="wind", line=3)["execute"]()
    ctx = dict(studio.context, lang="zh")
    current = offer(desk, ctx=ctx, mix="current")
    assert not list(studio.workflow.engine.root.rglob("*.mp3"))
    mixed = Path(act(desk, current)["audio"][0]["url"].split("path=")[1])
    stereo, rate = sf.read(mixed, always_2d=True)
    assert stereo.shape[1] == 2 and np.std(stereo[:, 0] - stereo[:, 1]) > .0002
    first = mixed.read_bytes()
    dry = act(desk, offer(desk, ctx=ctx, mix="narration"))
    path = Path(dry["audio"][0]["url"].split("path=")[1])
    mono, dry_rate = sf.read(path, always_2d=True)
    assert path.parent == output(desk) and mono.shape[1] == 1
    assert len(mono) == len(stereo) and rate == dry_rate and mixed.read_bytes() == first
    assert rows(studio) == original


def test_chapter_form_and_stale_checks(desk, studio):
    install_chapter_export(studio, desk)
    ctx = studio.context
    offer(desk, ctx=ctx, status=422, format="wav")
    card = offer(desk, ctx=ctx, mix="narration")
    lines = rows(studio)
    lines[0]["label"] = "Updated"
    studio.workflow.shelf.save_lines(ctx["book"], ctx["chapter"], lines)
    act(desk, card, status=409)
    assert not list(studio.workflow.engine.root.rglob("*.mp3"))


def test_chapter_backing_export_is_isolated_from_the_chapter_owner(desk, studio):
    install_chapter_export(studio, desk)
    _offer(studio, "Add wind to line 3", bed="wind", line=3)["execute"]()
    project = chapter_strip.find_companion(desk.store, studio.context["book"], 1)
    [cid] = [cid for track in chapter_strip.shown(project) for cid in track.clips]
    ctx = dict(studio.context, workspace="timeline", project=project.id, clip=cid, line=None)
    fields = actions(desk, ctx)["export"]["parameters"]["properties"]
    assert set(fields) == {"format"}
    offer(desk, ctx=ctx, status=422, mix="current")
    card = offer(desk, ctx=ctx, format="wav")
    assert cid in card["scope"]
    act(desk, card)
    [path] = output(desk).glob("*.wav")
    assert sf.info(path).duration == pytest.approx(2, abs=.002)
    assert not list(studio.workflow.engine.root.rglob("*.mp3"))


def test_changed_backing_bytes_prevent_publishing_the_current_mix(desk, studio):
    install_chapter_export(studio, desk)
    _offer(studio, "Add wind to line 3", bed="wind", line=3)["execute"]()
    project = chapter_strip.find_companion(desk.store, studio.context["book"], 1)
    [cid] = [cid for track in chapter_strip.shown(project) for cid in track.clips]
    card = offer(desk, ctx=studio.context, mix="current")
    desk.store.recording_path(project.clip(cid).take).write_bytes(wav_bytes(2, freq=751))
    act(desk, card, status=409)
    assert not list(studio.workflow.engine.root.rglob("*.mp3"))


def test_conversational_export_uses_the_typed_target_and_waits_for_approval(desk, model):
    queue, _ = model
    queue.extend([plan(dict(op="export", target="selected", format="wav")), plan(dict(op="export", target="mix"))])
    proposal = ask(desk, "只导出当前录音为 WAV")
    assert not list(output(desk).glob("*")) and len(queue) == 1
    assert "Clip only" in proposal["detail"]
    act(desk, proposal)
    [path] = output(desk).glob("*.wav")
    assert sf.info(path).duration == pytest.approx(4.1, abs=.002)
    assert "Current mix" in ask(desk, "Export the current mix")["detail"]


@pytest.mark.parametrize("channels,message", [(1, ""), (2, "Export project as stereo WAV"), (1, "导出单声道项目混音 wav")])
def test_project_channel_choice_is_export_only(desk, channels, message):
    old = stamp(desk)
    proposed = offer(desk, target="mix", format="wav", channels=channels, message=message)
    assert ("Mono" if channels == 1 else "Stereo") in proposed["detail"]
    act(desk, proposed)
    [file] = output(desk).glob("*.wav")
    assert sf.info(file).channels == channels and stamp(desk) == old


def test_export_channel_conflicts_are_not_ignored(desk):
    offer(desk, target="selected", channels=2, status=409)
    offer(desk, target="recordings", channels=1, status=409)
    assert not list(output(desk).glob("*"))
