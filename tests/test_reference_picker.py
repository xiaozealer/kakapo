"""The picker uses the same storage, permission checks and workers as a real project."""
import json
from pathlib import Path

import soundfile as sf
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo import recipes
from kakapo.studio import reference_api
from kakapo.tts import banks
from tests.test_bindings_more import PlanCase, write_wav
from tests.test_projects_api import wav_bytes


class ReferencePicker(PlanCase):
    def setUp(self):
        super().setUp()
        app = FastAPI()
        app.include_router(reference_api.make_router(self.ex))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.before = self.project().to_dict()
        upload = self.client.post("/api/reference/upload", files={"file": ("sample.wav", wav_bytes(16), "audio/wav")})
        self.assertEqual(upload.status_code, 200, upload.text)
        self.key = upload.json()["key"]

    def post(self, url, **data):
        return self.client.post("/api/reference/" + url, json={"project": self.p.id, **data})

    def selected(self, source, start=1, end=3):
        selected = self.post("select", source=source, start_s=start, end_s=end)
        self.assertEqual(selected.status_code, 200, selected.text)
        return {"audio": source, "selection": {"start_s": start, "end_s": end, "key": selected.json()["key"]}}

    def test_upload_and_preview_are_not_timeline_edits(self):
        inspected = self.post("inspect", source=self.key, op="convert_voice/1")
        self.assertEqual(inspected.status_code, 200, inspected.text)
        self.assertEqual(inspected.json()["dur"], 16)
        ref = self.selected(self.key)
        r = self.post("preview", clip=self.clip, offset=1.5, take=self.source_key, params={"voice": [ref]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["duration"], 3)
        job = self.ex.wait(r.json()["job"])
        self.assertEqual(job["state"], "done", job)
        out = job["steps"][0]["artifacts"][0]
        self.assertIn(ref["selection"]["key"], self.artifacts.record(out)["inputs"])
        self.assertEqual(self.project().to_dict(), self.before)

    def test_unknown_maximum_allows_long_conversion_without_preview(self):
        info = self.post("inspect", source=self.key, op="convert_voice/1").json()
        self.assertNotIn("max_s", info["limits"])
        self.assertEqual(info["limits"]["preview_above_s"], 10)
        self.assertLessEqual(info["auto"]["end_s"] - info["auto"]["start_s"], 10.00001)
        source = self.artifacts.put(write_wav(Path(self.ws) / "song.wav", secs=24))
        _, clip = self.store.add_clip(self.p.id, self.track, [source], name="song")
        before = self.project().to_dict()
        params = {"voice": [self.selected(self.key, 0, 16)]}

        def run(data):
            proposal = recipes.plan("change-voice", self.p.id, clip.id, data, self.ex)
            self.assertTrue(proposal["runnable"], proposal)
            return self.run_plan(proposal["plan"])

        self.assertEqual(run(params)["state"], "done")
        self.assertNotEqual(before, self.project().to_dict())

    def test_match_uses_the_full_performance_even_for_a_high_excerpt(self):
        import numpy as np

        from tests.test_voice_reference import tone

        def sample(name, x):
            path = Path(self.ws) / name
            sf.write(path, x, 16000, subtype="PCM_16")
            return self.artifacts.put(path)

        source = sample("source-pitch.wav", np.concatenate([tone(18, 220), tone(10, 330)]))
        ref = sample("target-pitch.wav", tone(4, 220 * 2 ** (3 / 12)))
        _, clip = self.store.add_clip(self.p.id, self.track, [source], name="pitch")
        params = {"voice": [self.selected(ref)], "pitch_mode": "match"}
        for cached in (False, True):
            r = self.post("preview", clip=clip.id, take=source, offset=18, params=params)
            self.assertEqual(r.status_code, 200, r.text)
            job = self.ex.wait(r.json()["job"])
            self.assertEqual(job["state"], "done", job)
            step = job["steps"][0]
            self.assertEqual(step["cache_hit"], cached)
            # The stand-in explicitly drops pitch. The warning also survives a cache hit.
            self.assertAlmostEqual(step["conversion_warning"]["semitones"], -3, delta=.15)
            self.assertEqual(self.artifacts.record(step["artifacts"][0])["args"]["pitch_shift"], 3)
        proposal = recipes.plan("change-voice", self.p.id, clip.id, params, self.ex)
        self.assertTrue(proposal["runnable"], proposal)
        full = self.run_plan(proposal["plan"])
        self.assertEqual(full["state"], "done", full)
        self.assertEqual(self.artifacts.record(full["steps"][0]["artifacts"][0])["args"]["pitch_shift"], 3)

    def test_optional_preview_can_reuse_cached_audio(self):
        source = self.artifacts.put(write_wav(Path(self.ws) / "song.wav", secs=24))
        _, clip = self.store.add_clip(self.p.id, self.track, [source], name="song")
        params = {"voice": [self.selected(self.key, 0, 16)]}
        before = self.project().to_dict()
        for cached in (False, True):
            preview = self.post("preview", clip=clip.id, take=source, params=params)
            self.assertEqual(preview.status_code, 200, preview.text)
            job = self.ex.wait(preview.json()["job"])
            self.assertEqual(job["state"], "done", job)
            self.assertEqual(job["steps"][0]["cache_hit"], cached)
        self.assertEqual(before, self.project().to_dict())

    def test_skip_silent_intro_only_on_automatic_preview(self):
        import numpy as np

        path = Path(self.ws) / "intro.wav"
        samples = np.r_[np.zeros(14 * 16000), np.full(14 * 16000, .2)]
        samples[100] = .9  # a click in the silent intro
        sf.write(path, samples, 16000)
        key = self.artifacts.put(path)
        _, clip = self.store.add_clip(self.p.id, self.track, [key], name="intro")
        params = dict(clip=clip.id, take=key, params={"voice": [self.selected(self.key)]})
        response = self.post("preview", offset=0, **params)
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("No clear audio", response.text)
        response = self.post("preview", auto_offset=True, offset=0, **params)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertAlmostEqual(response.json()["offset"], 13.75)
        self.assertEqual(self.ex.wait(response.json()["job"])["state"], "done")

    def test_range_is_applied_to_speech_and_conversion(self):
        ref = self.selected(self.clip, .2, 2.3)
        key = ref["selection"]["key"]
        self.assertAlmostEqual(sf.info(self.artifacts.path(key)).duration, 2.1, places=3)
        for iid, clip, fields in (("add-speech", None, {"lang": "en", "text": "Hi"}), ("change-voice", self.clip, {})):
            proposal = recipes.plan(iid, self.p.id, clip, dict(voice=[ref], **fields), self.ex)
            self.assertTrue(proposal["runnable"], proposal)
            result = self.run_plan(proposal["plan"])
            self.assertEqual(result["state"], "done", result)
            self.assertIn(key, self.artifacts.record(result["steps"][0]["artifacts"][0])["inputs"])

    def test_invalid_ranges_or_stale_inputs(self):
        for start, end in ((False, 2), (1, 0), (-1, 2), (0, 20), (3, 3)):
            self.assertEqual(self.post("select", source=self.key, start_s=start, end_s=end).status_code, 400)
        self.assertEqual(self.post("select", source=str(self.artifacts.path(self.key)), start_s=0, end_s=1).status_code, 400)
        self.assertEqual(self.post("preview", clip=self.clip, take=self.key, offset=0).status_code, 400)
        self.assertEqual(self.post("select", source=self.key, original=self.source_key, start_s=0, end_s=1).status_code, 400)
        ref = self.selected(self.clip)
        self.store.add_take(self.p.id, self.clip, self.key)
        plan = recipes.plan("change-voice", self.p.id, self.clip, {"voice": [ref]}, self.ex)
        self.assertEqual(self.run_plan(plan["plan"])["state"], "failed")

    def test_auto_prefers_pin_and_rechecks_rights(self):
        name = "performers"
        banks.set_active(self.ws, name)
        banks.write_meta(self.ws, name, {**banks.read_meta(self.ws, name), "standing": {"Singer": "a"}})
        folder = Path(banks.folder(self.ws, name))
        clips = [{"id": i, "dur": 7, "quality": n, "audio": str(Path(write_wav(str(folder / (i+".wav")), secs=7, seed=n)).relative_to(self.ws))}
                 for n, i in enumerate(("a", "b"))]
        (folder / "voices.json").write_text(json.dumps({"Singer": clips}))
        other = "bank:" + json.dumps([name, "Singer", "b"])
        banks.set_rights(self.ws, name, ["Singer"], "consent")
        r = self.post("inspect", op="convert_voice/1", source=other, auto_clip=True)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(json.loads(r.json()["source"][5:])[-1], "a")
        self.assertEqual(json.loads(self.post("inspect", op="convert_voice/1", source=other).json()["source"][5:])[-1], "b")
        ref = self.selected(other)
        banks.set_rights(self.ws, name, ["Singer"], "unknown")
        self.assertFalse(recipes.plan("change-voice", self.p.id, self.clip, {"voice": [ref]}, self.ex)["runnable"])

    def test_assistant_routes_the_selected_excerpt_to_the_worker(self):
        from types import SimpleNamespace

        from kakapo.studio.conversation import attachment_tools, attachments, pipeline

        ref = self.selected(self.key)
        workflow = SimpleNamespace(plans=self.ex)
        registry = attachments.Registry(workflow)
        self.addCleanup(registry.close)
        pinned = registry.add(attachments.Selection(name="New voice", project=self.p.id, source=self.key, **ref["selection"]))
        item, = registry.resolve([pinned["id"]])
        chat = SimpleNamespace(studio=SimpleNamespace(workflow=workflow), project=self.project(), message="Make this song use my voice",
                               ctx={"clip": self.clip, "lang": "en"}, t=lambda en, zh: en, attachments={"ref1": item})
        self.assertTrue(attachment_tools.manifest(chat.attachments)[0]["target_voice"])
        plan, *_ = pipeline._compile(chat, [{"op": "convert_voice/1", "voice": "ref1"}])
        self.assertEqual(plan[0]["args"]["voice"]["refs"][0]["audio"], item.digest)
        job = self.run_plan(plan)
        self.assertEqual(job["state"], "done", job)
        self.assertIn(item.digest, self.artifacts.record(job["steps"][0]["artifacts"][0])["inputs"])
