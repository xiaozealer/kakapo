"""Measured narration changes use the saved performance, never the TTS worker."""
import hashlib
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from kakapo import audio_review, marking
from kakapo.project.store import ProjectStore
from kakapo.reviewer import speech
from kakapo.studio import listening, pace_repair, server
from tests.helpers import WorkspaceCase, clip, speech_engine


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires FFmpeg atempo")
class TestPace(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")]})
        self.engine = speech_engine(self, "drama3")
        self.client = TestClient(server.create_app(self.engine, line_checker=None))
        self.addCleanup(self.client.close)
        book = self.client.post("/api/books", files={"file": ("pace.md", b"# Dawn\n\nListen.\n", "text/markdown")}).json()
        self.url = f"/api/books/{book['id']}/chapters/1"
        self.source = Path(self.engine.cache) / "sp_test.wav"
        self.source.parent.mkdir(parents=True, exist_ok=True)
        rate = 24000
        wave = 0.2 * np.sin(2 * np.pi * 220 * np.arange(4 * rate) / rate)
        sf.write(self.source, np.column_stack((wave, wave * 0.5)), rate)
        self.write_json("studio/cache/sp_test.json", {"plugin": "test.narration", "inputs": ["a" * 64]})
        self.digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.problem = False
        self.spoof = False
        self.rushed = False

        def inspect(_, engine, line, project, *, chapter, include_emotion):
            text = line["text"]
            heard = "Wrong." if self.problem else text
            signal = audio_review.measure(Path(engine.root) / line["res"]["path"])
            evidence = audio_review.review(signal, text, heard=heard, similarity=0.93)
            if self.rushed:
                evidence["checked"].append("timing")
                if line["res"]["path"] == "studio/cache/sp_test.wav":
                    evidence["status"] = "check"
                    evidence["issues"].append(dict(code="rushed", action="Check timing.", at_s=.1))
            result = dict(evidence, signal=signal, heard=heard, models={"transcribe/1": "local"}, missing={})
            result["review"] = speech.performance(result, line, whisper=False, directed=False)
            if self.spoof:
                result["review"]["evidence"]["pace"]["rate"] = 144
            return result

        mock = patch.object(listening, "inspect_line", inspect)
        mock.start()
        self.addCleanup(mock.stop)
        self.start = self.save("The first ferry left the island at half past five.")

    def save(self, text, *, label="NARRATOR", duplicate=False):
        lines = []
        for i, words in enumerate((text, text if duplicate else "What did you see?")):
            req = dict(text=words, voice="NARRATOR", mood="auto", ref_id="n1")
            lines.append(dict(req, label=label if not i else "Guest", req=req,
                              res=dict(path="studio/cache/sp_test.wav", ref_id="n1", dur=4.0)))
        reply = self.client.put(self.url + "/lines", json={"lines": lines})
        assert reply.is_success, reply.text
        return self.current()

    def current(self):
        return self.client.get(self.url).json()["lines"]

    def send(self, choice="review", ticket="", expected=200, **extra):
        line = self.current()[0]
        body = dict(index=0, key=line["key"], path=line["res"]["path"], choice=choice, ticket=ticket, **extra)
        response = self.client.post(self.url + "/listen", json=body)
        assert response.status_code == expected, response.text
        return response.json()

    def offer(self):
        data = self.send(narration_targets={"words": 165})
        proposal = data["repair"]
        assert proposal["rate"] == 150 and 1.1 <= proposal["factor"] <= 1.2
        assert proposal["action"] == "pace" and proposal["unit"] == "words"
        return proposal["ticket"]

    def test_rushed_dialogue_can_be_slowed_without_applying_narration_targets(self):
        self.rushed = True
        original = self.save(self.start[0]["text"], label="May")
        with patch.object(self.engine.speech, "plan", side_effect=AssertionError("no regeneration")):
            proposal = self.send(narration_targets={"words": 160})["repair"]
            assert proposal["action"] == "pace" and .85 < proposal["factor"] < 1
            assert proposal["goal"] < proposal["rate"]
            preview = self.send("preview_repair", proposal["ticket"])
            assert preview["ticket"] and self.current() == original
            assert preview["review"]["review"]["evidence"]["pace"]["rate"] <= proposal["goal"]
            selected = self.send("select_repair", preview["ticket"])
            assert self.current()[0]["res"]["dur"] > 4
            assert self.current()[1] == original[1]
            self.send("select_repair", selected["ticket"])
            assert self.current()[0]["res"]["path"] == original[0]["res"]["path"]
            assert self.current()[1] == original[1]

    def test_rushed_take_still_requires_a_match_and_compatible_narration_minimum(self):
        self.rushed = True
        assert "repair" not in self.send(narration_targets={"words": 149})
        assert "repair" in self.send()
        self.problem = True
        assert "repair" not in self.send()

    def test_play_select_and_undo_keep_script_pitch_and_audio_provenance(self):
        with patch.object(self.engine.speech, "plan", side_effect=AssertionError("no regeneration")):
            preview = self.send("preview_repair", self.offer())
            assert preview["ticket"] and preview["review"]["review"]["evidence"]["pace"]["rate"] >= 165
            assert self.current() == self.start
            body = self.client.get(preview["url"]).content
            assert body and hashlib.sha256(body).hexdigest() != self.digest
            selected = self.send("select_repair", preview["ticket"])
            after = self.current()
            assert after[1] == self.start[1]
            assert after[0]["req"] == self.start[0]["req"]
            assert [x["res"]["path"] for x in after[0]["takes"]] == [self.start[0]["res"]["path"], selected["path"]]
            for item, url in zip(after[0]["takes"], [self.start[0]["res"]["url"], preview["url"]], strict=True):
                assert item["res"]["url"] == url
                assert self.client.get(url).content == (Path(self.ws) / item["res"]["path"]).read_bytes()
            path = Path(self.ws) / selected["path"]
            assert path.read_bytes() == body
            assert marking.model_of(path) == "test.narration"
            assert marking.speech_record(path)["inputs"] == [self.digest, "a" * 64]
            audio, sr = sf.read(path)
            assert sr == 24000 and audio.shape[1] == 2 and 3.3 < len(audio) / sr < 3.65
            peak_hz = np.argmax(np.abs(np.fft.rfft(audio[:, 0]))) * sr / len(audio)
            assert abs(peak_hz - 220) < 1
            assert np.allclose(audio[:, 1], audio[:, 0] * 0.5, atol=1e-4)
            self.send("select_repair", selected["ticket"])
            assert self.current() == self.start
            assert hashlib.sha256(self.source.read_bytes()).hexdigest() == self.digest
            again = self.send("preview_repair", self.offer())
            assert again["url"] == preview["url"]

    def test_history_uses_current_local_urls_and_keeps_unavailable_rows(self):
        lines = self.current()
        rows = [dict(text="Old", res=dict(path=path, url="https://example.invalid/old"))
                for path in ("studio/cache/sp_test.wav", "studio/cache/gone.wav", "../outside.wav")]
        lines[0]["takes"] = rows
        assert self.client.put(self.url + "/lines", json={"lines": lines}).is_success
        saved = self.current()[0]
        assert [t["res"].get("url") for t in saved["takes"]] == [lines[0]["res"]["url"], None, None]
        assert [t["res"]["path"] for t in saved["takes"]] == [t["res"]["path"] for t in rows]

    def test_incomplete_history_keeps_the_review_but_cannot_offer_a_destructive_edit(self):
        for history in ([dict(text="old")], [None], "legacy", [dict(res=dict(path="other.wav"))]):
            lines = self.current()
            lines[0]["takes"] = history
            assert self.client.put(self.url + "/lines", json={"lines": lines}).is_success
            before = self.current()
            result = self.send(narration_targets={"words": 165})
            assert result["status"] == "pass" and "repair" not in result
            assert self.current() == before and before[0]["takes"] == history

    def test_requires_a_reachable_user_goal_and_a_single_unambiguous_narrator(self):
        for target in ({}, {"words": 141}, {"words": 181}, {"han": 165}):
            assert "repair" not in self.send(narration_targets=target)
        for target in ({"words": 0}, {"han": True}, {"words": "170"}, {"factor": 2}):
            self.send(expected=422, narration_targets=target)
        text = self.start[0]["text"]
        for options in (dict(label="May"), dict(duplicate=True)):
            self.save(text, **options)
            assert "repair" not in self.send(narration_targets={"words": 165})
        self.save("小梅望着河对岸的灯光。")
        proposal = self.send(narration_targets={"han": 165})["repair"]
        assert proposal["unit"] == "han" and proposal["goal"] == 165

    def test_tempo_must_be_verified_after_processing(self):
        ticket = self.offer()
        self.problem = True
        assert self.send("preview_repair", ticket)["ticket"] is None
        self.problem = False
        ticket = self.offer()
        self.spoof = True
        assert self.send("preview_repair", ticket)["ticket"] is None
        assert self.current() == self.start

    def test_reject_stale_or_changed_take_and_failed_filter(self):
        ticket = self.offer()
        with patch.object(pace_repair.subprocess, "run", side_effect=subprocess.TimeoutExpired("ffmpeg", 15)):
            self.send("preview_repair", ticket, expected=400)
        assert self.current() == self.start
        self.send("preview_repair", ticket, expected=409)
        preview = self.send("preview_repair", self.offer())
        path = next(self.source.parent.glob("sp_pace_*.wav"))
        path.write_bytes(self.source.read_bytes())
        self.send("select_repair", preview["ticket"], expected=409)
        assert self.current() == self.start

    def withdraw(self, *, select):
        # An older support is no longer in the bank, but is still recorded
        # as a parent of the original performance.
        self.engine.remember("sp_test", "old_support.wav")
        preview = self.send("preview_repair", self.offer())
        dest = next(self.source.parent.glob("sp_pace_*.wav"))
        if select:
            self.send("select_repair", preview["ticket"])
        assert self.client.get(preview["url"]).status_code == 200
        self.engine.forget_clips(["old_support.wav"])
        assert not self.source.exists() and not dest.exists() and not dest.with_suffix(".json").exists()
        assert self.client.get(preview["url"]).status_code != 200
        assert not self.current()[0]["res"]

    def test_withdrawal_includes_unsaved_auditions(self):
        self.withdraw(select=False)

    def test_withdrawal_includes_selected_take_and_its_cache(self):
        self.withdraw(select=True)

    def test_withdrawal_while_adjusting_tempo_cannot_republish_a_take(self):
        self.engine.remember("sp_test", "old_support.wav")
        process = pace_repair._faster

        def withdraw(*args):
            result = process(*args)
            self.engine.forget_clips(["old_support.wav"])
            return result

        with patch.object(pace_repair, "_faster", side_effect=withdraw):
            self.send("preview_repair", self.offer(), expected=409)
        assert not list(self.source.parent.glob("sp_pace_*"))

    def test_same_url_different_provenance_invalidates_offer_selection_and_undo(self):
        for stage in ("offer", "select", "undo"):
            ticket = self.offer()
            path = self.source
            if stage != "offer":
                ticket = self.send("preview_repair", ticket)["ticket"]
                if stage == "select":
                    path = next(self.source.parent.glob("sp_pace_*.wav"))
                else:
                    ticket = self.send("select_repair", ticket)["ticket"]
            before = self.current()
            metadata = path.with_suffix(".json")
            saved = metadata.read_bytes()
            metadata.write_text('{"plugin":"different","inputs":[]}')
            self.send("preview_repair" if stage == "offer" else "select_repair", ticket, expected=409)
            assert self.current() == before
            metadata.write_bytes(saved)

    def test_concurrent_edit_to_a_saved_take_is_preserved(self):
        ticket = self.send("preview_repair", self.offer())["ticket"]
        lines = self.current()
        lines[0]["res"].update(edit={"label": "My edit", "from": lines[0]["res"]["path"]}, reached=99)
        assert self.client.put(self.url + "/lines", json={"lines": lines}).is_success
        before = self.current()
        self.send("select_repair", ticket, expected=409)
        assert self.current() == before and self.current()[0]["res"]["reached"] == 99

    def test_original_is_frozen_before_the_first_review(self):
        inspect = listening.inspect_line

        def changed(*args, **kwargs):
            result = inspect(*args, **kwargs)
            self.write_json("studio/cache/sp_test.json", {"plugin": "another"})
            return result

        with patch.object(listening, "inspect_line", side_effect=changed):
            self.send(narration_targets={"words": 165}, expected=409)
            self.write_json("studio/cache/sp_test.json", {"plugin": "test.narration", "inputs": ["a" * 64]})
            self.send(expected=409)  # A pass without a proposed change is equally stale.

    def test_identical_import_cannot_replace_a_generated_takes_provenance(self):
        preview = self.send("preview_repair", self.offer())
        store = ProjectStore(self.ws)
        key = store.artifacts.put(next(self.source.parent.glob("sp_pace_*.wav")), origin="imported")
        before = store.artifacts.record(key)
        self.send("select_repair", preview["ticket"], expected=409)
        assert self.current() == self.start
        assert store.artifacts.record(key) == before
