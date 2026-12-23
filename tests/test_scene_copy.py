"""An explicit chapter excerpt reuses the chosen takes without changing the book."""

import json
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from kakapo import book_project, books
from kakapo.project import mixdown
from kakapo.project.artifacts import sha256_file
from kakapo.project.store import ProjectStore
from kakapo.studio import scene_copy, server
from kakapo.tts import banks
from tests.helpers import WorkspaceCase, speech_engine
from tests.test_projects_api import wav_bytes


class TestSceneCopy(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.engine = speech_engine(self, "drama3")
        self.client = self.enterContext(TestClient(server.create_app(self.engine, line_checker=None)))
        upload = self.client.post("/api/books", files={"file": ("rail.md", b"# Departure\n\nThe bell rang.\n", "text/markdown")})
        self.bid = upload.json()["id"]
        self.store = ProjectStore(self.ws)
        self.assets = self.store.artifacts
        self.reference = self.assets.put_bytes(wav_bytes(freq=313), "wav")

    @property
    def base(self):
        return f"/api/books/{self.bid}/chapters/1"

    def save(self, count=4, seconds=1., missing=(), take=1):
        lines = []
        for i in range(1, count + 1):
            name, voice, text = [
                ("NARRATOR", "Story", "The station bell rang."),
                ("林乔", "Bright", "师傅，听见了吗？"),
                ("老何", "Quiet", "听见了。"),
                ("林乔", "Bright", "就是这里。"),
            ][(i - 1) % 4]
            text += f" {i}"
            req = dict(text=text, voice=voice, take=take, words="a soft whisper" if i == 2 else None)
            line = dict(id=f"l{i}", text=text, label=name, voice=voice, req=req)
            if i not in missing:
                rel = f"studio/cache/sp_line{i}_{take}"
                self.write_json(rel + ".json", dict(plugin="test.voice", inputs=[self.reference] if voice == "Bright" else []))
                Path(self.ws, rel + ".wav").write_bytes(wav_bytes(seconds, sr=24000, freq=410 + 3 * i + take))
                line["res"] = dict(path=rel + ".wav", dur=seconds)
            lines.append(line)
        response = self.client.put(self.base + "/lines", json=dict(lines=lines, text="A standalone scene."))
        assert response.is_success, response.text
        return book_project.Chapters(self.ws, self.store).find(self.bid, 1)

    def view(self, status=200):
        response = self.client.get(self.base + "/scene-copy")
        assert response.status_code == status, response.text
        if response.is_success:
            assert response.headers["cache-control"] == "no-store"
        return response.json()

    def post(self, view, first="l1", last="l4", status=200, **options):
        projects = [p.id for p in self.store.list()]
        response = self.client.post(self.base + "/scene-copy", json=dict(
            revision=view["revision"], first=first, last=last, **options))
        assert response.status_code == status, response.text
        if not response.is_success:
            assert [p.id for p in self.store.list()] == projects
            return response.json()["detail"]
        pid = response.json()["project"]
        assert pid not in projects
        project = self.store.load(pid)
        assert response.json() == {"project": pid, "clips": len(project.clips)}
        return project

    def test_bilingual_copy_is_independent_editable_and_reuses_exact_chosen_artifacts(self):
        self.save(take=1)
        source = self.save(take=2)
        source.policy = "commercial-safe"
        source.remote = True
        source.extra["attested"] = [dict(condition="test.voice")]
        source.tracks[0].gain_db = -1.
        source.clip("c2").gain_db = -4.
        source.clip("c2").placement["gap_s"] = 0.25
        source.clip("c3").placement["gap_s"] = 0.75
        self.store.save(source)
        _, music = self.store.add_track(source.id, "Old music", "music")
        source, _ = self.store.add_clip(source.id, music.id, [self.reference])
        before = source.to_dict()
        keys = sorted(self.assets.keys())
        view = self.view()
        assert len(self.store.list()) == 1 and len(view["lines"]) == 4
        assert view["lines"][1] == dict(id="l2", speaker="林乔", text="师傅，听见了吗？ 2", seconds=1., gap_s=0.25)
        assert "studio/cache" not in json.dumps(view)
        copy = self.post(view, spatial=True)
        assert copy.policy == source.policy and not copy.remote
        assert copy.extra == {"training_allowed": False, "chapter_excerpt": True}
        assert self.client.get(f"/api/projects/{copy.id}/cinematic").json()["balance"] is True
        assert copy.kind == "drama" and copy.channels == 2 and copy.sample_rate == 44100
        assert len(copy.tracks) == 1 and copy.tracks[0].layout == "flow" and not copy.tracks[0].extra
        assert self.store.times(copy)["c3"] == (3., 1.)
        assert copy.tracks[0].gain_db == -1. and copy.clip("c2").gain_db == -4.
        assert copy.clip("c1").payload["scene"]["role"] == "N" and copy.clip("c1").pan == 0
        assert copy.clip("c2").pan == copy.clip("c4").pan != 0
        assert copy.clip("c2").pan * copy.clip("c3").pan < 0
        for cid, c in copy.clips.items():
            old = source.clip(cid)
            assert len(old.takes) == 2 and c.takes == [old.take]
            assert c.payload["source"]["take"] == old.take and c.payload["said"][old.take] == old.payload["text"]
            assert c.payload["speaker"] == old.payload["speaker"] and c.payload["voice"] == old.payload["voice"]
        assert copy.clip("c2").payload["scene"]["intent"] == "a soft whisper"
        assert mixdown.mix(copy, self.assets).duration_s == 5.
        assert sorted(self.assets.keys()) == keys
        self.store.level_clip(copy.id, "c1", -6)
        self.store.delete_clip(copy.id, "c2")
        assert self.store.load(source.id).to_dict() == before and self.view() == view

    def bank_copy(self):
        self.write_json("studio/custom/voices.json", {"Bright": [{"id": "r1", "audio": "studio/custom/voice.wav"}]})
        voice = Path(self.ws, "studio/custom/voice.wav")
        voice.write_bytes(wav_bytes(freq=224))
        self.reference = sha256_file(voice)
        self.save()
        scene = self.post(self.view())
        url = f"/api/projects/{scene.id}/cinematic"
        opts = self.client.get(url).json()
        body = {k: opts[k] for k in ("revision", "setting", "mood")}
        preview = self.client.post(url + "/preview", json=body)
        assert preview.status_code == 200, preview.text[:200]
        assert not self.assets.exists(self.reference)
        return url, body, dict(approval=json.loads(preview.headers["x-scene-score"])["approval"]), voice

    def test_preview_checks_standalone_bank_file_and_current_rights(self):
        url, body, ticket, voice = self.bank_copy()
        assert self.client.post(url + "/current", json=ticket).status_code == 200
        banks.set_rights(self.ws, "default", ["Bright"], "mine")
        assert self.client.post(url + "/apply", json=ticket).status_code == 409
        voice.write_bytes(wav_bytes(freq=512))
        assert self.client.post(url + "/preview", json=body).status_code == 409

    def test_preview_rejects_hidden_or_wrong_voice_with_identical_bytes(self):
        url, body, ticket, _ = self.bank_copy()
        self.write_json("studio/custom/voices.json", {"Another": [{"id": "r1", "audio": "studio/custom/voice.wav"}]})
        assert self.client.post(url + "/apply", json=ticket).status_code == 409
        self.write_json("studio/custom/voices.json", {"Bright": [{"id": "r1", "audio": "studio/custom/voice.wav"}]})
        banks.write_meta(self.ws, "default", {"removed_clips": {"Bright": ["r1"]}})
        assert self.client.post(url + "/preview", json=body).status_code == 409
        assert not self.assets.exists(self.reference)

    def test_long_chapter_uses_only_the_selected_run_and_excludes_its_leading_gap(self):
        self.save(45, seconds=3, missing=(1, 44))
        view = self.view()
        assert view["lines"][0]["seconds"] is None
        excerpt = self.post(view, "l2", "l4")
        assert len(excerpt.clips) == 3 and all(c.pan == 0 for c in excerpt.clips.values())
        assert self.store.times(excerpt)["c1"] == (0., 3.)
        # Gaps are quantized to whole samples by the shared project timeline.
        gap = view["lines"][2]["gap_s"]
        assert abs(gap - .7) <= 1 / 44100
        assert self.store.times(excerpt)["c2"] == (3 + gap, 3.)
        assert excerpt.clip("c1").payload["source"]["line"] == 2
        assert self.post(view, "l1", "l3", 409) == scene_copy.MISSING
        assert self.post(view, "l2", "l33", 400) == scene_copy.LENGTH
        # The scene's length bounds an excerpt, not a count of lines.
        assert self.post(view, "l2", "l34", 400) == scene_copy.LENGTH
        for first, last in (("l4", "l3"), ("l0", "l5")):
            assert self.post(view, first, last, 400) == scene_copy.RANGE
        self.post(view, spatial="false", status=422)
        self.post(view, takes=["l2"], status=422)
        self.post(view, first=1, status=422)

    def test_empty_and_saved_standalone_chapters_are_read_only_until_explicit_copy(self):
        assert self.view()["lines"] == [] and not self.store.list()
        self.bid = books.OWN
        source = self.save(2, seconds=2)
        view = self.view()
        assert [p.id for p in self.store.list()] == [source.id]
        assert self.store.duration_s(self.post(view, "l1", "l1")) == 2.
        assert self.client.get(self.base + "/scene-copy").json() == view
        assert self.client.get(self.base).json()["text"] == "A standalone scene."

    def test_count_and_duration_limits_are_inclusive(self):
        self.save(32)
        assert len(self.post(self.view(), "l1", "l32").clips) == 32
        self.save(1, seconds=90, take=2)
        assert self.store.duration_s(self.post(self.view(), "l1", "l1")) == 90

    def test_busy_job_stale_source_changed_policy_and_too_short_are_refused(self):
        source = self.save()
        view = self.view()
        assert self.post(view, "l1", "l1", 400) == scene_copy.LENGTH
        with patch.object(books.Runner, "uses", return_value=True):
            assert self.view(409)["detail"] == scene_copy.BUSY
            assert self.post(view, status=409) == scene_copy.BUSY
        with self.engine.lock:
            assert self.post(view, status=409) == scene_copy.BUSY
        self.store.change(source.id, policy="hosted")
        assert self.post(view, status=409) == scene_copy.CHANGED
        view = self.view()
        self.save(take=2)
        assert self.post(view, status=409) == scene_copy.CHANGED

    def test_modified_audio_untrusted_origin_and_missing_takes_never_fall_back(self):
        self.save()
        source = self.save(take=2)
        picked = source.clip("c1").take
        view = self.view()
        path = self.assets.path(picked)
        path.write_bytes(wav_bytes(sr=24000, freq=611))
        assert self.post(view, status=409) == scene_copy.CHANGED
        path.unlink()
        assert self.view()["lines"][0]["seconds"] is None
        take = source.clip("c2").take
        record = self.assets.record(take)
        self.assets.record_path(take).write_text(json.dumps(dict(record, received=True)))
        current = self.view()
        assert current["lines"][1]["seconds"] is None
        assert self.post(current, "l2", "l4", 409) == scene_copy.MISSING

    def test_withdrawal_covers_both_projects_and_invalidates_an_earlier_offer(self):
        source = self.save()
        view = self.view()
        copy = self.post(view)
        self.store.forget_inputs([self.reference], prune_extra=book_project.forget_takes)
        for pid in (source.id, copy.id):
            after = self.store.load(pid)
            assert after.clip("c2").take is None and after.clip("c1").take
        assert self.post(view, status=409) == scene_copy.CHANGED

    def test_edited_dialogue_cannot_relabel_a_prior_recording_from_the_same_voice(self):
        source = self.save(2, seconds=2)
        lines = [c.payload["line"] for c in book_project.narration_clips(source)]
        for i, line in enumerate(lines, 1):
            line["res"] = dict(path=f"studio/cache/sp_line{i}_1.wav", dur=2.)
        lines[1]["text"] = lines[1]["req"]["text"] = "That was yesterday."
        lines[1].pop("key")
        assert self.client.put(self.base + "/lines", json=dict(lines=lines)).is_success
        view = self.view()
        assert view["lines"][1]["seconds"] is None
        assert self.post(view, "l1", "l2", 409) == scene_copy.MISSING
        assert len(self.post(view, "l1", "l1").clips) == 1

    def test_legacy_mirror_requires_a_normal_reopen_before_migration(self):
        source = self.save()
        mirror = Path(self.ws, "studio/books", self.bid, "state/1.json")
        mirror.write_text(mirror.read_text() + "\n")
        self.view(409)
        assert self.store.load(source.id) == source and len(self.store.list()) == 1
