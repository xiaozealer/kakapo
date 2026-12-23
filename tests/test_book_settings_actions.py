"""Shelf transactions exercised through Studio's typed actions and single-use approvals."""

from kakapo import books
from kakapo.project.store import LOCKED
from kakapo.studio import book_workflow
from tests.test_assistant_books import studio as studio
from tests.test_conversation import act
from tests.test_conversation import desk as desk


def context(studio, **values):
    return dict(dict(workspace="script", book=studio.context["book"], chapter=1), **values)


def preview(desk, ctx, op, *, message="", status=200, **values):
    response = desk.client.post("/api/actions/preview", json=dict(context=ctx, steps=[dict(op=op, **values)], message=message))
    assert response.status_code == status, response.text
    return response.json()


def menu(desk, ctx, external=False):
    result = desk.client.post("/api/actions/list", json=dict(context=ctx, external=external))
    assert result.is_success, result.text
    return {item["id"]: item for item in result.json()["actions"]}


def test_book_rename_and_casting_transaction_preserves_scripts(desk, studio):
    ctx = context(studio)
    shelf = studio.workflow.shelf
    before = shelf.get(ctx["book"])
    state = [p.to_dict() for p in desk.store.list()]
    proposal = preview(desk, ctx, "book_settings", title="The Tide", author="Li", casting="recorded")
    assert shelf.get(ctx["book"]) == before and len(proposal["details"]) == 3
    assert [(s["kind"], s["id"]) for s in proposal["subjects"]] == [("book", ctx["book"])]
    applied = act(desk, proposal)
    assert shelf.get(ctx["book"]) == {**before, "title": "The Tide", "author": "Li", "casting": "recorded"}
    assert applied["refresh"] == "book" and "openChapter" not in applied
    act(desk, applied, undo=True)
    assert shelf.get(ctx["book"]) == before
    assert [p.to_dict() for p in desk.store.list()] == state


def test_mandarin_chapter_rename_and_exclude(desk, studio):
    ctx = context(studio, chapter=2, lang="zh")
    shelf = studio.workflow.shelf
    before = shelf.get(ctx["book"])
    card = preview(desk, ctx, "chapter_settings", title="远方的来信", include=False, message="改名为远方的来信并排除本章")
    assert "第 2 章" in card["detail"]
    assert [(s["kind"], s["id"], s["chapter"]) for s in card["subjects"]] == [("chapter", "2", 2)]
    applied = act(desk, card)
    saved = shelf.get(ctx["book"])
    assert saved["chapters"][0] == before["chapters"][0]
    assert saved["chapters"][1] == {**before["chapters"][1], "title": "远方的来信", "include": False}
    act(desk, applied, undo=True)
    assert shelf.get(ctx["book"]) == before


def test_personal_chapter_restores_automatic_name(desk, studio):
    shelf = studio.workflow.shelf
    n = shelf.own()["chapters"][0]["n"]
    shelf.own_text(n, "An untitled first line.")
    ctx = context(studio, book=books.OWN, chapter=n)
    before = shelf.get(books.OWN)
    assert "book_settings" not in menu(desk, ctx)
    preview(desk, ctx, "chapter_settings", include=False, status=422)
    card = preview(desk, ctx, "chapter_settings", title="First   Light")
    applied = act(desk, card)
    chapter = shelf.chapter(shelf.get(books.OWN), n)
    assert chapter["named"] and chapter["title"] == "First Light"
    act(desk, applied, undo=True)
    assert shelf.get(books.OWN) == before


def test_book_navigation_requires_approval_and_does_not_write(desk, studio):
    ctx = context(studio)
    before = studio.workflow.shelf.get(ctx["book"])
    assert "list_chapters" not in menu(desk, ctx, external=True)
    listing = preview(desk, ctx, "list_chapters")
    assert len(listing["details"]) == 2 and "token" not in listing
    proposal = preview(desk, ctx, "open_chapter", number=2)
    assert "openChapter" not in proposal
    result = act(desk, proposal)
    assert result["openChapter"] == 2 and result["refresh"] == "book"
    assert studio.workflow.shelf.get(ctx["book"]) == before
    preview(desk, ctx, "open_chapter", number=20, status=409)


