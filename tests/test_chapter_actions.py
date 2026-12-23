"""Actionable chapter review over real disposable chapter stores with local worker stand-ins."""

import json
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo import books
from kakapo.studio import books_api, listening
from tests.chapter_fixture import make_studio, rows


@pytest.fixture
def api(tmp_path, monkeypatch):
    studio = make_studio(tmp_path)
    workflow = studio.workflow
    workflow.engine.plugin = lambda: SimpleNamespace(remote=False, variant=SimpleNamespace(network="never"))
    workflow.engine.speech.facts = lambda: dict(takes=True, speed=True)
    workflow.plans.refresh = lambda: None
    workflow.plans.ready = set
    workflow.checks = None
    workflow.takes = SimpleNamespace(on=False)
    state = SimpleNamespace(studio=studio, checked=[], generated=[], fail=set(), problems={})
    originals = rows(studio)

    def make(source, revision, original, **kwargs):
        i = next(i for i, line in enumerate(originals) if line["text"] == source["text"])
        state.generated.append(i)
        name = f"studio/cache/sp_changed_{i}_{len(state.generated)}.wav"
        signal = .15 * np.sin((440 + 75 * i) * 2 * np.pi * np.arange(48000) / 24000)
        sf.write(workflow.engine.root / name, signal, 24000, subtype="PCM_24")
        return dict(original, path=name)

    def inspect(executor, engine, line, project, **kwargs):
        i = next(i for i, row in enumerate(originals) if row["text"] == line["text"])
        candidate = "sp_changed" in line["res"]["path"] or "sp_pace" in line["res"]["path"]
        state.checked.append((i, candidate))
        problem = None if candidate and i not in state.fail else state.problems.get(i, "words")
        return dict(status="check" if problem else "pass", issues=[dict(code=problem, at_s=.13)] if problem else [],
                    missing={}, checked=["signal", "transcript", "speaker"], models={"transcribe/1": "local"}, closer_voice=None,
                    differences=[dict(kind="delete", expected=["word"], heard=[])], heard="Synthetic",
                    signal=dict(seconds=2), cast_evidence=dict(state="rival"),
                    review=dict(evidence=dict(pace=dict(unit="words", rate=115 if candidate else 100, seconds=1.8, at_s=.13))))

    workflow.narration = SimpleNamespace(preview=make)
    monkeypatch.setattr(listening, "inspect_line", inspect)
    app = FastAPI()
    books_api.mount(app, workflow, SimpleNamespace(), studio.url_of)
    state.base = f"/api/books/{studio.context['book']}/chapters/1"
    with TestClient(app) as client:
        state.client = client
        yield state


def _scan(api, changed=False):
    response = api.client.post(api.base + "/review", json={"changed_only": changed})
    assert response.is_success, response.text
    stream = [json.loads(item) for item in response.iter_lines()]
    assert stream[0]["state"] == "start" and stream[-1]["state"] == "complete"
    return stream[1:-1]


def _item(row):
    return {k: row[k] for k in ("index", "key", "path", "revision")}


def _decide(api, row, choice, status=200):
    response = api.client.post(api.base + "/listen", json=dict(_item(row), choice=choice))
    assert response.status_code == status, response.text
    return response.json()


def _repair(api, action, status=200, **options):
    response = api.client.post(api.base + "/review/repairs", json=dict(action=action, **options))
    assert response.status_code == status, response.text
    return response.json()


def test_scan_once_then_recheck_only_changed_audio_and_dependencies(api):
    before = _scan(api)
    assert len(api.checked) == 4
    assert all(x["issues"][0]["at_s"] == .13 for x in before)
    api.checked.clear()
    assert all(row["reused"] for row in _scan(api, True))
    assert not api.checked
    lines = rows(api.studio)
    lines[2]["res"]["path"] = rows(api.studio, 2)[2]["res"]["path"]
    api.studio.workflow.shelf.save_lines(api.studio.context["book"], 1, lines)
    current = _scan(api, True)
    assert [r["reused"] for r in current] == [True, True, False, True]
    assert api.checked == [(2, False)]
    assert before[2]["revision"] != current[2]["revision"]
    assert _decide(api, before[2], "ignore", 409)
    api.checked.clear()
    _scan(api, False)
    assert len(api.checked) == 4


