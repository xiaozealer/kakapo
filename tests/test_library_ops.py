"""Typed plans via the local assistant API, with real shelves, projects and reference clips."""
import threading
from types import SimpleNamespace

import pytest

from kakapo import templates
from kakapo.project.store import LOCKED
from kakapo.studio.conversation import library_ops
from kakapo.tts import banks
from kakapo.tts.base import VoiceBank
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import TRIES, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, ask
from tests.test_conversation import desk as desk


def test_project_lifecycle(desk, model):
    queue, _ = model
    queue.append(plan(dict(op="new_project", name="Bilingual", channels=1, sample_rate=48000)))
    proposal = ask(desk, "Create Bilingual as a 48 kHz mono project")
    count = len(desk.store.list())
    created = act(desk, proposal)
    new = desk.store.load(created["project"])
    assert (new.name, new.channels, new.sample_rate) == ("Bilingual", 1, 48000)
    assert len(desk.store.list()) == count + 1
    queue.extend([plan("list_projects"), dict(kind="reply", text="Here are your projects.")])
    listed = ask(desk, "Show my projects")
    assert new.name in listed["details"] and "token" not in listed
    assert listed["intro"] == "Here are your projects."
    queue.append(plan(dict(op="open_project", name="Bilingual")))
    assert act(desk, ask(desk, "Open Bilingual"))["project"] == new.id
    queue.append(plan(dict(op="duplicate_project", name="Alternate")))
    duplicate = act(desk, ask(desk, "Copy this entire project to Alternate"))
    clone = desk.store.load(duplicate["project"])
    assert clone.id != desk.p.id and clone.name == "Alternate"
    assert clone.clips == desk.p.clips
    assert desk.store.load(desk.p.id).name == desk.p.name


def test_duplicate_stale_and_locked(desk, model):
    queue, _ = model
    queue.append(plan("duplicate_project"))
    card = ask(desk, "Duplicate this project")
    before = len(desk.store.list())
    desk.store.rename(desk.p.id, "New edit")
    act(desk, card, status=409)
    assert before == len(desk.store.list())
    chat = SimpleNamespace(ctx={}, project=desk.p)
    chat.project.tracks[0].extra[LOCKED] = "protected"
    assert "duplicate_project" not in library_ops.catalog(chat)
    for ctx in (dict(dirty=True), dict(direct=True), dict(rangeStart=0)):
        chat.ctx = ctx
        assert not library_ops.catalog(chat)


@pytest.mark.parametrize("template", templates.load(), ids=lambda item: item["id"])
@pytest.mark.parametrize("lang", ["en", "zh"])
def test_bilingual_template(desk, model, template, lang):
    queue, _ = model
    queue.append(plan(dict(op="start_template", template=template["id"], language=lang)))
    shelf = desk.service.workflow.shelf
    count = len(shelf.own()["chapters"])
    card = ask(desk, "请用这个模板" if lang == "zh" else "Start from this template", lang=lang)
    assert count == len(shelf.own()["chapters"])
    done = act(desk, card)
    assert done["detail"] == template["next"][lang]
    if template["start"] == "script":
        assert done["refresh"] == "book"
        added = shelf.chapter(shelf.own(), done["createdChapter"])
        assert added["title"] == template["title"][lang]
        assert added["chars"] > 0 and len(shelf.own()["chapters"]) == count + 1
    else:
        assert done["refresh"] == "project"
        new = desk.store.load(done["project"])
        assert new.extra["template"]["id"] == template["id"]
        assert new.name == template["title"][lang]


@pytest.fixture
def bank(desk, tmp_path):
    engine = VoiceBank(tmp_path)
    engine.lock = threading.Lock()
    engine.speech = SimpleNamespace(find=lambda: SimpleNamespace(id="local"), facts=lambda: {"presets": [{"id": "North"}]})
    engine.add_custom_voice("Maya", str(tmp_path / "studio/cache/sp_sample_1_0.wav"), "One")
    engine.add_custom_voice("Sam", str(tmp_path / "studio/cache/sp_sample_1_1.wav"), "Two")
    engine.add_custom_voice("Sam", str(tmp_path / "studio/cache/sp_sample_1_2.wav"), "Three")
    workflow = desk.service.workflow
    workflow.engine = engine
    workflow.voice_jobs = SimpleNamespace(processes={}, bank_busy=lambda: False, design_lock=threading.Lock())
    workflow.runner.busy = lambda: False
    return engine


def voices(desk, model, message, op, **args):
    queue, _ = model
    queue.append(plan(dict(op=op, **args)))
    if op in {"voice_references", "list_banks"}:
        queue.append(dict(kind="reply", text="Here is the current list."))
    r = desk.client.post("/api/assistant", json=dict(context=dict(workspace="voices", voice="Sam"), message=message))
    assert r.is_success, r.text
    return r.json()


