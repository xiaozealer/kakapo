"""Book memory stays local, follows chapter order and never authorizes a ranker."""

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from kakapo import book_memory as memory
from kakapo import books, director, feedback
from kakapo.studio import server
from tests.helpers import WorkspaceCase, clip, speech_engine
from tests.test_projects_api import wav_bytes


def story():
    return {"chapters": [{"n": n} for n in (7, 4, 2, 5)], "characters": {"Jo": "later-voice"}}


def test_use_actual_cast_and_only_relevant_revisions():
    book = story()
    memory.remember(book, 7, "Jo", "pronunciation", "one syllable", subject="Rain")
    memory.remember(book, 7, "Jo", "pronunciation", "like reed", subject="Reid")
    memory.remember(book, 4, "Jo", "relationship", "distrusts", subject="Ruth")
    memory.remember(book, 4, "Jo", "relationship", "old friend", subject="Bo")
    memory.remember(book, 4, "Ruth", "character", "offstage history")
    memory.remember(book, 2, "Jo", "arc", "reveals the letter")
    memory.remember(book, 2, "Jo", "pronunciation", "a local variant", subject="REID")
    original = dict(summary="A train is late.")
    lines = [dict(label="Jo", voice="current", text="Is Reid on the train?")]
    rendered = director.story_text(memory.context(original, book, 4, lines))
    assert original == {"summary": "A train is late."}
    assert "Jo (current)" in rendered and "later-voice" not in rendered
    assert "like reed" in rendered and "Rain" not in rendered
    assert "reveals" not in rendered and "offstage" not in rendered
    assert "Ruth" in rendered and "Bo" in rendered
    rendered = memory.context(original, book, 2, lines)["direction_notes"]
    assert "reveals" in rendered and "a local variant" in rendered and "like reed" not in rendered
    assert memory.context(original, book, 99, lines) is original
    later = memory.context(original, book, 2, lines)
    assert memory.context(later, book, 7, [{"label": "Bo"}]) == original
    assert later["direction_notes"] == rendered


def test_end_inheritance_delete_revision_and_undo_are_distinct():
    book = story()
    lines = [dict(label="林乔", voice="zh-M", text="从重庆来的。")]
    memory.remember(book, 7, "林乔", "pronunciation", "  chóng   qìng  ", subject="重庆")
    entry = memory.context(None, book, 4, lines)
    assert entry == {"summary": "", "direction_notes": "林乔 (zh-M) · pronunciation [重庆] · chóng qìng"}
    memory.remember(book, 4, "林乔", "pronunciation", "", subject="重庆", stop=True)
    assert not memory.recall(book, 2, lines)
    assert memory.recall(book, 7, lines)
    old = json.dumps(book)
    edit = memory.remember(book, 4, "林乔", "pronunciation", "", subject="重庆")
    assert memory.recall(book, 2, lines)
    edit.undo(book)
    assert old == json.dumps(book)
    assert memory.context(None, book, 7, [dict(lines[0], text="现在几点了？")]) is None


def test_budget_preserves_whole_notes_and_shares_room_across_actors():
    book = story()
    for i in range(20):
        memory.remember(book, 7, "Jo", "relationship", str(i) + "x" * 150 + " END", subject=str(i))
    memory.remember(book, 7, "Ed", "performance", "playful END")
    memory.remember(book, 7, "NARRATOR", "transition", "slow END")
    lines = [{"label": role} for role in ("Jo", "Ed", "NARRATOR")]
    value = memory.context(None, book, 7, lines)["direction_notes"]
    assert "playful" in value and "slow" in value
    assert len(value) <= memory.MAX_CHARS and len(value.splitlines()) <= memory.MAX_NOTES
    assert all(text.endswith(" END") for text in value.splitlines())
    for i in range(20):
        memory.remember(book, 4, "Jo", "relationship", "short", subject=str(i))
    assert len(memory.context(None, book, 4, lines)["direction_notes"].splitlines()) == memory.MAX_NOTES


