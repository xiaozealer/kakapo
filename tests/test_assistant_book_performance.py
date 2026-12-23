"""Creative retakes through the global assistant with a disposable shelf and speech worker.

A scripted model chooses the registered `performance` tool and fills its typed styles and lines.
Approval, rechecks, locks, rights and undo are Studio's own checks on every path."""

import json
import os
import time
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from kakapo import books, marking
from kakapo.studio import assistant_book_performance as acting
from kakapo.studio import listening, server
from kakapo.studio.book_scope import Clarify, Scope
from kakapo.studio.conversation.director import Director
from kakapo.tts import banks
from tests.helpers import WorkspaceCase, clip, speech_engine
from tests.test_projects_api import wav_bytes


@pytest.mark.parametrize("styles,text,words", [
    (["light", "playful"], "Who's at the door?", "light, playful"),
    (["relieved"], "Who's at the door?", "relieved"),
    (["gentle"], "门外是谁？", "温柔"),
    (["nervous", "whispering"], "Who's at the door?", "nervous, whispering"),
    (["calm"], "门外是谁？", "平静"),
])
def test_typed_styles_in_the_language_of_the_script(styles, text, words):
    req = Scope.of({}, "performance", styles=tuple(styles))
    assert acting._direction(req, dict(text=text)) == (words, "whispering" in styles)


@pytest.mark.parametrize("styles", [(), ("light", "warm", "calm", "sad"), ("shouting",), ("light", "shouting")])
def test_styles_outside_the_bounded_vocabulary_are_refused(styles):
    with pytest.raises(Clarify):
        acting._direction(Scope.of({}, "performance", styles=styles), dict(text="Who's at the door?"))


# The scripted model's typed call for each request in these tests.
STEPS = {
    "Try a lighter, more playful delivery for this line": dict(styles=["light", "playful"]),
    "Make this performance sound relieved": dict(styles=["relieved"]),
    "这句换成温柔一点的语气": dict(styles=["gentle"]),
    "Retake line 3 with a nervous whisper": dict(styles=["nervous", "whispering"], first_line=3),
}


def clean():
    return dict(status="pass", issues=[], missing={}, checked=["signal", "speaker", "transcript", "artifacts"],
                models={"transcribe/1": "local", "embed_speaker/1": "local", "artifacts": "local"},
                similarity=.83)