def test_narrator_and_reference_undo(desk, model, bank):
    before = bank.meta
    pending = voices(desk, model, "Set this voice as the narrator", "set_narrator")
    assert bank.narrator() == "Maya"
    applied = act(desk, pending)
    assert bank.narrator() == "Sam"
    act(desk, applied, undo=True)
    assert before == bank.meta
    active = voices(desk, model, "List my references", "voice_references")
    assert len(active["details"]) == 2 and "token" not in active
    pending = voices(desk, model, "Set reference 2", "voice_reference", change="default", number=2)
    act(desk, pending)
    assert bank.meta["standing"]["Sam"] == bank.bank["Sam"][1]["id"]
    standing = bank.meta
    applied = act(desk, voices(desk, model, "Hide reference 2", "voice_reference", change="hide", number=2))
    assert len(bank.bank["Sam"]) == 1
    act(desk, applied, undo=True)
    assert bank.meta == standing and len(bank.bank["Sam"]) == 2
    applied = act(desk, voices(desk, model, "Use North", "voice_preset", preset="North"))
    assert bank.meta["presets"]["local"]["Sam"] == "North"
    act(desk, applied, undo=True)
    assert bank.meta == standing


def test_bank_switch_and_undo(desk, model, bank):
    card = voices(desk, model, "Create a bank called Sessions", "new_bank", name="Sessions")
    assert "Sessions" not in banks.names(bank.root)
    applied = act(desk, card)
    assert banks.active(bank.root) == bank.bank_name == "Sessions"
    act(desk, applied, undo=True)
    assert banks.active(bank.root) == bank.bank_name == banks.DEFAULT
    assert "Sessions" in voices(desk, model, "List my voice banks", "list_banks")["details"]
    act(desk, voices(desk, model, "Use Sessions", "switch_bank", name="Sessions"))
    assert bank.bank_name == "Sessions"


def test_newer_preferences_and_generation_block_changes(desk, model, bank):
    pending = voices(desk, model, "Set this voice as the narrator", "set_narrator")
    with bank.lock:
        act(desk, pending, status=409)
    pending = voices(desk, model, "Set this voice as the narrator", "set_narrator")
    bank.set_standing("Maya", bank.bank["Maya"][0]["id"])
    act(desk, pending, status=409)
    assert bank.narrator() == "Maya"
    applied = act(desk, voices(desk, model, "Set this voice as the narrator", "set_narrator"))
    bank.set_standing("Sam", bank.bank["Sam"][0]["id"])
    act(desk, applied, undo=True, status=409)
    assert bank.narrator() == "Sam"


def test_restore_hidden_voices_and_undo_preserve_rights(desk, model, bank):
    from pathlib import Path

    from kakapo.storage import write_json

    path = Path(bank.root) / "clone/bank"
    path.mkdir(parents=True)
    write_json(path / "bank.json", {"Theo": bank.bank["Maya"]})
    bank.load_bank()
    assert bank.remove_voice("Theo") == "hidden"
    banks.set_rights(bank.root, bank.bank_name, ["Sam"], "unknown", "Review required")
    consent = banks.read_meta(bank.root, bank.bank_name)["rights"]
    applied = act(desk, voices(desk, model, "Restore my hidden voices", "restore_voices"))
    assert "Theo" in bank.bank
    act(desk, applied, undo=True)
    assert "Theo" not in bank.bank
    assert banks.read_meta(bank.root, bank.bank_name)["rights"] == consent


def test_reference_restore_reset_and_undo(desk, model, bank):
    ref = bank.bank["Sam"][1]["id"]
    bank.remove_clip("Sam", ref)
    restored = act(desk, voices(desk, model, "Restore 1", "voice_reference", change="restore", number=1))
    assert bank.bank["Sam"][1]["id"] == ref
    act(desk, restored, undo=True)
    assert len(bank.bank["Sam"]) == 1
    bank.set_standing("Sam", bank.bank["Sam"][0]["id"])
    cleared = act(desk, voices(desk, model, "Use the automatic choice", "voice_reference", change="automatic"))
    assert "Sam" not in bank.meta["standing"]
    act(desk, cleared, undo=True)
    assert bank.meta["standing"]["Sam"] == bank.bank["Sam"][0]["id"]


def test_voice_target_mismatch_or_changed_bank(desk, model, bank):
    mismatch = voices(desk, model, "Make this voice the narrator", "set_narrator", voice="Maya")
    assert "token" not in mismatch
    pending = voices(desk, model, "Make this voice the narrator", "set_narrator")
    name = banks.create(bank.root, "Other")
    bank.use_bank(name)
    banks.set_active(bank.root, name)
    act(desk, pending, status=409)
    assert bank.bank_name == name and bank.narrator() is None


def test_no_model_invented_project_identifiers(desk, model):
    queue, _ = model
    # An unknown project identifier is refused whatever the request says; the repeat ends the turn.
    queue.extend([plan(dict(op="duplicate_project", project="p-123456"))] * TRIES)
    assert "token" not in ask(desk, "Duplicate the current project")