def test_voice_changes_keep_the_current_cast_and_the_original_note():
    lines = [dict(label="Jo", voice=voice) for voice in ("Young", "Young", "Older")]
    lines.extend([dict(label="OTHER", voice="Unknown"), dict(voice="NARRATOR")])
    assert memory.cast(lines) == {"Jo": ["Young", "Older"], "NARRATOR": ["NARRATOR"]}
    book = story()
    memory.remember(book, 7, "Jo", "character", "A careful listener.", voice="Legacy")
    excerpt = memory.context(None, book, 4, lines)["direction_notes"]
    assert "Jo (Young / Older)" in excerpt and "Legacy" not in excerpt
    assert memory.recall(book, 4, lines)[0]["voice"] == "Legacy"


def test_joining_three_chapters_preserves_the_last_note_for_the_following_scene():
    book = story()
    for n, note in ((7, "relaxed"), (4, "worried"), (2, "relieved")):
        memory.remember(book, n, "Jo", "arc", note)
    for first, second in ((4, 2), (7, 4)):
        book["chapters"] = [row for row in book["chapters"] if row["n"] != second]
        memory.joined(book, first, second)
    assert memory.recall(book, 7, [dict(label="Jo")])[0]["note"] == "relaxed"
    assert memory.recall(book, 5, [dict(label="Jo")])[0]["note"] == "relieved"


@pytest.mark.parametrize("changes", [
    dict(kind="private"), dict(note="x" * 161), dict(speaker=""), dict(speaker="OTHER"), dict(chapter=8),
    dict(kind="character", subject="partner"), dict(subject="x" * 65), dict(stop=True),
])
def test_invalid_corrections_do_not_mutate_memory(changes):
    book = story()
    args = dict(chapter=4, speaker="Jo", kind="relationship", note="friend")
    with pytest.raises(ValueError):
        memory.remember(book, **{**args, **changes})
    assert book == story()


