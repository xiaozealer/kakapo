"""Effects outside project and book records: observed through one interface, counted as changes, seen after a restart."""
from threading import Thread

import pytest

from kakapo import storage
from kakapo.studio.conversation import commits, effects


def _receipt(ws, **kw):
    return commits.Receipt(ws, commits.Root(), [commits.Claim((), within=True)], kind="apply", ident="r", **kw)


def test_a_declared_area_is_scanned_and_caches_are_never_effects(tmp_path):
    (tmp_path / "studio" / "exports").mkdir(parents=True)
    receipt = _receipt(tmp_path, effects=("export",))
    (tmp_path / "studio" / "exports" / "Chapter 1.mp3").write_bytes(b"x")
    (tmp_path / "studio" / "cache").mkdir()
    (tmp_path / "studio" / "cache" / "abc.wav").write_bytes(b"x")
    evidence = receipt.evidence()
    assert evidence.changed and not evidence.changes
    assert [(e.kind, e.change) for e in evidence.effects] == [("export", "added")]
    assert "cache" not in str(evidence.effects)


def test_an_operation_reports_its_own_effect_and_it_is_logged_as_it_happens(tmp_path):
    seen = []
    receipt = _receipt(tmp_path, log=seen.append)
    with receipt.watch():
        commits.observe("model", "speech model", "added")
    commits.observe("model", "outside any action")  # no receipt: nothing to report to
    assert [e.name for e in receipt.evidence().effects] == ["speech model"]
    assert [e.name for e in seen] == ["speech model"]


def test_an_action_owns_what_it_publishes_and_never_another_jobs_publication(tmp_path):
    exports = tmp_path / "studio" / "exports"
    exports.mkdir(parents=True)

    def publish(name):
        with storage.atomic_output(exports / name) as tmp:
            open(tmp, "wb").write(b"x")
    receipt = _receipt(tmp_path, effects=("export",))
    with receipt.watch():
        publish("mine.wav")  # undeclared kinds would be owned the same way: it published in its own context
        other = Thread(target=publish, args=("theirs.wav",))
        other.start()
        other.join()
    assert [(e.kind, e.name) for e in receipt.evidence().effects] == [("export", "studio/exports/mine.wav")]


def test_a_registered_area_is_observed_like_the_core_ones(tmp_path):
    effects.area("plugin-test-area", lambda ws: "work/plugin-test")
    try:
        (tmp_path / "work" / "plugin-test").mkdir(parents=True)
        receipt = _receipt(tmp_path, effects=("plugin-test-area",))
        (tmp_path / "work" / "plugin-test" / "state.json").write_text("{}")
        assert {e.kind for e in receipt.evidence().effects} == {"plugin-test-area"}
    finally:
        effects._AREAS.pop("plugin-test-area", None)


def test_restart_reports_unknown_when_an_area_changed_or_an_effect_was_logged(tmp_path):
    (tmp_path / "studio").mkdir()
    logged = _receipt(tmp_path, effects=("setting",)).public()
    assert commits.reconcile(tmp_path, logged) == ("interrupted", ())
    (tmp_path / "studio" / "custom").mkdir()
    (tmp_path / "studio" / "custom" / "settings.json").write_text("{}")
    outcome, changed = commits.reconcile(tmp_path, logged)
    assert outcome == "unknown" and changed[0]["kind"] == "setting"
    logged_before = _receipt(tmp_path).public()
    outcome, changed = commits.reconcile(tmp_path, logged_before, [dict(kind="voice", id="Narrator", change="added")])
    assert outcome == "unknown" and changed[0]["id"] == "Narrator"


def test_declared_effects_that_cannot_be_checked_are_never_no_effect(tmp_path):
    logged = dict(_receipt(tmp_path, effects=("model",)).public())
    logged.pop("areas")  # an older receipt, or one whose areas could not be read
    outcome, changed = commits.reconcile(tmp_path, logged)
    assert outcome == "unknown" and changed[0]["kind"] == "model"


# An incomplete walk, a concurrent job or a missing effect event cannot prove completion.
def _export_receipt(ws):
    return commits.Receipt(ws, commits.Root(), (), kind="apply", ident="r", effects=("export",))


