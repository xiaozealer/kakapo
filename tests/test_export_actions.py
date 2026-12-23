"""Saved exports are selected by snapshot, never by filename supplied by the model."""

import json
import shutil
from pathlib import Path

import pytest
import soundfile as sf

from kakapo import exports
from tests.test_action_registry import actions, post
from tests.test_assistant_books import studio as studio
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_delivery_ops import install_chapter_export
from tests.test_history_ops import CTX, audio, show
from tests.test_history_ops import history as history


def test_explicit_foreground_handoff_only(desk, history):
    ops = {"open_export", "delete_export", "rename_export", "reexport_chapter"}
    assert ops <= actions(desk, CTX).keys()
    assert not ops.intersection(actions(desk, CTX, external=True))
    assert not ops.intersection(actions(desk, {"workspace": "timeline", "project": desk.p.id}))
    result = show(desk, "open_export", mode="reveal", number=1)
    assert result["command"] == "export_handoff" and result["commandArgs"]["mode"] == "reveal"
    assert history.root not in str(result)
    for fields in [
        dict(op="open_export", mode="source", number=1),
        dict(op="reexport_chapter", title="雨后"),
        dict(op="rename_export", title="雨后", new_title="../elsewhere"),
    ]:
        post(desk, "preview", CTX, 409, steps=[fields])


@pytest.mark.parametrize("op", ["rename_export", "delete_export"])
def test_changes_are_staged_and_reversible_with_attribution(desk, history, op):
    root = Path(history.kept)
    side = root / ("Overnight.wav" + exports.SIDE)
    side.write_text(json.dumps({"project": desk.p.id, "file": "Overnight.wav"}))
    (root / "index.json").write_text(json.dumps({"Overnight.wav": {"title": "Original"}}))
    args = show(desk, "open_export", mode="source", title="Original")["commandArgs"]
    assert args["mode"] == "source" and args["source"] == desk.p.id
    before = {f.name: f.read_bytes() for f in root.iterdir()}
    card = show(desk, op, title="Original", **({"new_title": "新名字"} if op == "rename_export" else {}))
    assert card["token"] and all((root / f).read_bytes() == content for f, content in before.items())
    result = act(desk, card)
    assert not (root / "Overnight.wav").exists() and not side.exists() and result.get("undo")
    if op == "rename_export":
        assert (root / "新名字.wav").read_bytes() == before["Overnight.wav"]
        assert json.loads((root / ("新名字.wav" + exports.SIDE)).read_text())["file"] == "新名字.wav"
    act(desk, result, undo=True)
    assert {f.name: f.read_bytes() for f in root.iterdir()} == before


def test_collision_sidecar_link_and_changed_file_block_edits(desk, history):
    root = Path(history.kept)
    side = root / ("Overnight.wav" + exports.SIDE)
    side.symlink_to(root / "雨后.mp3")
    post(desk, "preview", CTX, 409, steps=[dict(op="delete_export", title="Overnight")])
    side.unlink()
    card = show(desk, "rename_export", title="Overnight", new_title="Taken")
    original = audio(root, "Taken.wav").read_bytes()
    act(desk, card, status=409)
    assert (root / "Taken.wav").read_bytes() == original
    delete = show(desk, "delete_export", title="Overnight")
    (root / "Overnight.wav").write_bytes(b"new version")
    act(desk, delete, status=409)
    assert (root / "Overnight.wav").read_bytes() == b"new version"
    saved = act(desk, show(desk, "delete_export", title="Taken"))
    (root / "Taken.wav").write_bytes(b"newer")
    act(desk, saved, undo=True, status=409)
    assert (root / "Taken.wav").read_bytes() == b"newer"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg required")
def test_stale_chapter_reexport_preserves_original_until_approved_and_can_undo(desk, studio, history):
    install_chapter_export(studio, desk)
    bid = studio.context["book"]
    folder = Path(history.root) / "studio/books" / bid / "export"
    original = audio(folder, "001 Former title.mp3", stamp=100)
    (folder / ".1.json").write_text(json.dumps({"files": ["old.wav"]}))
    before = original.read_bytes()
    card = show(desk, "reexport_chapter", title="Former title")
    assert original.read_bytes() == before and card.get("token")
    done = act(desk, card)
    [new] = folder.glob("001 *.mp3")
    assert sf.info(new).duration > 3 and new.read_bytes() != before
    act(desk, done, undo=True)
    assert list(folder.glob("001 *.mp3")) == [original] and original.read_bytes() == before


