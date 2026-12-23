"""Read-only chapter reviews expose every flagged recording in script order."""

import os

import pytest
import soundfile as sf

from kakapo import books
from kakapo.studio import listening
from kakapo.studio.narration import line_request
from tests.chapter_fixture import rows
from tests.test_assistant_book_crowd import sfx as sfx  # noqa: F401
from tests.test_assistant_books import audio, run
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model  # noqa: F401
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_projects_api import wav_bytes


def saved(studio):
    shelf, bid = studio.workflow.shelf, studio.context["book"]
    return [shelf.chapters.find(bid, n).to_dict() for n in (1, 2)]


def test_chat_review_exposes_every_flag_and_detail_after_line_32(studio, desk, model):
    queue, _ = model
    queue.extend([plan("review"), KEEP, KEEP])
    # Distinct silent WAVs exercise the actual signal reviewer without a speech worker.
    chapter = []
    for n in range(1, 36):
        path = f"studio/cache/sp_quiet_{n}.wav"
        (studio.workflow.engine.root / path).write_bytes(wav_bytes(.5 + n / 100, sr=24000, amp=0))
        line = dict(label="NARRATOR", voice="Host", text=f"Page {n}.")
        req = line_request(line)
        chapter.append(dict(line, req=req, key=books.line_key(req), res=dict(path=path)))
    studio.workflow.shelf.save_lines(studio.context["book"], 1, chapter)
    before = saved(studio)
    context = dict(studio.context, enhance="chapter", line=None)
    response = desk.client.post("/api/assistant", json=dict(message="Review this chapter.", context=context))
    assert response.is_success, response.text
    report = act(desk, response.json())
    assert report["title"] == "35 lines flagged" and "35/35" in report["detail"]
    assert "token" not in report and "undo" not in report
    assert report["details"][0].startswith("Unavailable checks")
    assert report["details"][1:] == [f"Chapter 1, line {n} · Silence" for n in range(1, 36)]
    assert report["audio"] == [dict(label=f"Chapter 1, line {n}", url=studio.url_of(line["res"]["path"]))
                               for n, line in enumerate(chapter, 1)]
    assert sf.info(audio(studio, report["audio"][-1]["url"])).duration == pytest.approx(.85)
    assert saved(studio) == before


def test_mixed_book_review_keeps_failed_checks_out_of_flagged_audio_and_repairs(studio, monkeypatch):
    chapter = rows(studio)
    chapter[0].update(text="天黑了。", req=None, res=None)
    chapter[0]["req"] = line_request(chapter[0])
    chapter[0]["key"] = books.line_key(chapter[0]["req"])
    studio.workflow.shelf.save_lines(studio.context["book"], 1, chapter)
    before = saved(studio)

    def inspect(executor, engine, line, project, **kwargs):
        if line["id"] == chapter[1]["id"]:
            raise RuntimeError("listener unavailable")
        if line["id"] == chapter[2]["id"]:
            return dict(checked=["transcript"], missing={"speaker": "unavailable"}, issues=[])
        return dict(checked=["transcript", "speaker"], issues=[dict(code="click", at_s=.25)])

    monkeypatch.setattr(listening, "inspect_line", inspect)
    report = run(studio, "review", args=dict(whole_book=True), lang="zh")["execute"]()
    assert report["evidence"] == [dict(workflow="audiobook", checked_lines=6, selected=8, flagged=5, partial=1, missing=["speaker"])]
    assert report["details"][:3] == ["未完成检查 · speaker", "第 1 章第 1 行 · 缺少录音", "第 1 章第 2 行 · 无法检查"]
    flags = [(1, 3), (2, 0), (2, 1), (2, 2), (2, 3)]
    assert report["state"]["flags"] == flags
    assert report["audio"] == [dict(label=f"第 {n} 章第 {i+1} 行", url=studio.url_of(rows(studio, n)[i]["res"]["path"])) for n, i in flags]
    assert report["details"][-1] == "第 2 章第 4 行 · 0.25 s · 疑似爆音"
    assert run(studio, "repair", report["state"], typed=dict(flagged=True))["action"] == "refused"
    # A fourth flagged line in one chapter remains available for a targeted repair.
    current = run(studio, "review", chapter=2)["execute"]()
    repair = run(studio, "repair", current["state"], dict(speakers=["Teo"]), dict(flagged=True), chapter=2)
    assert repair["title"] == "Chapter 2, line 4"
    assert repair["audio"][0]["url"] == current["audio"][3]["url"]
    assert saved(studio) == before


@pytest.mark.parametrize("changed", ["audio", "provenance"])
def test_review_rejects_an_earlier_take_changed_while_checking_the_last(studio, monkeypatch, changed):
    chapter = rows(studio)
    first = studio.workflow.engine.root / chapter[0]["res"]["path"]
    before = saved(studio)

    def inspect(executor, engine, line, project, **kwargs):
        if line["id"] == chapter[-1]["id"]:
            if changed == "audio":
                stamp = first.stat()
                data = first.read_bytes()
                first.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
                os.utime(first, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            else:
                first.with_suffix(".json").write_text("{}", encoding="utf-8")
        return dict(checked=["transcript", "speaker"], issues=[dict(code="silent")])

    monkeypatch.setattr(listening, "inspect_line", inspect)
    with pytest.raises(ValueError, match="changed"):
        run(studio, "review")["execute"]()
    assert saved(studio) == before