def test_selected_scope_and_wrong_targets(desk, studio):
    for changes in (dict(line=1), dict(enhance="scene"), dict(line=1, direct=True), dict(dirty=True)):
        assert not {"chapter_settings", "book_settings"}.intersection(menu(desk, context(studio, **changes)))
    assert "chapter_settings" not in menu(desk, context(studio, enhance="book"))
    preview(desk, context(studio), "chapter_settings", title="Wrong target", number=2, status=422)


def test_locked_and_queued_chapters_cannot_change(desk, studio):
    ctx = context(studio)
    shelf = studio.workflow.shelf
    pending = preview(desk, ctx, "book_settings", title="New title")
    studio.workflow.runner.uses = lambda bid, *, include_queue: include_queue and bid == ctx["book"]
    act(desk, pending, status=409)
    studio.workflow.runner.uses = lambda *a, **kw: False
    project = shelf.chapters.find(ctx["book"], 1)
    project.extra[LOCKED] = "Protected"
    desk.store.save(project)
    preview(desk, ctx, "chapter_settings", title="Blocked", status=409)
    current = shelf.get(ctx["book"])
    current["chapters"][0]["locked"] = True
    shelf.save(current)
    assert "chapter_settings" not in menu(desk, ctx)


def test_manual_metadata_edits_survive_stale_apply_and_undo(desk, studio):
    ctx = context(studio)
    shelf = studio.workflow.shelf
    old = preview(desk, ctx, "chapter_settings", title="Version 1")
    shelf.update(ctx["book"], author="Local")
    act(desk, old, status=409)
    result = act(desk, preview(desk, ctx, "chapter_settings", title="Version 2"))
    manual = shelf.update(ctx["book"], title="My edit")
    act(desk, result, undo=True, status=409)
    assert shelf.get(ctx["book"]) == manual


def test_designer_readiness_rechecked_at_apply(desk, studio, monkeypatch):
    ctx = context(studio)
    monkeypatch.setattr(book_workflow, "breeze_ready", lambda: True)
    card = preview(desk, ctx, "book_settings", casting="design")
    assert "warning" in card
    monkeypatch.setattr(book_workflow, "breeze_ready", lambda: False)
    act(desk, card, status=409)
    preview(desk, ctx, "book_settings", casting="fit", status=409)
    assert "casting" not in studio.workflow.shelf.get(ctx["book"])


def test_simplification_only_before_saved_work_and_never_resets_it(desk, studio, tmp_path):
    shelf = studio.workflow.shelf
    path = tmp_path / "unread.md"
    path.write_text("# 新年\n\n繁體中文測試。\n", encoding="utf-8")
    book = shelf.add(path, path.name)
    book.update(traditional=True, simplify=True)
    shelf.save(book)
    ctx = context(studio, book=book["id"])
    assert "simplify" in menu(desk, ctx)["book_settings"]["parameters"]["properties"]
    result = act(desk, preview(desk, ctx, "book_settings", simplify=False))
    assert shelf.get(book["id"])["simplify"] is False
    act(desk, result, undo=True)
    assert shelf.get(book["id"]) == book
    approved = preview(desk, ctx, "book_settings", simplify=False)
    shelf.save_lines(book["id"], 1, [dict(text="保留台词", voice="Sam")])
    act(desk, approved, status=409)
    assert shelf.state(book["id"], 1)["lines"][0]["text"] == "保留台词"
    assert "simplify" not in menu(desk, ctx)["book_settings"]["parameters"]["properties"]


def test_stale_chapter_navigation_does_not_switch(desk, studio):
    ctx = context(studio)
    pending = preview(desk, ctx, "open_chapter", number=2)
    studio.workflow.shelf.update(ctx["book"], chapters=[dict(n=2, title="Another edit")])
    act(desk, pending, status=409)


def test_cannot_undo_script_choice_after_a_split(desk, studio, tmp_path):
    shelf = studio.workflow.shelf
    source = tmp_path / "before.md"
    source.write_text("# 立春\n\n新的篇章。\n", encoding="utf-8")
    book = shelf.add(source, source.name)
    book.update(traditional=True, simplify=True)
    shelf.save(book)
    ctx = context(studio, book=book["id"])
    applied = act(desk, preview(desk, ctx, "book_settings", simplify=False))
    shelf.save_lines(book["id"], 1, [dict(text="保留本段", voice="Sam")])
    act(desk, applied, undo=True, status=409)
    assert shelf.get(book["id"])["simplify"] is False
    assert shelf.state(book["id"], 1)["lines"][0]["text"] == "保留本段"