@pytest.mark.parametrize("standalone", [False, True])
def test_ignore_reopen_and_approval_are_saved_without_a_preference_vote(api, standalone):
    if standalone:
        shelf = api.studio.workflow.shelf
        shelf.own()
        shelf.own_text(1, "A studio chapter.")
        shelf.save_lines(books.OWN, 1, rows(api.studio))
        api.base = f"/api/books/{books.OWN}/chapters/1"
    original = _scan(api)
    assert _decide(api, original[0], "ignore")["ignored"]
    assert _decide(api, original[2], "approve")["locked"]
    current = _scan(api, True)
    assert current[0]["ignored"] and current[2]["locked"]
    result = _repair(api, "preview", items=[_item(current[j]) for j in (0, 2)])
    assert [r["reason"] for r in result["items"]] == ["ignored", "approved"]
    assert not api.generated
    assert not _decide(api, original[0], "reopen")["ignored"]
    assert not _decide(api, original[2], "reopen")["locked"]
    assert all(not r["ignored"] and not r["locked"] for r in _scan(api))
    assert _decide(api, original[0], "reopen", 409)


def test_preview_selects_only_explicitly_approved_candidates_then_undo(api):
    original = rows(api.studio)
    current = _scan(api)
    api.checked.clear()
    preview = _repair(api, "preview", items=[_item(current[i]) for i in (0, 1, 3)])["items"]
    assert [r["state"] for r in preview] == ["ready"] * 3, preview
    assert api.checked == [(0, True), (1, True), (3, True)]
    assert rows(api.studio) == original
    tickets = [preview[0]["ticket"], preview[2]["ticket"]]
    approved = _repair(api, "apply", tickets=tickets)
    assert approved["indices"] == [0, 3]
    after = rows(api.studio)
    assert [i for i in range(4) if after[i] != original[i]] == [0, 3]
    _repair(api, "apply", 409, tickets=tickets)
    api.checked.clear()
    checked = _scan(api, True)
    assert [row["reused"] for row in checked] == [False, True, True, False]
    assert all(not checked[i]["issues"] for i in (0, 3))
    _repair(api, "undo", undo=approved["undo"])
    assert rows(api.studio) == original
    _repair(api, "undo", 409, undo=approved["undo"])


def test_failed_manual_ignored_or_locked_rows_cannot_be_selected(api):
    api.fail.add(0)
    api.problems[1] = "delivery"
    lines = rows(api.studio)
    lines[3]["locked"] = True
    api.studio.workflow.shelf.save_lines(api.studio.context["book"], 1, lines)
    current = _scan(api)
    _decide(api, current[2], "ignore")
    result = _repair(api, "preview", items=list(map(_item, current)))["items"]
    assert [r["reason"] for r in result] == ["failed_checks", "manual_delivery", "ignored", "locked"]
    assert not any(r.get("ticket") for r in result)
    assert api.generated == [0]
    assert result[0]["url"] and result[0]["review"]["issues"]
    assert rows(api.studio) == lines


def test_stale_row_is_rejected_before_generation_and_ignore_blocks_a_pending_batch(api):
    current = _scan(api)
    _repair(api, "preview", 409, items=[_item(current[1]), dict(_item(current[2]), revision="a"*64)])
    assert not api.generated
    preview = _repair(api, "preview", items=[_item(current[1])])["items"][0]
    _decide(api, current[1], "ignore")
    _repair(api, "apply", 409, tickets=[preview["ticket"]])
    assert not rows(api.studio)[1].get("take")
    _repair(api, "apply", 400, tickets=[])
    _repair(api, "preview", 422, items=[_item(current[2])] * 13)


