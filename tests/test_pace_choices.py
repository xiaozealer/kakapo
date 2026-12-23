"""Listen to requested lines from a saved pace proposal without publishing any takes."""

from pathlib import Path
from unittest.mock import patch

import pytest
import soundfile as sf

from kakapo import books
from kakapo.studio import pace_repair
from tests.chapter_fixture import rows
from tests.test_assistant_book_crowd import sfx as sfx  # noqa: F401
from tests.test_assistant_books import pace
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model  # noqa: F401
from tests.test_conversation import act
from tests.test_conversation import desk as desk

WHOLE_BOOK = dict(whole_book=True)  # The typed scope of "Make all voices in this book 10% faster."


def saved(studio):
    shelf, bid = studio.workflow.shelf, studio.context["book"]
    files = [Path(shelf.path(bid, "book.json"))]
    for n in (1, 2):
        project = shelf.chapters.store._file(shelf.chapters.find(bid, n).id)
        files.extend([project, project.with_suffix(".json.bak"), Path(shelf.path(bid, "state", f"{n}.json"))])
    return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in files if p.exists()}


def audio(studio, sample):
    return studio.workflow.engine.root / sample["url"].split("path=")[1]


def test_chat_audition_uses_the_existing_approval_then_expires(studio, desk, model):
    queue, _ = model
    queue.extend([plan(dict(op="pace", direction="faster", percent=10)), KEEP])
    before = [rows(studio, n) for n in (1, 2)]
    context = dict(studio.context, enhance="book")
    response = desk.client.post("/api/assistant", json=dict(context=context, message="Make all voices in this book 10% faster."))
    assert response.is_success, response.text
    draft = response.json()
    assert draft["action"] == "book-pace" and draft["token"]
    menu = draft["auditions"]
    assert menu["kind"] == "line" and menu["selected"] == 0 and len(menu["items"]) == 8
    assert menu["items"][7] == dict(chapter=2, line=4, label="Teo · Please open the gate. 2")
    url = "/api/assistant/audition"
    payload = dict(turn=draft["turn"], context=context, index=7)
    assert desk.client.post(url, json=dict(payload, context=dict(context, chapter=2))).status_code == 409
    reply = desk.client.post(url, json=payload)
    assert reply.is_success and set(reply.json()) == {"audio"}, reply.text
    original, preview = (audio(studio, sample) for sample in reply.json()["audio"])
    root = studio.workflow.engine.root
    assert original == root / before[1][3]["res"]["path"] and sf.info(preview).duration < sf.info(original).duration
    assert [rows(studio, n) for n in (1, 2)] == before
    receipt = act(desk, draft)
    assert root / rows(studio, 2)[3]["res"]["path"] == preview
    assert desk.client.post(url, json=payload).status_code == 409
    act(desk, receipt, undo=True)
    assert [rows(studio, n) for n in (1, 2)] == before


def test_whole_book_pairs_are_lazy_and_apply_uses_every_auditioned_take(studio):
    before = {n: rows(studio, n) for n in (1, 2)}
    snapshot = saved(studio)
    with patch.object(pace_repair, "_faster", wraps=pace_repair._faster) as stretch:
        draft = pace(studio, WHOLE_BOOK)
        choices = draft["auditions"]
        assert choices.kind == "line" and choices.selected == 0
        assert [(item["chapter"], item["line"]) for item in choices.items] == [(n, i) for n in (1, 2) for i in range(1, 5)]
        assert choices.items[0]["label"].startswith("Narrator · At the orchard")
        assert choices.items[-1] == dict(chapter=2, line=4, label="Teo · Please open the gate. 2")
        assert choices.load(0) == draft["audio"] and stretch.call_count == 1
        expected = {(1, 0): audio(studio, draft["audio"][1])}
        for index in (7, 0, 7, 1, 2, 3, 4, 5, 6):
            item = choices.items[index]
            n, i = item["chapter"], item["line"] - 1
            original, preview = (audio(studio, sample) for sample in choices.load(index))
            assert original == studio.workflow.engine.root / before[n][i]["res"]["path"]
            assert sf.info(original).duration / sf.info(preview).duration == pytest.approx(1.1, abs=.015)
            expected[n, i] = preview
            assert stretch.call_count == len(expected)
        assert saved(studio) == snapshot
        result = draft["execute"]()
        assert stretch.call_count == 8
    for n, chapter in before.items():
        for i, line in enumerate(rows(studio, n)):
            assert studio.workflow.engine.root / line["res"]["path"] == expected[n, i]
            assert line["takes"][0]["res"] == chapter[i]["res"]
    with pytest.raises(ValueError):
        choices.load(0)
    result["undo"]()
    assert {n: rows(studio, n) for n in (1, 2)} == before