class TestPerformance(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.root = Path(self.ws)
        for i, name in enumerate(("lia", "second")):
            (self.root / f"{name}.wav").write_bytes(wav_bytes(2, freq=333 + i * 63))
        self.write_json("clone/bank/bank.json", {"Lia": [clip("lia", audio="lia.wav"), clip("second", audio="second.wav")]})
        # Drama 3 needs more memory than a small test machine has. Only its stand-in runs here.
        self.enterContext(patch("kakapo.memory.budget_gb", lambda: 33.6))
        self.engine = speech_engine(self, "drama3")
        self.engine.ref_clips = 2
        self.engine.direction = 1.0
        self.client = self.enterContext(TestClient(server.create_app(self.engine, line_checker=None)))
        self.context = dict(book="000000000000", chapter=1, line=2, workspace="script")
        self.url = "/api/books/000000000000/chapters/1"
        self.review = clean()
        self.listened = []
        lines = []
        for i, text in enumerate(("别担心，他已经到了。", "I knew you'd make it.", "Did you hear the news?")):
            req = dict(text=text, voice="Lia", ref_id="lia", support_ref_id="second", mood="auto",
                       words="平静" if i == 0 else "calm", take=2)
            response = self.client.post("/api/tts", json=req)
            assert response.is_success, response.text
            result = response.json()
            # The worker emits identical tones. Distinguish original audio before saving it.
            (self.root / result["path"]).write_bytes(wav_bytes(2, freq=610 + i * 23))
            lines.append(dict(req, label="Lia", req=req, res=result, sheet=dict(words=req["words"])))
        self.save(lines)
        self.orig = self.rows()
        self.files = {p: p.read_bytes() for p in self.root.glob("studio/cache/sp_*") if p.is_file()}

        def inspect(_, engine, line, project, *, chapter, include_emotion):
            assert engine is self.engine and project.id
            index = next(i for i, row in enumerate(chapter) if row is line)
            self.listened.append(deepcopy(line))
            if line["res"]["path"] != self.orig[index]["res"]["path"]:
                return deepcopy(self.review)
            return clean()

        self.enterContext(patch.object(listening, "inspect_line", inspect))

        def turn(director, frame, schema):
            director.calls += 1
            director.produced = True
            if frame.get("phase") == "review":
                return dict(kind="reply", text="Keep for listening.")
            if frame.get("rejected"):
                return dict(kind="clarify", text=frame["rejected"][-1]["reason"])
            return dict(kind="tool", name="plan", arguments=dict(steps=[dict(op="performance", **STEPS[self.message])]))

        self.enterContext(patch.object(Director, "available", property(lambda director: True)))
        self.enterContext(patch.object(Director, "assistant_turn", turn))

    def save(self, lines):
        result = self.client.put(self.url + "/lines", json=dict(lines=lines, text="\n".join(line["text"] for line in lines)))
        assert result.is_success, result.text

    def rows(self):
        return self.client.get(self.url).json()["lines"]

    def ask(self, message="Try a lighter, more playful delivery for this line", previous=None, **ctx):
        self.message = message
        result = self.client.post("/api/assistant", json=dict(message=message, previous=previous, context=dict(self.context, **ctx)))
        assert result.is_success, result.text
        return result.json()

    def accept(self, proposal, undo=False, expected=200):
        action = "undo" if undo else "confirm"
        token = proposal["undo" if undo else "token"]
        result = self.client.post("/api/assistant/" + action, json={"token": token})
        for _ in range(200):
            job = result.json().get("job")
            if not job:
                break
            time.sleep(.025)
            result = self.client.get("/api/assistant/jobs/" + job)
        assert result.status_code == expected and not result.json().get("job"), result.text
        return result.json()

    def test_unavailable_performance_direction_shows_the_model_controls_only_on_request(self):
        self.engine.direction = 0.
        response = self.ask()
        assert "token" not in response and response["links"][0]["target"] == "models"
        assert self.rows() == self.orig and not self.listened

    def test_explicit_style_keeps_other_lines_and_references_then_undo(self):
        offer = self.ask(direct=True)
        assert offer["action"] == "book-performance" and offer.get("token"), offer
        assert self.listened == [] and self.rows() == self.orig
        assert len(offer["audio"]) == 1
        assert {p for p in self.root.glob("studio/cache/sp_*") if p.is_file()} == set(self.files)
        preview = self.accept(offer)
        assert self.rows() == self.orig and len(self.listened) == 2
        assert len(preview["audio"]) == 2 and preview.get("token") and "undo" not in preview, preview
        samples = [self.client.get(row["url"]) for row in preview["audio"]]
        assert all(x.is_success for x in samples) and samples[0].content != samples[1].content
        result = self.accept(preview)
        assert result["refresh"] == "book" and "undo" in result
        self.accept(preview, expected=409)
        rows = self.rows()
        assert rows[0] == self.orig[0] and rows[2] == self.orig[2]
        original, chosen = self.orig[1], rows[1]
        assert chosen["req"] == dict(original["req"], words="light, playful")
        assert chosen["sheet"]["words"] == chosen["words"] == chosen["req"]["words"]
        assert chosen["id"] == original["id"] and chosen["key"] != original["key"]
        assert chosen["res"]["ref_id"] == "lia" and chosen["res"]["more_refs"][0]["id"] == "second"
        assert chosen["res"]["path"] != original["res"]["path"]
        assert all(p.read_bytes() == data for p, data in self.files.items())
        self.accept(result, undo=True)
        assert self.rows() == self.orig
        assert all(p.read_bytes() == data for p, data in self.files.items())

    def test_chinese_direction_and_unavailable_subjective_check(self):
        self.review.update(status="partial", missing={"emotion/1": "unavailable"})
        start = self.ask("这句换成温柔一点的语气", line=1, lang="zh")
        assert start["action"] == "book-performance" and "温柔" in start["details"][0], start
        alternate = self.accept(start)
        assert "token" in alternate and "仅供参考" in alternate["detail"]
        assert any("emotion/1" in x for x in alternate["details"])
        result = self.accept(alternate)
        assert self.rows()[0]["req"]["words"] == "温柔"
        self.accept(result, undo=True)
        assert self.rows() == self.orig

    def test_explicit_whisper_keeps_the_nervous_qualifier_and_labels_advice(self):
        issue = dict(code="voiced_whisper", retry=False, at_s=.53)
        with patch.object(acting.whisper_reviewer, "inspect", return_value=[issue]) as inspect:
            start = self.ask("Retake line 3 with a nervous whisper")
            assert start["action"] == "book-performance" and "line 3" in start["title"]
            alternate = self.accept(start)
            assert inspect.call_count == 1
        assert alternate.get("token") and "advisory" in alternate["detail"]
        assert any("0.53 s" in x and "Whisper" in x for x in alternate["details"])
        assert self.listened[-1]["req"]["words"] == "nervous, whispering"
        assert self.listened[-1]["id"] == self.orig[2]["id"]
        assert self.rows() == self.orig

    def test_technical_failures_keep_original_but_allow_comparison(self):
        for code in ("voice", "cast", "ambiguous_cast", "words", "click", "rushed", "saturation"):
            with self.subTest(code=code):
                self.review.update(status="check", issues=[dict(code=code)])
                pair = self.accept(self.ask("Make this performance sound relieved"))
                assert len(pair["audio"]) == 2 and "token" not in pair and "undo" not in pair
        self.review = dict(clean(), status="partial", missing={"embed_speaker/1": "unavailable"})
        pair = self.accept(self.ask("Make this performance sound relieved"))
        assert "token" not in pair and self.rows() == self.orig

    def test_user_must_confirm_again_after_a_new_direction(self):
        alternate = self.accept(self.ask())
        revised = self.ask("Make this performance sound relieved", previous=alternate["turn"])
        assert revised.get("token") and "relieved" in revised["details"][0], revised
        self.accept(alternate, expected=409)
        assert self.rows() == self.orig

    def test_approval_rechecks_source_reference_and_file(self):
        for path in (self.root / "second.wav", self.root / "lia.wav", self.root / self.orig[1]["res"]["path"]):
            with self.subTest(path=path.name):
                alternate = self.accept(self.ask())
                source, stat = path.read_bytes(), path.stat()
                # Same length and modification time. Only a content check will catch this.
                path.write_bytes(wav_bytes(2, freq=901))
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
                self.accept(alternate, expected=409)
                path.write_bytes(source)
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        assert self.rows() == self.orig

    def test_changed_candidate_or_generation_record_invalidates_approval(self):
        alternate = self.accept(self.ask())
        path = self.root / self.listened[-1]["res"]["path"]
        path.write_bytes(wav_bytes(3, freq=798))
        self.accept(alternate, expected=409)
        alternate = self.accept(self.ask("Make this performance sound relieved"))
        record = marking.speech_record_path(self.root / self.listened[-1]["res"]["path"])
        record.write_text("{}")
        self.accept(alternate, expected=409)
        assert self.rows() == self.orig

    def test_undo_rejects_an_intervening_change(self):
        selected = self.accept(self.accept(self.ask()))
        changed = self.rows()
        changed[0]["label"] = "Other"
        self.save(changed)
        self.accept(selected, undo=True, expected=409)
        assert self.rows() == changed

    def test_lock_after_offer_and_after_preview(self):
        for at_preview in (False, True):
            with self.subTest(at_preview=at_preview):
                action = self.ask()
                if at_preview:
                    action = self.accept(action)
                changed = deepcopy(self.orig)
                changed[1]["locked"] = True
                self.save(changed)
                self.accept(action, expected=409)
                assert "token" not in self.ask()
                assert self.rows() == changed
                self.save(self.orig)

    def test_unauthorized_voice_on_strict_project_and_subsequent_withdrawal(self):
        banks.set_rights(self.ws, self.engine.bank_name, ["Lia"], "consent")
        candidate = self.accept(self.ask())
        banks.set_rights(self.ws, self.engine.bank_name, ["Lia"], "unknown")
        self.accept(candidate, expected=409)
        shelf = books.Shelf(self.ws)
        project = shelf.chapters.find(self.context["book"], 1)
        project.policy = "commercial-safe"
        shelf.chapters.store.save(project)
        answer = self.ask()
        assert "token" not in answer and "rights" in answer["detail"], answer
        assert self.rows() == self.orig

    def test_plain_line_with_unpinned_clip_and_saved_level_keeps_its_request(self):
        req = dict(voice="Lia", text="How did you find that?", gain_db=-2, mood="auto")
        res = self.client.post("/api/tts", json=req).json()
        (self.root / res["path"]).write_bytes(wav_bytes(2, freq=506))
        self.save([dict(req, req=req, label="Lia", res=res)])
        self.orig = self.rows()
        proposal = self.ask("Make this performance sound relieved", line=1)
        candidate = self.accept(proposal)
        result = self.accept(candidate)
        assert self.rows()[0]["req"] == dict(self.orig[0]["req"], words="relieved")
        self.accept(result, undo=True)
        assert self.rows() == self.orig

    def test_shared_key_and_saved_record_mismatch_refuse_a_render(self):
        revised = deepcopy(self.orig)
        revised[2] = dict(revised[1], id=revised[2]["id"])
        self.save(revised)
        assert "token" not in self.ask()
        self.save(self.orig)
        record = marking.speech_record_path(self.root / self.orig[1]["res"]["path"])
        record.write_text("{}")
        refused = self.ask()
        assert "token" not in refused and "Generate the line again" in refused["detail"]
        assert not self.listened

    def test_a_take_from_another_speech_model_asks_for_that_model(self):
        record = marking.speech_record_path(self.root / self.orig[1]["res"]["path"])
        saved = json.loads(record.read_text())
        record.write_text(json.dumps(dict(saved, plugin="other.speech-model")))
        response = self.ask()
        assert "token" not in response and response["links"][0]["target"] == "models"
        assert "original local speech model" in response["detail"]
        assert self.rows() == self.orig and not self.listened

    def test_an_unreadable_book_is_reported_as_such_and_no_model_runs(self):
        from kakapo.studio.conversation import actions_api

        def missing(*args, **kwargs):
            raise FileNotFoundError("text/2.txt")
        with patch.object(actions_api, "selection_revision", missing), \
                patch.object(Director, "assistant_turn", side_effect=AssertionError("no model call")):
            response = self.ask()
        assert "token" not in response and "couldn't read the open project or book" in response["detail"]
        assert response["links"][0]["target"] != "models" and self.rows() == self.orig

    def test_disabled_directions_and_manually_approved_lines_are_read_only(self):
        self.engine.direction = 0
        assert "token" not in self.ask()
        self.engine.direction = 1
        changed = deepcopy(self.orig)
        changed[1]["approved"] = True
        self.save(changed)
        assert "token" not in self.ask()
        assert not self.listened and self.rows() == changed


@pytest.mark.parametrize("change", [
    dict(status="retry"), dict(status="partial"), dict(status="check"), dict(status="check", issues=[dict(code="delivery", retry=True)]),
    dict(missing={"transcribe/1": "unavailable"}), dict(missing={"cast": "incomplete", "emotion/1": "unavailable"}),
    dict(checked=["signal", "speaker", "transcript"]), dict(models={"artifacts": "other"}),
    dict(checked=["signal", "speaker", "artifacts"]), dict(checked=["signal", "transcript", "artifacts"]),
    dict(status="check", issues=[dict(code="delivery"), dict(code="repeated_line")]),
])
def test_never_weaken_a_technical_guard(change):
    assert not acting._eligible(clean(), dict(clean(), **change))


def test_an_advisory_change_does_not_require_a_listener_to_approve_the_direction():
    before = dict(clean(), checked=[*clean()["checked"], "whisper"], models={**clean()["models"], "whisper": "local"})
    assert acting._eligible(before, dict(clean(), status="check", issues=[dict(code="delivery", retry=False)]))
    assert acting._eligible(before, dict(clean(), status="partial", missing={"whisper": "insufficient_signal"}))
