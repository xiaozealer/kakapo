"""Behavioral review of #161. Run with python -m pytest -q test_review_round3.py from the checkout root."""

from pathlib import Path
from threading import Thread

from kakapo.studio.conversation import commits, effects
from tests.test_commit_receipts import act, timeline
from tests.test_commit_receipts import desk as desk
from tests.test_commit_receipts import sfx as sfx
from tests.test_commit_receipts import studio as studio


def test_concurrent_export_does_not_turn_a_private_preview_into_a_save(desk):
    turns = desk.service.turns
    other = Path(turns.workspace) / "studio/exports/other-project-mix.wav"
    other.parent.mkdir(parents=True, exist_ok=True)

    def render(cancel):
        other_writer = Thread(target=other.write_bytes, args=(b"other job",))
        other_writer.start()
        other_writer.join()
        return dict(title="Private preview complete")

    card = turns.present(timeline(desk), dict(confirm="Render", title="Preview", render=render), scope="Clip")
    result = act(desk, card)
    assert other.exists()
    assert (result["outcome"], result.get("effects", [])) == ("rendered", [])


def test_incomplete_scan_cannot_prove_nothing_changed(tmp_path, monkeypatch):
    output = tmp_path / "studio" / "exports"
    output.mkdir(parents=True)
    real_scan = effects.os.scandir

    def unreadable(path):
        if str(path) == str(output):
            raise PermissionError("simulated unreadable folder")
        return real_scan(path)

    monkeypatch.setattr(effects.os, "scandir", unreadable)
    receipt = commits.Receipt(tmp_path, commits.Root(), (), kind="apply", ident="r", effects=("export",))
    (output / "mix.wav").write_bytes(b"published")
    status, _ = commits.reconcile(tmp_path, receipt.public())
    assert status == "unknown"


def test_in_place_file_change_beyond_listing_limit_is_uncertain(tmp_path, monkeypatch):
    monkeypatch.setattr(effects, "MAX_ENTRIES", 2)
    output = tmp_path / "studio" / "exports"
    album = output / "album"
    album.mkdir(parents=True)
    (output / "already.wav").write_bytes(b"existing")
    track = album / "track.wav"
    track.write_bytes(b"before")
    receipt = commits.Receipt(tmp_path, commits.Root(), (), kind="apply", ident="r", effects=("export",))
    track.write_bytes(b"after")
    assert commits.reconcile(tmp_path, receipt.public())[0] == "unknown"


def test_partial_rollback_does_not_report_everything_restored(desk):
    turns = desk.service.turns
    destination = Path(turns.workspace) / "studio/exports/created-during-apply.wav"
    destination.parent.mkdir(parents=True, exist_ok=True)
    before = desk.store.load(desk.p.id).clip("c2").gain_db

    def execute():
        # The edit touched a clip outside its approved scope, and it also published an export.
        desk.store.level_clip(desk.p.id, "c2", -9)
        destination.write_bytes(b"saved")
        commits.observe("export", "created-during-apply.wav", "added")

        def undo():
            desk.store.level_clip(desk.p.id, "c2", before)
            return {"title": "Restored clip"}

        return dict(title="Done", undo=undo)

    card = turns.present(timeline(desk), dict(confirm="Apply", title="Change c1 and export", execute=execute, subjects=[dict(kind="clip", id="c1")], effects=["export"]), scope="Clip")
    result = act(desk, card, status=409)
    assert desk.store.load(desk.p.id).clip("c2").gain_db == before
    assert not destination.exists() or result["outcome"] == "unknown", result