def test_selecting_a_later_line_does_not_narrow_approval_to_that_line(studio):
    chapter = rows(studio)
    last = chapter[-1]
    last["text"] = "黎明前，\n  山路静悄悄的。" * 8
    last["req"] = dict(last["req"], text=last["text"])
    last["key"] = books.line_key(last["req"])
    root = studio.workflow.engine.root
    samples, rate = sf.read(root / last["res"]["path"])
    last["res"]["path"] = "studio/cache/sp_morning.wav"
    sf.write(root / last["res"]["path"], samples * .7, rate)
    studio.workflow.shelf.save_lines(studio.context["book"], 1, chapter)
    other = rows(studio, 2)
    with patch.object(pace_repair, "_faster", wraps=pace_repair._faster) as stretch:
        draft = pace(studio, direction="slower", lang="zh")
        choices = draft["auditions"]
        label = choices.items[3]["label"]
        assert label.startswith("Teo · 黎明前， 山路") and label.endswith("…") and len(label) < 80
        preview = audio(studio, choices.load(3)[1])
        assert stretch.call_count == 2 and sf.info(preview).duration > 2
        result = draft["execute"]()
        assert stretch.call_count == 4
    after = rows(studio)
    assert all(line["res"]["edit"]["ops"][0]["factor"] == .9 for line in after)
    assert root / after[-1]["res"]["path"] == preview and rows(studio, 2) == other
    result["undo"]()
    assert rows(studio) == chapter


def test_only_targeted_recordings_are_playable_and_pending_settings_remain_explicit(studio):
    shelf, bid = studio.workflow.shelf, studio.context["book"]
    first, second = rows(studio), rows(studio, 2)
    pending = first[0]
    pending.update(text="天快黑了。", res=None)
    pending["req"] = dict(pending["req"], text=pending["text"])
    pending["key"] = books.line_key(pending["req"])
    second[2]["locked"] = True
    shelf.save_lines(bid, 1, first)
    shelf.save_lines(bid, 2, second)
    before = [rows(studio, n) for n in (1, 2)]
    draft = pace(studio, dict(whole_book=True, speakers=["narrator"]), 15, lang="zh")
    choices = draft["auditions"]
    assert "2 条已有录音" in draft["detail"] and "1 行待录制" in draft["detail"]
    assert any("已锁定" in line for line in draft["details"])
    assert [(item["chapter"], item["line"]) for item in choices.items] == [(1, 3), (2, 1)]
    assert all(item["label"].startswith("旁白 · ") for item in choices.items)
    assert [item["label"] for item in choices.load(1)] == ["原录音", "预览 1.15×"]
    for invalid in (-1, 2, False, "0"):
        with pytest.raises(ValueError):
            choices.load(invalid)
    assert [rows(studio, n) for n in (1, 2)] == before
    result = draft["execute"]()
    assert rows(studio)[0]["speed"] == 1.15 and not rows(studio)[0]["res"]
    for n, i in ((1, 1), (1, 3), (2, 1), (2, 2), (2, 3)):
        assert rows(studio, n)[i] == before[n - 1][i]
    result["undo"]()
    assert [rows(studio, n) for n in (1, 2)] == before
    for scope, count in ((dict(first_line=1), 0), (dict(speakers=["narrator"]), 2)):
        proposal = pace(studio, scope)
        assert "auditions" not in proposal and len(proposal["audio"]) == count


@pytest.mark.parametrize("changed", ["original", "preview", "record"])
def test_replay_and_apply_reject_a_changed_lazy_take(studio, changed):
    draft = pace(studio, dict(first_line=2, last_line=3), direction="slower")
    choices = draft["auditions"]
    snapshot = saved(studio)
    original, preview = (audio(studio, sample) for sample in choices.load(1))
    path = dict(original=original, preview=preview, record=preview.with_suffix(".json"))[changed]
    path.write_bytes(b"replaced")
    with pytest.raises(ValueError):
        choices.load(1)
    with pytest.raises(ValueError):
        draft["execute"]()
    assert saved(studio) == snapshot


def test_chapter_change_during_lazy_render_invalidates_all_pairs_and_apply(studio, monkeypatch):
    draft = pace(studio, WHOLE_BOOK)
    stretch = pace_repair._faster
    chapter = rows(studio)
    chapter[1]["locked"] = True

    def change_while_rendering(path, factor):
        studio.workflow.shelf.save_lines(studio.context["book"], 1, chapter)
        return stretch(path, factor)

    monkeypatch.setattr(pace_repair, "_faster", change_while_rendering)
    with pytest.raises(ValueError):
        draft["auditions"].load(7)
    assert rows(studio) == chapter
    snapshot = saved(studio)
    with pytest.raises(ValueError):
        draft["auditions"].load(0)
    with pytest.raises(ValueError):
        draft["execute"]()
    assert saved(studio) == snapshot