class TestMemory(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.write_json("clone/bank/bank.json", {v: [clip(v)] for v in ("NARRATOR", "Mary", "Bob")})
        self.engine = speech_engine(self, start=True)
        self.client = self.enterContext(TestClient(server.create_app(self.engine, line_checker=None)))
        text = "# One\n\nHello.\n\n# Two\n\nIt's you.\n\n# Three\n\nDid you know?\n"
        upload = self.client.post("/api/books", files={"file": ("check.md", text.encode(), "text/markdown")})
        assert upload.is_success, upload.text
        self.bid = upload.json()["id"]
        self.book = "/api/books/" + self.bid
        self.line = dict(label="Jo", voice="Mary", text="Hello.")
        for n in range(1, 4):
            self.set_lines(n, [self.line])

    def set_lines(self, n, lines):
        response = self.client.put(f"{self.book}/chapters/{n}/lines", json=dict(lines=lines))
        assert response.is_success, response.text
        return response.json()

    def get(self, n):
        response = self.client.get(f"{self.book}/chapters/{n}/memory")
        assert response.is_success, response.text
        assert response.headers["cache-control"] == "no-store"
        return response.json()

    def save(self, n, status=200, **fields):
        if "revision" not in fields:
            fields["revision"] = self.get(n)["revision"]
        if "undo" not in fields:
            fields = dict({"speaker": "Jo", "kind": "arc", "note": "surprised"}, **fields)
        response = self.client.put(f"{self.book}/chapters/{n}/memory", json=fields)
        assert response.status_code == status, response.text

    def test_unrendered_chapter_cast_at_edit_time_and_stale_revision(self):
        before = self.get(1)
        assert before["cast"] == {"Jo": ["Mary"]} and not before["training_allowed"]
        self.save(1, kind="character", note="Playful aunt")
        self.save(1, 409, revision=before["revision"])
        self.save(3, note="Future surprise")
        state = self.get(2)
        assert state["notes"] == [dict(chapter=1, speaker="Jo", voice="Mary", kind="character", note="Playful aunt")]
        assert "Future surprise" not in json.dumps(state)
        assert "Playful aunt" not in self.client.get(self.book).text
        assert "Playful aunt" not in self.client.get("/api/books").text
        self.set_lines(2, [dict(self.line, voice="Bob")])
        assert "Jo (Bob)" in self.get(2)["context"]
        assert self.get(2)["notes"][0]["voice"] == "Mary"
        self.save(2, 409, revision=state["revision"])
        self.save(2, 409, speaker="Other")
        self.save(2, 422, training_allowed=True)
        self.save(2, 400, subject="inapplicable")
        self.save(2, 422, note="x" * 161)
        assert self.client.get(f"{self.book}/chapters/99/memory").status_code == 404
        assert self.client.get("/api/books/000000000000/chapters/1/memory").status_code == 400
        assert not Path(feedback.file_of(self.ws)).exists()

    def test_later_casting_cannot_assign_an_actor_to_an_earlier_uncast_role(self):
        self.save(1, note="Patient")
        self.set_lines(2, [dict(self.line, voice="")])
        earlier = self.get(2)
        self.set_lines(3, [dict(self.line, voice="Bob")])
        assert self.get(3)["context"] == "Jo (Bob) · arc · Patient"
        assert self.get(2)["cast"] == {"Jo": []}
        assert self.get(2)["context"] == earlier["context"] == "Jo · arc · Patient"

    def test_preview_recall_matches_interactive_and_background_direction(self):
        from kakapo.studio.book_workflow import BookWorkflow

        self.save(1, kind="pronunciation", subject="Hello", note="slow")
        self.save(2, kind="character", note="gentle")
        self.save(3, note="Future reveal")
        expected = self.get(2)["context"]
        assert "slow" in expected and "gentle" in expected and "Future" not in expected
        cached = dict(summary="a visitor")
        chapter = self.client.get(f"{self.book}/chapters/2").json()["lines"]
        with patch.object(director, "direct", return_value={}) as called, patch.object(director, "summarize", return_value=cached), patch.object(server.llm, "ready", return_value=True):
            mode = "words" if self.engine.speech.facts()["words"] else "clips"
            post = self.client.post("/api/direct", json=dict(book_id=self.bid, chapter=2, nums=[1], lines=chapter, mode=mode))
            assert post.is_success, post.text
            assert called.call_args.kwargs["story"]["direction_notes"] == expected
            from types import SimpleNamespace

            workflow = SimpleNamespace(engine=self.engine, shelf=books.Shelf(self.ws), ensure_llm=lambda: True, story_of=lambda _: cached)
            BookWorkflow.direct(workflow, chapter, [1], lambda: False, self.bid, 2)
            assert called.call_args.kwargs["story"]["direction_notes"] == expected
        assert cached == {"summary": "a visitor"}

    def test_story_cache_follows_the_selected_weights_even_under_the_same_name(self):
        lines = self.client.get(f"{self.book}/chapters/2").json()["lines"]
        mode = "words" if self.engine.speech.facts()["words"] else "clips"

        def request():
            result = self.client.post("/api/direct", json=dict(nums=[1], lines=lines, mode=mode))
            assert result.is_success, result.text
            return result.json()["story"]["summary"]

        with (patch.object(server.llm, "ready", return_value=True),
              patch.object(director, "direct", return_value={}),
              patch.object(server.llm, "selection_identity") as identity,
              patch.object(director, "summarize", side_effect=[dict(summary=s) for s in ("a", "b", "c")]) as summarize):
            identity.return_value = ("folder", ("director", 1))
            assert request() == request() == "a"
            identity.return_value = ("folder", ("director", 2))
            # A model switch while the summary is running must not populate that cache.
            identity.side_effect = [identity.return_value, ("folder", ("director", 3))]
            assert request() == "b"
            identity.side_effect = None
            assert request() == request() == "c"
            assert summarize.call_count == 3

    def test_undo_does_not_touch_chapter_audio_or_log_an_implicit_vote(self):
        original = self.client.get(f"{self.book}/chapters/1").json()
        self.save(1, note="hurt")
        old = self.get(1)
        self.save(1, note="relieved")
        new = self.get(1)
        assert new["notes"][0]["note"] == "relieved"
        self.save(1, 409, undo=old["undo"]["ticket"])
        self.save(1, undo=new["undo"]["ticket"])
        restored = self.get(1)
        assert restored["notes"] == old["notes"] and "undo" not in restored
        self.save(1, 409, undo=new["undo"]["ticket"])
        assert self.client.get(f"{self.book}/chapters/1").json() == original

    def test_dialog_and_action_restore_the_same_single_revision(self):
        from tests.test_conversation import act

        url = "/api/actions/"
        context = dict(workspace="script", book=self.bid, chapter=1)
        payload = dict(context=context, steps=[dict(op="restore_direction_note")])
        assert self.client.post(url + "preview", json=payload).status_code == 422
        self.save(1, note="Distracted")
        self.save(1, note="Counting down silently")
        snapshot = self.get(1)
        assert self.client.post(url + "preview", json=dict(payload, context=dict(context, chapter=2))).status_code == 422
        assert self.client.post(url + "preview", json=dict(payload, context=dict(context, line=1))).status_code == 422
        card = self.client.post(url + "preview", json=payload).json()
        assert "Distracted" in card["details"] and snapshot["undo"]["ticket"] not in str(card)
        assert self.get(1) == snapshot
        receipt = act(self, card)
        restored = self.get(1)
        assert restored["notes"][0]["note"] == "Distracted" and "undo" not in restored
        act(self, receipt, undo=True)
        assert self.get(1)["notes"] == snapshot["notes"]
        self.save(1, 409, undo=snapshot["undo"]["ticket"])
        card = self.client.post(url + "preview", json=payload).json()
        self.save(1, note="Newer choice")
        act(self, card, status=409)
        assert self.get(1)["notes"][0]["note"] == "Newer choice"

    def test_merge_retains_changes_without_spoiling_the_joined_opening(self):
        self.save(1, note="hurt")
        self.save(2, note="relieved")
        result = self.client.post(self.book + "/merge", params={"n": 1})
        assert result.is_success, result.text
        self.set_lines(1, [self.line])
        assert "relieved" not in self.get(1)["context"]
        assert "hurt" in self.get(1)["context"]
        assert "relieved" in self.get(3)["context"]
        assert "hurt" not in self.get(3)["context"]
        assert "undo" not in self.get(3)
        deleted = self.book + "/chapters/2"
        stale = dict(self.line, label="Removed role", voice="Bob")
        assert self.client.put(deleted + "/lines", json={"lines": [stale]}).status_code == 404
        assert self.client.post(deleted + "/reset").status_code == 404
        assert self.client.get(deleted + "/checks").json() == {"checks": {}, "checking": 0}
        assert self.client.get(deleted + "/memory").status_code == 404
        shelf = books.Shelf(self.ws)
        assert not shelf.state(self.bid, 2)["lines"] and "Removed role" not in shelf.get(self.bid)["characters"]
        with patch.object(director, "direct") as direct, patch.object(director, "summarize", return_value=None), patch.object(server.llm, "ready", return_value=True):
            mode = "words" if self.engine.speech.facts()["words"] else "clips"
            request = dict(book_id=self.bid, chapter=2, lines=[stale], nums=[1], mode=mode)
            assert self.client.post("/api/direct", json=request).status_code == 404
            direct.assert_not_called()

    def prepare_pair(self, book=None):
        chapter = (book or self.book) + "/chapters/2"
        for i in (1, 2):
            path = f"pair-{i}.wav"
            if not Path(self.ws, path).exists():
                Path(self.ws, path).write_bytes(wav_bytes(freq=410 + i * 5))
            req = dict(voice="Mary", text="Hello.", take=i)
            line = dict(self.line, id="same", req=req, res=dict(path=path, dur=1))
            state = self.client.put(chapter + "/lines", json={"lines": [line]})
            assert state.is_success, state.text
        return chapter + "/listen", dict(index=0, key=state.json()["keys"][0], path=path), line

    def test_a_delayed_first_save_cannot_recreate_a_withdrawn_comparison(self):
        url, target, _ = self.prepare_pair()
        first = self.client.post(url, json=dict(target, choice="compare")).json()["alternatives"][0]
        vote = dict(target, choice="save_pair", ticket=first["ticket"], rating="tie")
        saved = self.client.post(url, json=vote).json()["history"][0]
        assert self.client.delete(self.book + "/comparisons/" + saved["version"]).is_success
        assert self.client.post(url, json=vote).status_code == 409
        assert self.get(3)["comparisons"]["lines"] == 0
        assert not Path(self.ws, "studio/books", self.bid, "comparisons.json").exists()
        current = self.client.post(url, json=dict(target, choice="compare")).json()["alternatives"][0]
        assert self.client.post(url, json=dict(vote, ticket=current["ticket"])).is_success

    def test_single_take_is_one_use_and_distinguishes_lines_sharing_one_render(self):
        url, target, line = self.prepare_pair()
        saved = self.set_lines(2, [line, dict(line, id="repeated")])
        choices = saved["take_choices"]
        first = choices["same"]
        assert first["take"] == choices["repeated"]["take"]
        assert first["ticket"] != choices["repeated"]["ticket"]
        vote = dict(target, choice="accept", ticket=first["ticket"])
        assert self.client.post(url, json=dict(vote, index=1)).status_code == 409
        assert not Path(feedback.file_of(self.ws)).exists()
        response = self.client.post(url, json=vote).json()
        assert response["logged"] and response["offer"]["ticket"] != vote["ticket"]
        assert self.client.post(url, json=vote).status_code == 409
        assert self.client.post(url, json=dict(vote, choice="reject")).status_code == 409
        current = self.client.get(self.book + "/chapters/2").json()
        assert current["take_choices"]["same"] == response["offer"]
        assert current["take_choices"]["repeated"] == choices["repeated"]
        entry, = feedback.read(feedback.file_of(self.ws))
        assert entry["choice"] == "accept" and entry["line_id"] == "same"
        assert entry["training_allowed"] is False and entry["take"] == first["take"]
        assert first["ticket"] not in json.dumps(entry) and first["ticket"] not in json.dumps(current["lines"])

    def test_single_take_rejects_cache_replacement_even_at_the_same_path_and_request_key(self):
        url, target, line = self.prepare_pair()
        before = self.client.get(self.book + "/chapters/2").json()["take_choices"]["same"]
        vote = dict(target, choice="reject", ticket=before["ticket"])
        path = Path(self.ws, target["path"])
        original = path.stat()
        new = path.with_suffix(".new.wav")
        new.write_bytes(wav_bytes(freq=718))
        new.replace(path)
        os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
        assert path.stat().st_size == original.st_size
        assert self.client.post(url, json=vote).status_code == 409
        # Now save the replacement as the selected take. A stale panel still
        # has a matching path, line ID and request key, but different audio.
        os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns + 1_000_000_000))
        after = self.set_lines(2, [line])
        assert after["keys"][0] == target["key"]
        offered = after["take_choices"]["same"]
        assert offered["take"] != before["take"]
        assert self.client.post(url, json=vote).status_code == 409
        assert not Path(feedback.file_of(self.ws)).exists()
        assert self.client.post(url, json=dict(vote, ticket=offered["ticket"])).json()["logged"]
        entry, = feedback.read(feedback.file_of(self.ws))
        assert entry["take"] == offered["take"]

    def test_single_take_refuses_a_cache_swap_during_verification_and_respects_feedback_off(self):
        from kakapo.studio import take_votes

        url, target, _ = self.prepare_pair()
        chapter = self.book + "/chapters/2"
        ticket = self.client.get(chapter).json()["take_choices"]["same"]["ticket"]
        vote = dict(target, choice="accept", ticket=ticket)
        with patch.dict(os.environ, KAKAPO_FEEDBACK="off"):
            off = self.enterContext(TestClient(server.create_app(self.engine, line_checker=None)))
        assert off.get(chapter).json()["take_choices"] is None
        assert not off.post(url, json=vote).json()["logged"]
        path = Path(self.ws, target["path"])
        sha = take_votes.sha256_file

        def replace_after_read(p):
            digest = sha(p)
            if p == path:
                other = path.with_suffix(".new.wav")
                other.write_bytes(wav_bytes(freq=562))
                other.replace(path)
            return digest

        with patch.object(take_votes, "sha256_file", side_effect=replace_after_read):
            assert self.client.post(url, json=vote).status_code == 409
        assert not Path(feedback.file_of(self.ws)).exists()

    def test_comparison_permission_stays_with_the_book_role_and_spoken_script(self):
        url, target, line = self.prepare_pair()
        with patch.object(books.Runner, "uses", return_value=True):
            self.save(2, status=409, note="Slow down.")
            assert self.client.post(url, json=dict(target, choice="correct", note="Slow down.")).status_code == 409
        first = self.client.post(url, json=dict(target, choice="compare")).json()["alternatives"][0]
        vote = dict(target, choice="save_pair", ticket=first["ticket"], rating="neither")
        other = self.client.post("/api/books", files={"file": ("other.md", b"# Start\n\nOther.\n\n# Next\n\nHello.", "text/markdown")})
        second, same_audio, _ = self.prepare_pair("/api/books/" + other.json()["id"])
        assert target == same_audio and self.client.post(second, json=vote).status_code == 409
        self.set_lines(2, [dict(line, label="Another role")])
        assert self.client.post(url, json=vote).status_code == 409
        for changes in (dict(text="Different words."), dict(voice="Bob")):
            self.set_lines(2, [dict(line, **changes)])
            assert self.client.post(url, json=vote).status_code == 409
            assert self.client.post(url, json=dict(target, choice="correct", note="Slow down.")).status_code == 409
        assert not self.get(2)["notes"] and self.get(3)["comparisons"]["lines"] == 0

    def test_comparisons_are_optional_deduplicated_and_remain_withdrawable(self):
        url, target, _ = self.prepare_pair()

        def call(action, **args):
            response = self.client.post(url, json=dict(**target, choice=action, **args))
            assert response.is_success, response.text
            return response.json()

        initial = call("compare")
        option = initial["alternatives"][0]
        assert not self.get(3)["comparisons"]["lines"]
        for answer, category, reason in ((option["key"], "decisive", "pacing"), ("neither", "neither", "words"), ("tie", "ties", "clarity")):
            option = call("save_pair", ticket=option["ticket"], rating=answer, note=reason)["alternatives"][0]
            assert self.get(1)["comparisons"]["lines"] == 0
            evidence = self.get(3)["comparisons"]
            assert evidence[category] == evidence["lines"] == 1
            assert sum(evidence[k] for k in ("decisive", "ties", "neither")) == 1
            assert evidence["reasons"] == {reason: 1} and not evidence["training_allowed"]
        current = self.get(2)
        assert "pacing" not in current["context"] and "clarity" not in current["context"]
        assert option["key"] not in json.dumps(current)
        # A malformed decision is not a vote for the current take. Even a
        # damaged decision must still be removable through its original ticket.
        history = Path(self.ws, "studio/books", self.bid, "comparisons.json")
        data = json.loads(history.read_text())
        next(iter(data.values()))["choice"] = "unknown-take"
        history.write_text(json.dumps(data))
        assert self.get(2)["comparisons"] is None
        call("withdraw_pair", ticket=option["version"])
        assert self.get(2)["comparisons"] == dict(lines=0, decisive=0, ties=0, neither=0, reasons={}, training_allowed=False)

    def test_corrupt_optional_history_does_not_lock_the_notes_or_get_overwritten(self):
        path = Path(self.ws, "studio/books", self.bid, "comparisons.json")
        path.write_text("incomplete")
        self.save(1, note="slow")
        saved = self.get(1)
        assert saved["comparisons"] is None and "slow" in saved["context"]
        assert path.read_text() == "incomplete"
