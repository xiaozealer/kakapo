"""Chapter queue previews must not run, recast, migrate or export anything."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from kakapo import books
from tests.test_action_registry import actions, post
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import rows
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import model as model
from tests.test_assistant_plans import plan
from tests.test_book_settings_actions import context
from tests.test_conversation import desk as desk

QUEUE = "plan_chapter_queue"
STATUS = "chapter_queue_status"


@pytest.fixture
def fresh(studio, tmp_path):
    src = tmp_path / "trip.md"
    src.write_text("\n".join(f"# Room {n}\n\nA private passage {n}.\n" for n in range(1, 5)), encoding="utf-8")
    shelf = studio.workflow.shelf
    book = shelf.add(src, src.name)
    shelf.update(book["id"], chapters=[dict(n=3, include=False)])
    studio.workflow.runner = books.Runner(shelf, None, None, None, None, None)
    return context(studio, book=book["id"])


def preview(desk, ctx, op=QUEUE, status=200, **opts):
    return post(desk, "preview", ctx, status, steps=[dict(op=op, **opts)])


def test_exact_remaining_and_explicit_subset_do_not_start_or_change_work(desk, studio, fresh):
    shelf, runner = studio.workflow.shelf, studio.workflow.runner
    before = [p.to_dict() for p in desk.store.list()]
    status = preview(desk, fresh, STATUS)
    assert "3 unfinished" in status["detail"] and "1 excluded" in status["detail"]
    assert len(status["details"]) == 3 and "command" not in status
    all_rows = preview(desk, fresh, remaining=True)
    assert all_rows["action"] == "chapter_queue_plan" and all_rows["command"] == "queue_book_chapters"
    assert all_rows["chapters"] == [1, 2, 4]
    assert "token" not in all_rows and "private passage" not in str(all_rows)
    explicit = preview(desk, fresh, chapters=[1, 2, 4])
    assert all_rows["queueRevision"] == explicit["queueRevision"]
    subset = preview(desk, fresh, chapters=[2, 4])
    assert subset["chapters"] == [2, 4] and subset["queueRevision"] != explicit["queueRevision"]
    assert not runner.view()["queue"] and not runner.thread
    assert not list(Path(shelf.path(fresh["book"], "state")).iterdir())
    assert before == [p.to_dict() for p in desk.store.list()]


def test_scope_and_external_clients(desk, studio, fresh):
    names = {STATUS, QUEUE}
    assert names <= actions(desk, fresh).keys()
    assert names <= actions(desk, dict(fresh, enhance="book")).keys()
    assert not names.intersection(actions(desk, fresh, external=True))
    post(desk, "preview", fresh, 403, steps=[dict(op=QUEUE, remaining=True)], external=True, message="Queue")
    for changes in (dict(line=1), dict(line=1, direct=True), dict(dirty=True), dict(enhance="scene"),
                    dict(enhance="chapter"), dict(workspace="review"), dict(chapter=None),
                    dict(book=books.OWN, chapter=studio.workflow.shelf.own()["chapters"][0]["n"])):
        assert not names.intersection(actions(desk, {**fresh, **changes}))
    preview(desk, dict(fresh, enhance="book", chapter=8000), remaining=True, status=409)


def test_reject_ambiguous_or_invalid_sets(desk, fresh):
    for values in ({}, dict(chapters=[]), dict(chapters=[1], remaining=True), dict(remaining=False),
                   dict(chapters=[1, 1]), dict(chapters=[True]), dict(chapters=["2"]), dict(chapters=[0]),
                   dict(chapters=list(range(1, 102))), dict(remaining=True, steps=["export"])):
        preview(desk, fresh, status=422, **values)
    for selection in ([2, 1], [2, 3], [4, 800]):
        preview(desk, fresh, chapters=selection, status=409)


def test_progress_and_preservation_of_existing_takes(desk, studio):
    ctx = context(studio)
    shelf, bid = studio.workflow.shelf, ctx["book"]
    assert "2 recorded" in preview(desk, ctx, STATUS)["detail"]
    assert "command" not in preview(desk, ctx, remaining=True)
    assert "command" not in preview(desk, ctx, chapters=[2])
    lines = rows(studio, 2)
    lines[1]["approved"] = True
    lines[2].update(key="new", res=None)
    shelf.save_lines(bid, 2, lines)
    state = shelf.state(bid, 2)
    state["failures"]["new"] = "a worker error and private path"
    shelf.put_state(bid, 2, state)
    before = shelf.chapters.find(bid, 2).to_dict()
    status = preview(desk, ctx, STATUS, first=2)
    assert "1 unfinished" in status["detail"]
    assert all(text in status["details"][0] for text in ("3/4 lines recorded", "Protected", "1 failed"))
    assert "private path" not in str(status)
    blocked = preview(desk, ctx, remaining=True)
    assert "command" not in blocked and len(blocked["details"]) == 1
    assert before == shelf.chapters.find(bid, 2).to_dict()


def test_status_avoids_legacy_migration(desk, studio, fresh):
    path = Path(studio.workflow.shelf.path(fresh["book"], "state", "2.json"))
    path.write_text('{"lines":[{"text":"do not migrate"}]}')
    before = path.stat()
    assert "1 unverified" in preview(desk, fresh, STATUS)["detail"]
    assert "command" not in preview(desk, fresh, remaining=True)
    assert not studio.workflow.shelf.chapters.find(fresh["book"], 2)
    assert path.stat().st_mtime_ns == before.st_mtime_ns


@pytest.mark.parametrize("folder", ["text", "state"])
def test_queue_rejects_redirected_chapter_files(desk, studio, fresh, folder):
    path = Path(studio.workflow.shelf.path(fresh["book"], folder))
    saved = path.rename(path.with_name("other"))
    path.symlink_to(saved, target_is_directory=True)
    assert "command" not in preview(desk, fresh, chapters=[2])
    assert "3 unverified" in preview(desk, fresh, STATUS)["detail"]


def test_changed_text_locks_and_old_export_reject_reuse(desk, studio, fresh):
    shelf, bid = studio.workflow.shelf, fresh["book"]
    initial = preview(desk, fresh, chapters=[2])
    Path(shelf.path(bid, "text", "2.txt")).write_text("Other words.")
    assert preview(desk, fresh, chapters=[2])["queueRevision"] != initial["queueRevision"]
    old = Path(shelf.path(bid, "export", "002 Recording.mp3"))
    old.parent.mkdir(exist_ok=True)
    old.write_bytes(b"preserve")
    preview(desk, fresh, chapters=[2], status=409)
    assert old.read_bytes() == b"preserve"
    book = shelf.get(bid)
    book["chapters"][3]["locked"] = True
    shelf.save(book)
    assert "command" not in preview(desk, fresh, chapters=[4])
    assert preview(desk, fresh, chapters=[1])["chapters"] == [1]
    shelf.save(dict(book, approved=True))
    assert "command" not in preview(desk, fresh, chapters=[1])


def test_bank_and_queue_state(desk, fresh, studio):
    wf = studio.workflow
    with wf.runner.lock:
        wf.runner.status = dict(book=fresh["book"], chapter=2, state="running")
        wf.runner.queue.append(dict(book=fresh["book"], chapters=[4], steps=["generate"]))
    progress = preview(desk, fresh, STATUS)
    assert progress["details"][:2] == ["Running · chapter 2", "Waiting · 4"]
    assert "command" not in preview(desk, fresh, chapters=[1])
    wf.runner.status["state"] = "idle"
    assert "command" not in preview(desk, fresh, chapters=[1])
    wf.runner.queue.clear()
    wf.voice_jobs = SimpleNamespace(bank_busy=lambda: "busy")
    assert "command" not in preview(desk, fresh, chapters=[1])
    wf.voice_jobs = None
    wf.engine.bank = {}
    assert preview(desk, fresh, chapters=[1])["links"][0]["target"] == "voices"


def test_model_plans_fresh_mandarin_chapters_without_approval_rights(desk, model, fresh):
    queue, calls = model
    queue.append(plan(dict(op=QUEUE, chapters=[2, 4])))
    body = dict(context=dict(fresh, lang="zh"), message="请准备录制第2和第4章。")
    reply = desk.client.post("/api/assistant", json=body).json()
    assert reply["action"] == "chapter_queue_plan" and reply["chapters"] == [2, 4]
    assert "尚未加入队列" in reply["detail"] and "token" not in reply
    assert QUEUE in str(calls[0])