@pytest.mark.parametrize("unreadable", ["before", "after"])
def test_missing_scan_is_not_creation_or_deletion(tmp_path, monkeypatch, unreadable):
    folder = tmp_path / "studio/exports"
    folder.mkdir(parents=True)
    (folder / "kept.wav").write_bytes(b"original")
    original = effects.os.scandir
    phase = "before"

    def scan(path):
        if phase == unreadable and str(path) == str(folder):
            raise PermissionError("unavailable")
        return original(path)

    monkeypatch.setattr(effects.os, "scandir", scan)
    r = _export_receipt(tmp_path)
    phase = "after"
    e = r.evidence()
    assert e.uncertain == ("export",)
    assert not e.effects, e


def test_foreign_nested_publish_does_not_belong_to_idle_action(tmp_path):
    folder = tmp_path / "studio/exports"
    folder.mkdir(parents=True)
    def publish():
        (folder / "session").mkdir()
        with storage.atomic_output(folder / "session/other.wav") as tmp:
            with open(tmp, "wb") as fh:
                fh.write(b"other")
    r = _export_receipt(tmp_path)
    with r.watch():
        writer = Thread(target=publish)
        writer.start()
        writer.join()
    assert (folder / "session/other.wav").is_file()
    assert not r.evidence().effects


def test_nested_export_is_not_proof_of_no_change(tmp_path):
    path = tmp_path / "studio/exports/show/disc/chapter/track.wav"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"before")
    r = _export_receipt(tmp_path)
    logged = r.public()
    path.write_bytes(b"after")
    assert commits.reconcile(tmp_path, logged)[0] == "unknown"


def test_scanner_tracks_links_without_opening_their_targets(tmp_path, monkeypatch):
    link = tmp_path / "studio/exports/mix.wav"
    link.parent.mkdir(parents=True)
    target = tmp_path / "source.wav"
    target.write_bytes(b"x" * (effects.SMALL + 1))
    try:
        link.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"Cannot create a symbolic link on this system: {exc}")

    def unexpected_open(*args, **kwargs):
        pytest.fail("Scanning a symlink must not open its target")

    with monkeypatch.context() as patch:
        patch.setattr(type(link), "open", unexpected_open)
        before = effects.fingerprint(tmp_path, ("export",))
        link.unlink()
        link.symlink_to(tmp_path / "missing.wav")
        after = effects.fingerprint(tmp_path, ("export",))
    assert effects.diff(before, after) == [("export", str(link.relative_to(tmp_path)), "updated")]


@pytest.mark.parametrize("change", ["switch", "narrator"])
@pytest.mark.parametrize("relative", [False, True])
def test_voice_bank_reconciles_if_publish_log_missing(tmp_path, monkeypatch, change, relative):
    from kakapo.tts import banks

    if relative:
        monkeypatch.chdir(tmp_path.parent)
    workspace = tmp_path.name if relative else tmp_path
    banks.create(tmp_path, "studioB")
    banks.set_active(tmp_path, banks.DEFAULT)
    banks.write_meta(tmp_path, banks.DEFAULT, {"narrator": "A"})
    r = commits.Receipt(workspace, commits.Root(), (), kind="apply", ident="r", effects=("voice",))
    logged = r.public()
    assert commits.reconcile(tmp_path, logged) == ("interrupted", ())
    with r.watch():
        if change == "switch":
            banks.set_active(tmp_path, "studioB")
        else:
            banks.write_meta(tmp_path, banks.DEFAULT, {"narrator": "B"})
    assert r.evidence().effects
    # Restart at the point where the data is durable but the separate effect event is missing.
    assert commits.reconcile(workspace, logged)[0] == "unknown"


def test_a_change_both_walks_saw_stands_when_another_folder_is_a_gap(tmp_path, monkeypatch):
    exports = tmp_path / "studio/exports"
    (exports / "locked").mkdir(parents=True)
    (exports / "mix.wav").write_bytes(b"before")
    original = effects.os.scandir

    def scan(path):
        if str(path) == str(exports / "locked"):
            raise PermissionError("unavailable")
        return original(path)
    monkeypatch.setattr(effects.os, "scandir", scan)
    r = _export_receipt(tmp_path)
    (exports / "mix.wav").write_bytes(b"after")
    evidence = r.evidence()
    assert evidence.uncertain == ("export",)
    assert [(e.name, e.change) for e in evidence.effects] == [("studio/exports/mix.wav", "updated")]