@pytest.mark.parametrize("action", ["delete", "rename"])
def test_failed_library_change_restores_media_and_metadata(desk, history, monkeypatch, action):
    root = Path(history.kept)
    side = root / ("Overnight.wav" + exports.SIDE)
    side.write_text(json.dumps({"project": desk.p.id, "file": "Overnight.wav"}))
    (root / "index.json").write_text(json.dumps({"Overnight.wav": {"title": "Old"}}))
    before = {f.name: f.read_bytes() for f in root.iterdir()}
    original = getattr(history, action)

    def interrupted(*args):
        original(*args)
        raise ValueError("interrupted after saving")

    monkeypatch.setattr(history, action, interrupted)
    params = dict(new_title="New") if action == "rename" else {}
    card = show(desk, action + "_export", title="Old", **params)
    act(desk, card, status=409)
    assert {f.name: f.read_bytes() for f in root.iterdir()} == before


def test_undo_refuses_to_overwrite_new_export_metadata(desk, history):
    root = Path(history.kept)
    index = root / "index.json"
    index.write_text(json.dumps({"Overnight.wav": {"title": "Old"}}))
    done = act(desk, show(desk, "rename_export", title="Old", new_title="New"))
    newer = json.dumps({"New.wav": {"title": "New"}, "雨后.mp3": {"title": "Newer"}})
    index.write_text(newer)
    act(desk, done, status=409, undo=True)
    assert index.read_text() == newer and (root / "New.wav").is_file()


def test_invalid_source_and_damaged_index_do_not_expose_metadata_or_authorize_edits(desk, history):
    root = Path(history.kept)
    side = root / ("Overnight.wav" + exports.SIDE)
    side.write_text(json.dumps({"project": "/unlisted/path"}))
    response = post(desk, "preview", CTX, 409, steps=[dict(op="open_export", mode="source", title="Overnight")])
    assert "/unlisted/path" not in str(response)
    side.unlink()
    (root / "index.json").write_text(json.dumps({"Overnight.wav": None}))
    post(desk, "preview", CTX, 409, steps=[dict(op="delete_export", title="Overnight")])
    assert (root / "Overnight.wav").exists()


@pytest.mark.parametrize("op,fields", [
    ("delete_export", {}), ("rename_export", {"new_title": "Final"}), ("open_export", {"mode": "reveal"}),
    ("audition_export", {}),
])
def test_export_selector_must_be_an_exact_saved_title(desk, history, op, fields):
    # The typed title is the authority. It must match one saved export exactly; a prefix never selects one.
    root = Path(history.kept)
    audio(root, "Overnight Mix.wav")
    audio(root, "雨后散步.mp3")
    original = {f.name: f.stat().st_mtime_ns for f in root.iterdir()}
    for partial, exact in [("Overnight Mi", "Overnight Mix"), ("雨后散", "雨后散步")]:
        post(desk, "preview", CTX, 409, steps=[dict(op=op, title=partial, **fields)])
        card = post(desk, "preview", CTX, steps=[dict(op=op, title=exact, **fields)])
        assert card["action"] == op and exact in card["detail"]
    assert original == {f.name: f.stat().st_mtime_ns for f in root.iterdir()}


def test_only_the_numbered_export_is_changed_and_undo_restores_it(desk, history):
    root = Path(history.kept)
    original = {f.name: f.read_bytes() for f in root.iterdir()}
    card = post(desk, "preview", CTX, message="Delete export 1, leave export 2 alone.",
                steps=[dict(op="delete_export", number=1)])
    assert card.get("token") and "雨后" in card["detail"]
    assert {f.name: f.read_bytes() for f in root.iterdir()} == original
    result = act(desk, card)
    assert (root / "Overnight.wav").read_bytes() == original["Overnight.wav"]
    assert not (root / "雨后.mp3").exists()
    act(desk, result, undo=True)
    assert {f.name: f.read_bytes() for f in root.iterdir()} == original


def test_rename_card_names_the_typed_source_and_destination(desk, history):
    card = post(desk, "preview", CTX, message="Rename Overnight to 'Overnight 1'",
                steps=[dict(op="rename_export", title="Overnight", new_title="Overnight 1")])
    assert card.get("token") and card["detail"].startswith("Overnight") and card["detail"].endswith("Overnight 1")


def test_reexport_selects_only_the_exact_chapter_title(desk, studio, history):
    install_chapter_export(studio, desk)
    folder = Path(history.root) / "studio/books" / studio.context["book"] / "export"
    files = [audio(folder, f"{n:03d} {name}.mp3", stamp=100 + n) for n, name in enumerate(["Pier", "Pier Six"], 1)]
    for n in (1, 2):
        (folder / f".{n}.json").write_text(json.dumps({"files": ["old.wav"]}))
    step = {"op": "reexport_chapter"}
    post(desk, "preview", CTX, 409, steps=[dict(step, title="Pier S")])
    card = post(desk, "preview", CTX, steps=[dict(step, title="Pier Six")])
    assert card.get("token") and "Pier Six" in card["detail"]
    assert all(p.exists() for p in files)
