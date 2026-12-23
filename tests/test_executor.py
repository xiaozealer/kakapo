"""The executor (runtime/executor.py) and the bindings (ops/bindings.py), with the stand-in plugins of tests/plugins run
through real worker processes: plans of separate and speak steps on a project, cache hits, failures, cancel, a missing
environment, and the same through HTTP (POST /api/projects/{id}/run, GET /api/jobs/{id})."""
import io
import json
import os
import time
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo.project.artifacts import ArtifactStore
from kakapo.project.store import ProjectStore
from kakapo.runtime import executor as ex_mod
from kakapo.runtime.executor import Executor, PlanError, keyed_item
from kakapo.runtime.pool import Pool
from kakapo.studio import jobs_api
from tests.helpers import WorkspaceCase
from tests.test_pool import install_plugins, make_pool, make_registry

RATE = 16000


def write_wav(path, secs=1.0, channels=2, rate=RATE):
    t = np.arange(int(secs * rate)) / rate
    x = (0.4 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    sf.write(path, np.stack([x] * channels, axis=1) if channels > 1 else x, rate, subtype="PCM_16")
    return path


class ExecutorCase(WorkspaceCase):
    def setUp(self):
        super().setUp()
        install_plugins(self.ws, ("test.split-low", "test.split", ["--level", "0.25"]))
        self.reg = make_registry(self.ws)
        self.pool = make_pool(self.ws, make_room=False)
        self.artifacts = ArtifactStore(self.ws)
        self.store = ProjectStore(self.ws, self.artifacts)
        self.ex = self.executor(self.pool)
        self.p = self.store.create("Interview")
        src = write_wav(os.path.join(self.ws, "interview.wav"))
        self.source_key = self.artifacts.put(src, name="interview.wav")
        _, t = self.store.add_track(self.p.id, "interview", "dialogue")
        _, c = self.store.add_clip(self.p.id, t.id, [self.source_key], name="interview", start_s=1.5)
        self.store.change_clip(self.p.id, c.id, trim={"start_s": 0.2, "end_s": 0.9})
        self.clip = c.id

    def tearDown(self):
        self.pool.stop_all()
        super().tearDown()

    def executor(self, pool, **kw):
        kw.setdefault("budget", lambda: 16.0)
        return Executor(self.ws, self.reg, pool, self.artifacts, self.store, **kw)

    def run_plan(self, plan, ex=None):
        ex = ex or self.ex
        jid = ex.start(self.p.id, plan)
        st = ex.wait(jid, 30)
        self.assertIn(st["state"], ("done", "failed", "cancelled"), st)
        return st

    def project(self):
        return self.store.load(self.p.id)

    def raw(self):
        with open(os.path.join(self.ws, "studio/projects", self.p.id, "project.json")) as f:
            return json.load(f)


class SeparateTest(ExecutorCase):
    def separate(self, **step):
        return self.run_plan([{"op": "separate/1", "clip": self.clip, "args": {}, **step}])

    def stem_clips(self, p):
        return {c.payload["stem"]: c for c in p.clips.values() if c.payload.get("stem")}

    def test_same_named_recordings_have_independent_stems_even_on_cache_hits(self):
        from kakapo.project.mixdown import playing_tracks

        pid = self.p.id
        src = self.project().clip(self.clip)
        args = {"original": "mute", "solo": True}
        self.assertEqual(self.separate(args=args)["state"], "done")
        first = self.stem_clips(self.project())
        old_tracks = {c.track for c in first.values()}
        _, track = self.store.add_track(pid, "speech")
        _, second = self.store.add_clip(pid, track.id, [src.take], name=src.name, start_s=0)
        self.store.change_track(pid, track.id, solo=True)
        job = self.separate(clip=second.id, args=args)
        self.assertEqual(job["state"], "done", job)
        self.assertTrue(job["steps"][0]["cache_hit"])
        project = self.project()
        selected = [c for c in project.clips.values() if c.payload.get("source") == second.id]
        self.assertEqual(len(selected), 2)
        self.assertTrue(old_tracks.isdisjoint(c.track for c in selected))
        self.assertEqual({t.id for t in playing_tracks(project)}, {c.track for c in selected})
        self.assertFalse(any(t.mute and t.solo for t in project.tracks))
        self.assertEqual([project.clip(c.id) for c in first.values()], list(first.values()))
        self.assertEqual(self.separate(clip=second.id, args=args)["state"], "done")
        self.assertEqual(len(self.project().tracks), len(project.tracks))
        self.store.delete_clip(pid, second.id)
        _, third = self.store.add_clip(pid, track.id, [src.take], name=src.name)
        self.assertNotEqual(third.id, second.id)

    def test_a_stem_never_goes_on_the_source_clips_own_track(self):
        """A recording on a track named Music (a chapter's): its music stem gets a track of its own, so the track the
        recording is on does not play the music twice; run again, the stem becomes a new take of that clip."""
        p = self.project()
        src_track = p.clip(self.clip).track
        self.store.change_track(self.p.id, src_track, name="Music")
        self.assertEqual(self.separate()["state"], "done")
        p = self.project()
        stems = self.stem_clips(p)
        self.assertEqual(p.track(stems["music"].track).name, "Music · interview")
        self.assertNotEqual(stems["music"].track, src_track)
        self.assertEqual(p.track(stems["speech"].track).name, "Speech · interview")
        self.assertEqual([c for c in p.track(src_track).clips], [self.clip])  # the recording alone on its track
        self.assertEqual(self.separate(plugin="test.split-low")["state"], "done")
        again = self.project()
        self.assertEqual({k: c.id for k, c in self.stem_clips(again).items()}, {k: c.id for k, c in stems.items()})
        self.assertEqual(len(again.clip(stems["speech"].id).takes), 2)  # the copy's level makes another speech stem
        self.assertEqual(len(again.tracks), len(p.tracks))  # no third music track

    def test_the_steps_choice_is_what_a_plan_uses(self):
        """prefer: what the studio's own step of the operation uses (services.steps.for_op): its default row's plugin,
        ahead of a smaller one, with the usual reason; a plugin the setting names, 'as chosen'."""
        asked = []

        def prefer(op, installed):
            asked.append((op, set(installed)))
            return self.pick

        ex = self.executor(self.pool, prefer=prefer)
        self.pick = (None, "test.split-low")
        plugin, reason, missing = ex.choice({"op": "separate/1", "clip": self.clip}, self.project())
        self.assertEqual((plugin.id, missing), ("test.split-low", None))
        self.assertNotIn("as chosen", reason["en"])
        self.assertEqual(asked[0][0], "separate/1")
        self.assertIn("test.split-low", asked[0][1])
        self.pick = ("test.split-low", None)
        plugin, reason, _ = ex.choice({"op": "separate/1", "clip": self.clip}, self.project())
        self.assertEqual(plugin.id, "test.split-low")
        self.assertTrue(reason["en"].startswith("Using Test Split, as chosen"), reason["en"])  # the copy keeps the name
        self.pick = (None, None)
        self.assertEqual(ex.choice({"op": "separate/1", "clip": self.clip}, self.project())[0].id, "test.split")  # the ranking

    def test_stems_land_aligned_on_their_own_tracks_with_full_records(self):
        st = self.separate()
        self.assertEqual(st["state"], "done", st)
        step = st["steps"][0]
        self.assertEqual(step["state"], "done")
        self.assertFalse(step["cache_hit"])
        self.assertEqual(step["plugin"]["id"], "test.split")  # chosen: it is installed and needs less memory
        self.assertTrue(step["reason"]["en"].startswith("Using Test Split"))
        self.assertIn("Test Split", step["reason"]["zh"])
        self.assertEqual(len(step["clips"]), 2)
        p = self.project()
        stems = self.stem_clips(p)
        self.assertEqual(set(stems), {"speech", "music"})
        times = self.store.times(p)
        for name, c in stems.items():
            track = p.track(c.track)
            self.assertEqual(track.name, f"{name.capitalize()} · interview")
            self.assertEqual(c.name, track.name)
            self.assertEqual(track.kind, {"speech": "dialogue", "music": "music"}[name])
            self.assertEqual(c.trim, {"start_s": 0.2, "end_s": 0.9})
            self.assertEqual(times[c.id], times[self.clip])  # same start, same length: aligned
            rec = self.artifacts.record(c.take)
            self.assertEqual(rec["origin"], "made")
            self.assertEqual(rec["op"], "separate/1")
            self.assertEqual(rec["plugin"], "test.split@1.0.0")
            self.assertEqual(rec["variant"], "cpu")
            self.assertEqual(rec["weights"], "main")
            self.assertEqual(rec["inputs"], [self.source_key])
            self.assertEqual(rec["args"]["audio"], f"artifact:{self.source_key}")
            self.assertNotIn("out", rec["args"])
            self.assertTrue(rec["request_key"].endswith(f"#{name}"))
            self.assertEqual(rec["licence"]["outputs"], "unrestricted")
            self.assertEqual(rec["licence"]["commercial_use"], "yes")
            self.assertIsNotNone(rec["secs"])
            self.assertAlmostEqual(rec["dur"], self.artifacts.record(self.source_key)["dur"], places=6)
        speech, _ = sf.read(str(self.artifacts.path(stems["speech"].take)), dtype="int16")
        source, _ = sf.read(str(self.artifacts.path(self.source_key)), dtype="int16")
        self.assertEqual(speech.shape, source.shape)
        self.assertTrue(np.allclose(speech, (source * 0.5).astype(np.int16), atol=1))

    def test_the_same_plan_again_is_a_cache_hit(self):
        self.separate()
        runs = self.pool.stats(self.reg.get("test.split"))["runs"]
        before = self.raw()
        st = self.separate()
        self.assertEqual(st["state"], "done")
        self.assertTrue(st["steps"][0]["cache_hit"])
        self.assertEqual(self.pool.stats(self.reg.get("test.split"))["runs"], runs)  # no worker run
        after = self.raw()
        self.assertEqual(after["clips"].keys(), before["clips"].keys())
        self.assertEqual({k: c["takes"] for k, c in after["clips"].items()}, {k: c["takes"] for k, c in before["clips"].items()})
        self.assertEqual(sorted(st["steps"][0]["clips"]), sorted(self.stem_clips(self.project())[s].id for s in ("speech", "music")))

    def test_a_cache_hit_after_a_restart_starts_no_worker(self):
        self.separate()
        self.pool.stop_all()
        pool = make_pool(self.ws, make_room=False)
        try:
            st = self.run_plan([{"op": "separate", "clip": self.clip}], ex=self.executor(pool))
            self.assertTrue(st["steps"][0]["cache_hit"])
            self.assertEqual(pool.clients, {})
        finally:
            pool.stop_all()

    def test_another_plugin_makes_other_artifacts_in_the_same_layout(self):
        self.separate()
        first = self.stem_clips(self.project())
        first_takes = {s: list(c.takes) for s, c in first.items()}
        st = self.separate(plugin="test.split-low")
        self.assertEqual(st["state"], "done", st)
        self.assertEqual(st["steps"][0]["plugin"]["id"], "test.split-low")
        self.assertEqual(st["steps"][0]["reason"]["en"], "Using Test Split, as the plan asks.")  # the copy keeps the name
        p = self.project()
        again = self.stem_clips(p)
        self.assertEqual({s: c.id for s, c in again.items()}, {s: c.id for s, c in first.items()})
        self.assertEqual(len(p.tracks), 3)
        speech = again["speech"]
        self.assertEqual(len(speech.takes), 2)
        self.assertNotEqual(speech.take, first_takes["speech"][0])
        self.assertEqual(self.artifacts.record(speech.take)["plugin"], "test.split-low@1.0.0")
        times = self.store.times(p)
        self.assertEqual(times[speech.id], times[self.clip])

    def test_a_failed_item_marks_its_clips_and_the_job_goes_on(self):
        self.separate()
        os.environ["TEST_SPLIT_FAIL"] = "1"
        try:
            self.pool.stop_all()
            st = self.run_plan([{"op": "separate/1", "clip": self.clip, "plugin": "test.split-low"},
                                {"op": "speak/1", "args": {"text": "still made", "lang": "en"}}])
        finally:
            os.environ.pop("TEST_SPLIT_FAIL")
        self.assertEqual(st["state"], "failed")
        self.assertEqual(st["steps"][0]["state"], "failed")
        self.assertEqual(st["steps"][0]["error"], "The test model could not separate this recording.")
        self.assertEqual(st["steps"][0]["failed_items"], 1)
        self.assertEqual(st["steps"][1]["state"], "done")
        raw = self.raw()
        for cid in st["steps"][0]["clips"]:
            self.assertEqual(raw["clips"][cid]["status"], "failed")
            self.assertEqual(raw["clips"][cid]["error"], "The test model could not separate this recording.")
        self.assertEqual(raw["clips"][self.clip]["status"], "ok")  # the source is untouched


class SpeakTest(ExecutorCase):
    def test_a_take_is_added_to_its_clip(self):
        st = self.run_plan([{"op": "speak/1", "clip": self.clip,
                             "args": {"text": "hello there", "lang": "en", "direction": {"strength": 0.5, "style_text": "tired"}}}])
        self.assertEqual(st["state"], "done", st)
        self.assertEqual(st["steps"][0]["clips"], [self.clip])
        c = self.project().clip(self.clip)
        self.assertEqual(len(c.takes), 2)
        self.assertEqual(c.chosen, 1)
        self.assertEqual(c.status, "ok")
        rec = self.artifacts.record(c.take)
        self.assertEqual(rec["plugin"], "test.tone@1.0.0")
        self.assertEqual(rec["lowering"]["applied"], ["strength"])
        self.assertEqual(rec["lowering"]["dropped"], ["style_text"])
        self.assertAlmostEqual(rec["dur"], 0.2 + 0.05 * len("hello there"), places=2)
        self.assertEqual(rec["args"]["text"], "hello there")

    def test_voice_references_by_key_and_by_path(self):
        ref = write_wav(os.path.join(self.ws, "ref.wav"), secs=0.5, channels=1)
        st = self.run_plan([{"op": "speak", "args": {"text": "hi", "lang": "en", "voice": {"refs": [
            {"audio": self.source_key, "text": "a"}, {"audio": ref, "text": "b"}]}}}])
        self.assertEqual(st["state"], "done", st)
        cid = st["steps"][0]["clips"][0]
        rec = self.artifacts.record(self.project().clip(cid).take)
        self.assertEqual(len(rec["inputs"]), 2)
        self.assertEqual(rec["inputs"][0], self.source_key)
        self.assertEqual(self.artifacts.record(rec["inputs"][1])["origin"], "imported")  # the file, kept as an artifact
        self.assertEqual([r["audio"] for r in rec["args"]["voice"]["refs"]], [f"artifact:{k}" for k in rec["inputs"]])

    def test_a_voice_reference_is_a_recording_inside_the_workspace(self):
        """A plan arrives over HTTP: a path elsewhere would copy any file of this computer into the studio."""
        import tempfile

        with tempfile.TemporaryDirectory() as elsewhere:
            outside = write_wav(os.path.join(elsewhere, "ref.wav"), secs=0.5, channels=1)
            notes = os.path.join(self.ws, "notes.txt")
            with open(notes, "w") as f:
                f.write("not a recording")
            link = os.path.join(self.ws, "link.wav")
            os.symlink(outside, link)
            before = len(list(self.artifacts.root.rglob("*.json")))
            for ref, words in ((outside, "outside the workspace"), ("file://" + outside, "outside the workspace"),
                               (link, "outside the workspace"), ("/etc/hosts", "outside the workspace"),
                               (notes, "not a recording this can read")):
                with self.assertRaises(PlanError) as cm:
                    self.ex.start(self.p.id, [{"op": "speak/1", "args": {"text": "x", "lang": "en", "voice": {"refs": [ref]}}}])
                self.assertIn(words, cm.exception.message)
            self.assertEqual(len(list(self.artifacts.root.rglob("*.json"))), before)  # nothing was copied in

    def test_a_new_clip_on_a_named_or_new_track(self):
        st = self.run_plan([{"op": "speak/1", "args": {"text": "one", "lang": "en", "start_s": 4.0}},
                            {"op": "speak/1", "args": {"text": "two", "lang": "zh", "track": "Voices", "start_s": 2.0}}])
        self.assertEqual(st["state"], "done", st)
        p = self.project()
        one = p.clip(st["steps"][0]["clips"][0])
        two = p.clip(st["steps"][1]["clips"][0])
        self.assertEqual(p.track(one.track).kind, "dialogue")
        self.assertNotEqual(one.track, self.project().clip(self.clip).track)
        self.assertEqual(p.track(two.track).name, "Voices")
        times = self.store.times(p)
        self.assertEqual(times[one.id][0], 4.0)
        self.assertEqual(times[two.id][0], 2.0)
        self.assertEqual(one.payload["text"], "one")

    def test_a_failing_item_marks_its_clip_failed(self):
        st = self.run_plan([{"op": "speak/1", "clip": self.clip, "args": {"text": "fail now", "lang": "en"}}])
        self.assertEqual(st["state"], "failed")
        self.assertEqual(st["steps"][0]["error"], "The test model could not say this.")
        raw = self.raw()["clips"][self.clip]
        self.assertEqual(raw["status"], "failed")
        self.assertEqual(raw["error"], "The test model could not say this.")
        self.assertEqual(len(raw["takes"]), 1)  # the take it had stays
        st = self.run_plan([{"op": "speak/1", "clip": self.clip, "args": {"text": "works now", "lang": "en"}}])
        raw = self.raw()["clips"][self.clip]
        self.assertEqual(raw["status"], "ok")
        self.assertNotIn("error", raw)

    def test_cancel_during_first_setup_does_not_wait_for_someone_elses_gpu_job(self):
        with self.pool.gpu:
            jid = self.ex.start(self.p.id, [{"op": "speak/1", "args": {"text": "still waiting", "lang": "en"}}])
            for _ in range(500):
                if self.pool.clients:
                    break
                time.sleep(.01)
            self.assertTrue(self.pool.clients)
            self.ex.cancel(jid)
            self.assertEqual(self.ex.wait(jid, 2)["state"], "cancelled")
            self.assertFalse(any(client.loaded for client in self.pool.clients.values()))

    def test_plan_waiting_for_a_shared_worker_cannot_borrow_progress_or_cancel_its_owner(self):
        from concurrent.futures import ThreadPoolExecutor

        from tests.test_pool import speak_item

        plugin = self.reg.get("test.tone")
        self.pool.settings(plugin)  # The job can plan immediately and wait in the worker queue.
        with ThreadPoolExecutor(max_workers=1) as bg:
            other = bg.submit(self.pool.run, plugin, "speak/1", [speak_item(self.ws, "slow narration")], job="narration")
            for _ in range(500):
                if (self.pool.progress(plugin) or {}).get("frac", 0) > 0:
                    break
                time.sleep(.01)
            self.assertEqual(self.pool.progress(plugin)["job"], "narration")
            jid = self.ex.start(self.p.id, [{"op": "speak/1", "args": {"text": "this should wait", "lang": "en"}}])
            for _ in range(300):
                if len(self.pool.runs(plugin)) == 2:
                    break
                time.sleep(.005)
            self.assertEqual(len(self.pool.runs(plugin)), 2)
            step = self.ex.status(jid)["steps"][0]
            self.assertEqual((step["stage"], step["frac"]), ("running", 0))
            self.ex.cancel(jid)
            self.assertEqual(self.ex.wait(jid, 5)["state"], "cancelled")
            self.assertTrue(other.result(timeout=10)["items"][0]["ok"])
            self.assertEqual(self.pool.stats(plugin)["runs"], 1)

    def test_cancel_in_mid_step_keeps_earlier_steps(self):
        jid = self.ex.start(self.p.id, [{"op": "speak/1", "args": {"text": "first", "lang": "en"}},
                                        {"op": "speak/1", "clip": self.clip, "args": {"text": "slow and long", "lang": "en"}},
                                        {"op": "speak/1", "args": {"text": "never", "lang": "en"}}])
        for _ in range(500):
            st = self.ex.status(jid)
            if st["current"] == 1 and st["steps"][1]["frac"] > 0:
                break
            time.sleep(0.02)
        self.assertEqual(st["steps"][1]["stage"], "speaking")
        self.ex.cancel(jid)
        st = self.ex.wait(jid, 15)
        self.assertEqual(st["state"], "cancelled")
        self.assertEqual([s["state"] for s in st["steps"]], ["done", "cancelled", "cancelled"])
        p = self.project()
        self.assertIn(st["steps"][0]["clips"][0], p.clips)
        self.assertEqual(len(p.clip(self.clip).takes), 1)
        self.assertEqual(len(p.clips), 2)

    def test_a_queued_job_can_be_cancelled_and_jobs_run_in_order(self):
        a = self.ex.start(self.p.id, [{"op": "speak/1", "args": {"text": "slow one", "lang": "en"}}])
        b = self.ex.start(self.p.id, [{"op": "speak/1", "args": {"text": "b", "lang": "en"}}])
        c = self.ex.start(self.p.id, [{"op": "speak/1", "args": {"text": "c", "lang": "en"}}])
        self.assertEqual(self.ex.status(b)["state"], "queued")
        self.assertEqual(self.ex.cancel(b)["state"], "cancelled")
        sc = self.ex.wait(c, 30)
        sa = self.ex.status(a)
        self.assertEqual(sa["state"], "done")
        self.assertEqual(sc["state"], "done")
        self.assertLessEqual(sa["finished"], sc["started"])

    def test_a_working_environment_alone_does_not_make_a_model_ready(self):
        from kakapo.runtime import setup, weights

        file = Path(self.ws) / "work/plugins/test.tone/plugin.toml"
        file.write_text(file.read_text().replace('source = "script"', 'source = "huggingface"\nrepo = "test/tone"'))
        self.reg = make_registry(self.ws)
        ex = self.executor(self.pool)
        plugin = self.reg.get("test.tone")
        self.assertNotIn(plugin.id, ex.ready())
        folder = Path(setup.weights_paths(plugin, self.ws)["main"])
        folder.mkdir(parents=True)
        (folder / "weights.bin").write_bytes(b"weights")
        weights.mark(folder, plugin.variant.weights[0])
        self.assertIn(plugin.id, ex.ready())

    def test_a_plugin_whose_environment_is_missing(self):
        pool = Pool(workspace=self.ws, make_room=False)
        try:
            st = self.run_plan([{"op": "speak/1", "plugin": "test.tone", "args": {"text": "hi", "lang": "en"}}], ex=self.executor(pool))
        finally:
            pool.stop_all()
        self.assertEqual(st["state"], "failed")
        self.assertEqual(st["steps"][0]["error"], "The environment of Test Tone is not set up yet.")

    def test_naming_a_plugin_does_not_get_around_the_licence_setting(self):
        step = {"op": "speak/1", "plugin": "test.tone", "args": {"text": "hi", "lang": "en"}}
        plugin, _, missing = self.executor(self.pool, policy="commercial-safe").choice(step, self.project())
        self.assertIsNone(plugin)  # test.tone's licence is not verified
        self.assertEqual(missing["en"], "Test Tone is excluded by the commercial-safe licence setting.")
        st = self.run_plan([step], ex=self.executor(self.pool, policy="commercial-safe"))
        self.assertEqual(st["steps"][0]["state"], "failed")
        self.assertEqual(st["steps"][0]["error"], "Test Tone is excluded by the commercial-safe licence setting.")
        self.assertIsNotNone(self.ex.choice(step, self.project())[0])  # personal: allowed

    def test_a_licence_an_older_manifest_said_must_be_accepted_does_not_stop_its_model(self):
        from pathlib import Path

        toml = Path(self.ws) / "work" / "plugins" / "test.tone" / "plugin.toml"
        text = toml.read_text()
        toml.write_text(text.replace("acceptance = false", "acceptance = true") if "acceptance = false" in text
                        else text.replace("\n[licence]", "\n[licence]\nacceptance = true", 1))
        self.reg = make_registry(self.ws)
        for step in ({"op": "speak/1", "plugin": "test.tone", "args": {"text": "hi", "lang": "en"}},  # named
                     {"op": "speak/1", "args": {"text": "hi", "lang": "en"}}):  # or chosen by the studio
            plugin, _, missing = self.executor(self.pool).choice(step, self.project())
            self.assertEqual((plugin.id, missing), ("test.tone", None))  # the licence is shown, never asked to be accepted

    def test_nothing_can_be_chosen(self):
        st = self.run_plan([{"op": "speak/1", "args": {"text": "hi", "lang": "fr"}}])
        self.assertEqual(st["steps"][0]["state"], "failed")
        self.assertIn("No model here works in French; the ones here take", st["steps"][0]["error"])
        self.assertIn("这里没有模型支持法语", st["steps"][0]["reason"]["zh"])

    def test_malformed_step_fields_are_plan_errors(self):
        for field, value in (("args", []), ("plugin", {}), ("clip", [])):
            with self.subTest(field=field), self.assertRaises(PlanError) as cm:
                self.ex.check(self.p.id, [{"op": "speak/1", "args": {"text": "Hi"}, field: value}])
            self.assertEqual(cm.exception.status, 400)

    def test_plans_refused_before_they_start(self):
        for plan, words in (([{"op": "dance/1"}], "no operation called dance/1"),
                            ([{"op": "speak/1", "args": {}}], "Give the text to say."),
                            ([{"op": "separate/1"}], "Choose the clip to separate."),
                            ([{"op": "speak/1", "plugin": "test.split", "args": {"text": "x"}}], "no plugin test.split"),
                            ([{"op": "speak/1", "args": {"text": "x", "voice": {"refs": ["/nowhere.wav"]}}}], "not a file")):
            with self.assertRaises(PlanError) as cm:
                self.ex.start(self.p.id, plan)
            self.assertIn(words, cm.exception.message)
        with self.assertRaises(PlanError) as cm:
            self.ex.start("p-nothere", [{"op": "speak/1", "args": {"text": "x"}}])
        self.assertEqual(cm.exception.status, 404)


class KeyTest(ExecutorCase):
    def test_request_key_ignores_output_paths_and_names_inputs_by_key(self):
        item = {"key": "x", "audio": "/tmp/a/in.wav", "stems": ["speech"], "out": {"speech": "/tmp/a/speech.wav"}}
        keyed = keyed_item(item, {"/tmp/a/in.wav": "k" * 64}, {"speech": "/tmp/a/speech.wav"})
        self.assertEqual(keyed, {"audio": "artifact:" + "k" * 64, "stems": ["speech"]})
        other = keyed_item({**item, "audio": "/tmp/b/in.wav", "out": {"speech": "/tmp/b/speech.wav"}},
                           {"/tmp/b/in.wav": "k" * 64}, {"speech": "/tmp/b/speech.wav"})
        plugin = self.reg.get("test.split")
        self.assertEqual(ex_mod.request_key("separate/1", plugin, {"level": 0.5}, keyed), ex_mod.request_key("separate/1", plugin, {"level": 0.5}, other))
        self.assertNotEqual(ex_mod.request_key("separate/1", plugin, {"level": 0.5}, keyed), ex_mod.request_key("separate/1", plugin, {"level": 0.25}, keyed))


class HttpTest(ExecutorCase):
    def test_run_and_follow_a_job_over_http(self):
        app = FastAPI()
        pool = make_pool(self.ws, make_room=False)
        executor = jobs_api.mount(app, self.ws, pool=pool)  # the registry the studio builds: bundled and installed plugins
        try:
            http = TestClient(app)
            pid = http.post("/api/projects", json={"name": "Over HTTP"}).json()["id"]
            buf = io.BytesIO()
            sf.write(buf, np.zeros((RATE, 2), dtype=np.float32) + 0.1, RATE, format="WAV", subtype="PCM_16")
            r = http.post(f"/api/projects/{pid}/import", files={"file": ("talk.wav", buf.getvalue(), "audio/wav")}, data={"start_s": "0.5"})
            self.assertEqual(r.status_code, 200, r.text)
            cid = r.json()["clip"]["id"]
            r = http.post(f"/api/projects/{pid}/run", json={"plan": [{"op": "separate/1", "clip": cid, "args": {"stems": ["speech", "music"]}}]})
            self.assertEqual(r.status_code, 200, r.text)
            jid = r.json()["job"]
            for _ in range(500):
                st = http.get(f"/api/jobs/{jid}").json()
                if st["state"] not in ("queued", "running"):
                    break
                time.sleep(0.02)
            self.assertEqual(st["state"], "done", st)
            self.assertEqual(st["steps"][0]["plugin"]["id"], "test.split")
            self.assertEqual(set(st), {"id", "project", "state", "error", "created", "started", "finished", "frac", "current", "steps", "progress"})
            view = http.get(f"/api/projects/{pid}").json()
            stems = [c for c in view["clips"].values() if c["payload"].get("stem")]
            self.assertEqual(len(stems), 2)
            self.assertTrue(all(c["start_s"] == 0.5 for c in stems))
            self.assertEqual(http.post(f"/api/jobs/{jid}/cancel").json()["state"], "done")
            self.assertEqual(http.get("/api/jobs/j-none").status_code, 404)
            self.assertEqual(http.post("/api/jobs/j-none/cancel").status_code, 404)
            r = http.post(f"/api/projects/{pid}/run", json={"plan": [{"op": "dance/1"}]})
            self.assertEqual(r.status_code, 400)
            self.assertIn("no operation called dance/1", r.json()["detail"])
            self.assertEqual(executor.store.load(pid).name, "Over HTTP")
        finally:
            pool.stop_all()


class LicenceOfWhatWasMadeTest(unittest.TestCase):
    """What the executor records about a model's licence is what the licence check reads (runtime/policy.py)."""

    def test_a_made_record_is_read_by_the_licence_check(self):
        from kakapo.runtime import policy

        record = {"origin": "made", "plugin": "test.tone@1.0.0",
                  "licence": {"name": "Tone", "outputs": "non-commercial", "commercial_use": "no", "weights": "x", "verified": True,
                              "hosted_service": "no", "conditions": [], "acceptance": False}}
        shim = policy.licence_of(record)
        self.assertEqual((shim.id, shim.name, shim.licence.commercial_use), ("test.tone", "Tone", "no"))
        self.assertIsNotNone(policy.check_artifact(record, "commercial-safe"))
        self.assertIsNone(policy.check_artifact(record, "personal"))