def test_manual_cast_change_blocks_batch_undo(api):
    current = _scan(api)
    candidate = _repair(api, "preview", items=[_item(current[1])])["items"][0]
    change = _repair(api, "apply", tickets=[candidate["ticket"]])
    edited = rows(api.studio)
    edited[3]["label"] = "Kai"
    api.studio.workflow.shelf.save_lines(api.studio.context["book"], 1, edited)
    _repair(api, "undo", 409, undo=change["undo"])
    assert rows(api.studio) == edited


def test_batch_pace_uses_existing_tempo_filter_and_remeasures(api):
    api.problems.update({0: None, 1: None})
    current = _scan(api)
    result = _repair(api, "preview", items=list(map(_item, current[:2])), narration_targets={"words": 110})["items"]
    assert result[0]["action"] == "pace" and result[0]["ticket"]
    assert result[1]["state"] == "manual"
    assert sf.info(api.studio.workflow.engine.root / result[0]["url"].split("path=")[1]).duration < 2
    assert not api.generated


@pytest.mark.parametrize("problem", ["repeated_line", "cast"])
def test_a_verified_divergence_can_audition_the_same_voice_with_a_new_seed(api, problem):
    api.problems[2] = problem
    current = _scan(api)
    result = _repair(api, "preview", items=[_item(current[2])])["items"][0]
    assert result["state"] == "ready" and result["action"] == "new_take"
    assert api.generated == [2]


def test_approval_after_a_one_line_preview_blocks_replacement_and_pace(api):
    from kakapo.studio.assistant_book_edit import Bound, pace
    from kakapo.studio.book_scope import Scope

    api.problems[0] = None
    first = _scan(api)[0]
    response = api.client.post(api.base + "/listen", json=dict(_item(first), choice="review", narration_targets={"words": 110}))
    assert response.status_code == 200
    assert first["revision"] == response.json()["revision"]
    offer = response.json()["repair"]["ticket"]
    response = api.client.post(api.base + "/listen", json=dict(_item(first), choice="preview_repair", ticket=offer))
    assert response.status_code == 200
    ticket = response.json()["ticket"]
    assert ticket
    _decide(api, first, "approve")
    result = api.client.post(api.base + "/listen", json=dict(_item(first), choice="select_repair", ticket=ticket))
    assert result.status_code == 409
    request = Scope.of(api.studio.context, "pace", args=dict(first_line=1), pace_direction="faster", pace_percent=10)
    proposal = pace(Bound(api.studio, request))
    assert "execute" not in proposal and "locked" in proposal["detail"]


def test_candidate_bytes_changed_after_preview_cannot_be_selected(api):
    current = _scan(api)
    candidate = _repair(api, "preview", items=[_item(current[0])])["items"][0]
    path = api.studio.workflow.engine.root / candidate["url"].split("path=")[1]
    path.write_bytes(b"changed after review")
    before = rows(api.studio)
    _repair(api, "apply", 409, tickets=[candidate["ticket"]])
    assert rows(api.studio) == before


def test_changed_only_rechecks_a_continuity_dependency_and_model_change(api):
    chapter = rows(api.studio)
    chapter[1]["label"] = "NARRATOR"
    shelf = api.studio.workflow.shelf
    shelf.save_lines(api.studio.context["book"], 1, chapter)
    _scan(api)
    chapter[0]["res"]["path"] = rows(api.studio, 2)[0]["res"]["path"]
    shelf.save_lines(api.studio.context["book"], 1, chapter)
    changed = _scan(api, True)
    assert [r["reused"] for r in changed] == [False, False, True, True]
    api.studio.workflow.plans.ready = lambda: {"new-local-reader"}
    assert not any(row["reused"] for row in _scan(api, True))


def test_current_ignore_never_carries_over_to_a_different_take(api):
    row = _scan(api)[0]
    _decide(api, row, "ignore")
    lines = rows(api.studio)
    lines[0]["res"]["path"] = rows(api.studio, 2)[0]["res"]["path"]
    api.studio.workflow.shelf.save_lines(api.studio.context["book"], 1, lines)
    new = _scan(api, True)[0]
    assert not new["ignored"] and new["revision"] != row["revision"]
    _decide(api, row, "reopen", 409)
