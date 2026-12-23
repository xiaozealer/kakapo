"""Every row of the projects API (CONTRACTS.md section 5) through FastAPI's test client, in a temporary workspace."""
import importlib.util
import io
import os
import shutil
import subprocess
import unittest

import numpy as np
import soundfile as sf

from tests.helpers import WorkspaceCase, speech_engine

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
SR = 44100


def wav_bytes(secs=1.0, sr=SR, ch=1, freq=440.0, amp=0.25):
    t = np.arange(int(round(secs * sr))) / sr
    x = (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    buf = io.BytesIO()
    sf.write(buf, np.repeat(x[:, None], ch, axis=1), sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class ProjectsApiTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from kakapo.studio import projects_api

        self.api = projects_api
        self.calls = []
        app = FastAPI()
        app.include_router(projects_api.make_router(self.ws))
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        super().tearDown()

    def ok(self, r, status=200):
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def err(self, r, status):
        self.assertEqual(r.status_code, status, r.text)
        detail = r.json()["detail"]
        self.assertIsInstance(detail, str)
        self.assertTrue(detail.endswith("."), detail)
        return detail

    def new(self, name="Interview clean-up", **kw):
        return self.ok(self.client.post("/api/projects", json={"name": name, **kw}))

    def upload(self, pid, data, name="a.wav", **form):
        return self.client.post(f"/api/projects/{pid}/import", files={"file": (name, data)}, data={k: str(v) for k, v in form.items()})

    # ---------------- projects
    def test_projects_crud(self):
        self.assertEqual(self.ok(self.client.get("/api/projects")), [])
        p = self.new()
        self.assertEqual((p["schema"], p["name"], p["kind"], p["sample_rate"], p["channels"]), (1, "Interview clean-up", "general", 44100, 2))
        self.assertEqual((p["tracks"], p["clips"], p["duration_s"], p["reference"]), ([], {}, 0.0, None))
        b = self.new("Other", kind="audiobook")
        self.assertEqual(b["kind"], "audiobook")
        listed = self.ok(self.client.get("/api/projects"))
        self.assertEqual({x["id"] for x in listed}, {p["id"], b["id"]})
        self.assertEqual(set(listed[0]), {"id", "name", "kind", "updated", "duration_s"})
        got = self.ok(self.client.get(f"/api/projects/{p['id']}"))
        self.assertEqual(got["id"], p["id"])
        ch = self.ok(self.client.patch(f"/api/projects/{p['id']}", json={"name": "New", "sample_rate": 48000, "channels": 1}))
        self.assertEqual((ch["name"], ch["sample_rate"], ch["channels"]), ("New", 48000, 1))
        self.assertEqual(self.ok(self.client.delete(f"/api/projects/{p['id']}")), {"ok": True})
        self.err(self.client.get(f"/api/projects/{p['id']}"), 404)
        self.err(self.client.delete(f"/api/projects/{p['id']}"), 404)

    def test_project_errors_are_plain_sentences(self):
        self.err(self.client.post("/api/projects", json={}), 400)
        self.err(self.client.post("/api/projects", content=b"not json", headers={"content-type": "application/json"}), 400)
        self.err(self.client.post("/api/projects", json=[1]), 400)
        p = self.new()
        self.err(self.client.patch(f"/api/projects/{p['id']}", json={"channels": 6}), 400)
        self.err(self.client.patch(f"/api/projects/{p['id']}", json={"sample_rate": "fast"}), 400)
        self.err(self.client.get("/api/projects/p-nothere"), 404)
        self.err(self.client.get("/api/projects/..etc"), 404)

    # ---------------- tracks
    def test_tracks(self):
        pid = self.new()["id"]
        t = self.ok(self.client.post(f"/api/projects/{pid}/tracks", json={"name": "Speech", "kind": "dialogue"}))
        self.assertEqual((t["id"], t["layout"], t["gain_db"], t["mute"], t["solo"], t["clips"]), ("t1", "anchored", 0.0, False, False, []))
        f = self.ok(self.client.post(f"/api/projects/{pid}/tracks", json={"name": "Flow", "kind": "music", "layout": "flow"}))
        self.assertEqual(f["layout"], "flow")
        t = self.ok(self.client.patch(f"/api/projects/{pid}/tracks/t1", json={"name": "Voice", "gain_db": -3.5, "mute": True, "solo": True}))
        self.assertEqual((t["name"], t["gain_db"], t["mute"], t["solo"]), ("Voice", -3.5, True, False))
        self.err(self.client.post(f"/api/projects/{pid}/tracks", json={"name": "X", "kind": "lasers"}), 400)
        self.err(self.client.patch(f"/api/projects/{pid}/tracks/t9", json={"name": "X"}), 404)
        self.assertEqual(self.ok(self.client.delete(f"/api/projects/{pid}/tracks/t1")), {"ok": True})
        self.err(self.client.delete(f"/api/projects/{pid}/tracks/t1"), 404)
        self.assertEqual([x["id"] for x in self.ok(self.client.get(f"/api/projects/{pid}"))["tracks"]], ["t2"])

    # ---------------- import, clips, artifacts
    def test_number_imports_and_split_waveforms_without_renaming_previous_clips(self):
        pid = self.new()["id"]
        base = f"/api/projects/{pid}"
        for name in ("Song.wav", "song.wav", "Song.wav"):
            self.ok(self.upload(pid, wav_bytes(1), name))
        names = ["Song", "song (2)", "Song (3)"]
        another = self.ok(self.client.post(base + "/tracks", json={"name": "Song"}))
        self.assertEqual(another["name"], "Song (4)")
        original = self.ok(self.client.get(base + "?all=1"))
        self.assertEqual([t["name"] for t in original["tracks"]], names + ["Song (4)"])
        self.assertEqual([c["name"] for c in original["clips"].values()], names)
        self.ok(self.client.post(base + "/audio/split", json=dict(clips=["c1"], at=.4, revision=original["edit_revision"])))
        after = self.ok(self.client.get(base))
        self.assertEqual(after["clips"]["c4"]["name"], "Song (4)")
        self.assertEqual(after["clips"]["c1"]["name"], "Song")

    def test_solo_separated_tracks_repairs_overlaid_songs_and_undo_restores_snapshot(self):
        from kakapo.project import mixdown
        from kakapo.project.store import ProjectStore

        store = ProjectStore(self.ws)
        pid = self.new()["id"]
        base = f"/api/projects/{pid}"
        for name in ("First", "Second"):
            self.ok(self.upload(pid, wav_bytes(1), name + ".wav"))
        project = store.load(pid)
        for stem in ("speech", "music"):
            _, t = store.add_track(pid, stem)
            store.change_track(pid, t.id, gain_db=-3, mute=stem == "music", solo=stem == "speech")
            for source in project.clips.values():
                store.add_clip(pid, t.id, source.takes, name=source.name + " " + stem,
                               payload={"stem": stem, "source": source.id}, start_s=0)
        before = store.load(pid)
        def edit(action, **args):
            view = self.ok(self.client.get(base + "?all=1"))
            return self.ok(self.client.post(base + "/audio/" + action, json=dict(revision=view["edit_revision"], **args)))
        changed = edit("solo-stems", clips=["c2"])
        after = store.load(pid)
        self.assertEqual(store.times(before), store.times(after))
        self.assertEqual([t.name for t in mixdown.playing_tracks(after)], ["Speech · Second", "Music · Second"])
        for t in mixdown.playing_tracks(after):
            self.assertEqual(len(t.clips), 1)
            self.assertEqual(t.gain_db, -3)
            c = after.clip(t.clips[0])
            self.assertEqual(c.payload["source"], "c2")
            self.assertEqual(c.takes, before.clip(c.id).takes)
        edit("undo", token=changed["undo"])
        restored = store.load(pid)
        self.assertEqual((restored.tracks, restored.clips), (before.tracks, before.clips))
        edit("solo-stems", clips=["c3"])
        self.assertEqual([t.name for t in mixdown.playing_tracks(store.load(pid))], ["Speech · First", "Music · First"])

    def test_split_rejoin_and_undo_with_a_trim_and_a_fade(self):
        pid = self.new()["id"]
        base = f"/api/projects/{pid}"
        self.ok(self.upload(pid, wav_bytes(2), start_s=3))
        self.ok(self.client.patch(base + "/clips/c1", json={"trim": {"start_s": .2, "end_s": 1.8, "fade_out_s": .2}, "pan": -.25, "gain_db": -3}))

        def view():
            return self.ok(self.client.get(base + "?all=1"))

        original = view()
        data = dict(clips=["c1"], revision=original["edit_revision"])
        for at in (3, 4.5, 5, None, True):
            self.err(self.client.post(base + "/audio/split", json=dict(data, at=at)), 400)
        split = self.ok(self.client.post(base + "/audio/split", json=dict(data, at=3.7)))
        self.err(self.client.post(base + "/audio/split", json=dict(data, at=3.7)), 409)
        left, right = view()["clips"].values()
        self.assertEqual((left["dur_s"], right["start_s"], right["dur_s"]), (.7, 3.7, .9))
        self.assertNotIn("fade_out_s", left["trim"])
        self.assertEqual(right["trim"]["fade_out_s"], .2)
        self.assertEqual(left["takes"], right["takes"])
        self.assertEqual(right["pan"], -.25)
        merge = self.ok(self.client.post(base + "/audio/merge", json=dict(clips=["c2", "c1"], revision=split["revision"])))
        self.assertEqual(view()["clips"], original["clips"])
        self.ok(self.client.post(base + "/audio/undo", json=dict(token=merge["undo"], revision=merge["revision"])))
        self.assertEqual(view()["clips"], {"c1": left, "c2": right})

    def test_remove_take_preserves_shared_recordings_transcripts_and_undo(self):
        from kakapo.project.store import ProjectStore

        store = ProjectStore(self.ws)
        pid = self.new()["id"]
        base = f"/api/projects/{pid}"
        _, track = store.add_track(pid, "Voice", layout="flow")
        a, b, c = [store.artifacts.put_bytes(wav_bytes(freq=n), "wav") for n in (301, 302, 303)]
        _, clip = store.add_clip(pid, track.id, [a, b, c])
        _, shared = store.add_clip(pid, track.id, [b])
        store.choose_take(pid, clip.id, 1)
        for key in (a, b, c):
            store.save_transcript(pid, clip.id, key, {"text": key[:4]})
        before = store.load(pid).clip(clip.id).to_dict()

        def edit(key, rev):
            return self.client.post(base + "/audio/remove-take", json=dict(clips=[clip.id], take=key, revision=rev))

        for key, kept, active in [(a, [b, c], b), (b, [a, c], a), (c, [a, b], b)]:
            rev = self.ok(self.client.get(base + "?all=1"))["edit_revision"]
            response = self.ok(edit(key, rev))
            project = store.load(pid)
            changed = project.clip(clip.id)
            self.assertEqual((changed.takes, changed.take), (kept, active))
            self.assertEqual(changed.checks["transcript"]["take"], active)
            self.assertNotIn(key, changed.checks["transcript_history"])
            self.assertEqual(project.clip(shared.id).take, b)
            self.assertTrue(store.recording_path(key).is_file())
            self.err(edit(active, rev), 409)
            self.ok(self.client.post(base + "/audio/undo", json=dict(revision=response["revision"], token=response["undo"])))
            self.assertEqual(store.load(pid).clip(clip.id).to_dict(), before)

    def test_remove_take_protects_last_take_locks_and_unplayable_alternatives(self):
        from kakapo.project.store import LOCKED, ProjectStore

        store = ProjectStore(self.ws)
        pid = self.new()["id"]
        base = f"/api/projects/{pid}"
        _, track = store.add_track(pid, "Voice")
        a, b, c = [store.artifacts.put_bytes(wav_bytes(secs=n), "wav") for n in (1, .25, 2)]
        _, clip = store.add_clip(pid, track.id, [a])
        store.trim_clip(pid, clip.id, start_s=.5)

        def edit(key):
            rev = self.ok(self.client.get(base + "?all=1"))["edit_revision"]
            return self.client.post(base + "/audio/remove-take", json=dict(clips=[clip.id], take=key, revision=rev))

        self.err(edit(a), 400)
        store.add_take(pid, clip.id, b, choose=False)
        self.err(edit(a), 400)
        self.err(edit(c), 400)
        store.add_take(pid, clip.id, c, choose=False)
        self.ok(edit(a))
        p = store.load(pid)
        self.assertEqual(p.clip(clip.id).take, c)
        self.assertEqual(p.clip(clip.id).trim["start_s"], .5)
        p.track(track.id).extra[LOCKED] = "Locked."
        store.save(p)
        self.err(edit(b), 400)
        self.assertEqual(store.load(pid).clip(clip.id).takes, [b, c])

    def test_merge_only_selected_clips_keeps_mix_timing_and_track_controls(self):
        from kakapo.project import mixdown
        from kakapo.project.store import ProjectStore

        pid = self.new()["id"]
        store = ProjectStore(self.ws)
        base = f"/api/projects/{pid}"
        for n, at in enumerate((.2, .6, 2.4, 1.8)):
            self.ok(self.upload(pid, wav_bytes(freq=300 + n * 40), start_s=at, **({"track": "t1"} if n else {})))
        self.ok(self.upload(pid, wav_bytes(freq=100)))
        store.change_track(pid, "t1", gain_db=-4)
        store.change_clip(pid, "c2", gain_db=3, pan=.4, trim={"start_s": .1, "fade_out_s": .1})
        before = store.load(pid)
        mixed = mixdown.mix(before, store.artifacts).audio
        rev = self.ok(self.client.get(base + "?all=1"))["edit_revision"]
        for ids in [["c1", "c5"], ["c1"], ["c1", "c1"]]:
            self.err(self.client.post(base + "/audio/merge", json=dict(clips=ids, revision=rev)), 400)
        merged = self.ok(self.client.post(base + "/audio/merge", json=dict(clips=["c3", "c2", "c1"], revision=rev)))
        p = store.load(pid)
        self.assertEqual(set(p.clips), {"c1", "c4", "c5"})
        self.assertEqual(p.clip("c1").track, "t1")
        self.assertEqual(store.artifacts.record(p.clip("c1").take)["inputs"], [before.clip(k).take for k in ("c1", "c2", "c3")])
        np.testing.assert_allclose(mixed, mixdown.mix(p, store.artifacts).audio, atol=2e-6)
        store.rename(pid, "Changed elsewhere")
        self.err(self.client.post(base + "/audio/undo", json=dict(token=merged["undo"], revision=merged["revision"])), 409)

    def test_import_wav_makes_a_track_and_a_clip(self):
        pid = self.new()["id"]
        data = wav_bytes(1.5, sr=22050, ch=2)
        r = self.ok(self.upload(pid, data, "interview.wav"))
        clip, art = r["clip"], r["artifact"]
        self.assertEqual((clip["id"], clip["track"], clip["name"], clip["kind"], clip["status"]), ("c1", "t1", "interview", "audio", "ok"))
        self.assertEqual((clip["start_s"], clip["dur_s"]), (0.0, 1.5))
        self.assertEqual((art["sample_rate"], art["channels"], art["origin"], art["name"], art["ext"]), (22050, 2, "imported", "interview.wav", "wav"))
        self.assertEqual(clip["takes"], [art["key"]])
        p = self.ok(self.client.get(f"/api/projects/{pid}"))
        self.assertEqual(p["tracks"][0]["name"], "interview")
        self.assertEqual(p["duration_s"], 1.5)
        # the same bytes again: the same artifact, a second track
        r2 = self.ok(self.upload(pid, data, "again.wav"))
        self.assertEqual(r2["artifact"]["key"], art["key"])
        self.assertEqual(r2["clip"]["track"], "t2")
        # onto a named track, at a time
        r3 = self.ok(self.upload(pid, wav_bytes(0.5, freq=880), "b.wav", track="t1", start_s=4))
        self.assertEqual((r3["clip"]["track"], r3["clip"]["start_s"]), ("t1", 4.0))
        self.assertEqual(self.ok(self.client.get(f"/api/projects/{pid}"))["duration_s"], 4.5)

    def test_invalid_import_time_does_not_leave_an_empty_track(self):
        pid = self.new()["id"]
        for start in (-1, "nan"):
            self.err(self.upload(pid, wav_bytes(), start_s=start), 400)
        self.assertEqual(self.ok(self.client.get(f"/api/projects/{pid}"))["tracks"], [])

    def test_import_errors(self):
        pid = self.new()["id"]
        self.err(self.client.post(f"/api/projects/{pid}/import"), 400)
        self.err(self.upload(pid, b"", "empty.wav"), 400)
        self.err(self.upload(pid, wav_bytes(), "a.wav", track="t7"), 404)
        self.err(self.upload(pid, wav_bytes(), "a.wav", start_s="soon"), 400)
        self.err(self.upload("p-none00", wav_bytes(), "a.wav"), 404)
        if HAVE_FFMPEG:
            self.err(self.upload(pid, b"this is not audio at all" * 50, "notes.txt"), 400)

    @unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
    def test_import_mp3_is_converted_to_wav_at_its_own_rate(self):
        pid = self.new()["id"]
        src = os.path.join(self.ws, "in.wav")
        with open(src, "wb") as f:
            f.write(wav_bytes(1.0, sr=32000, ch=1))
        mp3 = os.path.join(self.ws, "in.mp3")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", src, "-b:a", "64k", mp3], check=True)
        with open(mp3, "rb") as f:
            r = self.ok(self.upload(pid, f.read(), "song.mp3"))
        art = r["artifact"]
        self.assertEqual((art["ext"], art["sample_rate"], art["channels"], art["name"]), ("wav", 32000, 1, "song.wav"))
        self.assertAlmostEqual(art["dur"], 1.0, delta=0.1)

    @unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
    def test_import_video_becomes_the_reference_and_its_audio_a_reference_track(self):
        pid = self.new()["id"]
        mp4 = os.path.join(self.ws, "clip.mp4")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=10:duration=1",
                        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1", "-shortest",
                        "-c:v", "mpeg4", "-c:a", "aac", mp4], check=True)
        with open(mp4, "rb") as f:
            r = self.ok(self.upload(pid, f.read(), "clip.mp4"))
        p = self.ok(self.client.get(f"/api/projects/{pid}"))
        ref = p["reference"]
        self.assertEqual((ref["kind"], ref["name"]), ("video", "clip.mp4"))
        self.assertEqual(r["reference"], ref)
        video = self.ok(self.client.get(f"/api/artifacts/{ref['artifact']}"))
        self.assertEqual(video["ext"], "mp4")
        self.assertEqual(p["tracks"][0]["kind"], "reference")
        self.assertEqual(r["artifact"]["inputs"], [ref["artifact"]])
        self.assertEqual((r["artifact"]["sample_rate"], r["artifact"]["ext"]), (48000, "wav"))
        self.err(self.client.get(f"/api/artifacts/{ref['artifact']}/peaks"), 400)

    def test_clips_change_and_delete(self):
        pid = self.new()["id"]
        a = self.ok(self.upload(pid, wav_bytes(1.0, freq=300), "a.wav"))["clip"]
        b = self.ok(self.upload(pid, wav_bytes(2.0, freq=500), "b.wav"))["clip"]
        c = self.ok(self.client.patch(f"/api/projects/{pid}/clips/{a['id']}", json={"start_s": 2.5, "gain_db": -6, "name": "moved"}))
        self.assertEqual((c["start_s"], c["gain_db"], c["name"], c["dur_s"]), (2.5, -6.0, "moved", 1.0))
        c = self.ok(self.client.patch(f"/api/projects/{pid}/clips/{a['id']}", json={"track": b["track"]}))
        self.assertEqual((c["track"], c["start_s"]), (b["track"], 2.5))
        c = self.ok(self.client.patch(f"/api/projects/{pid}/clips/{a['id']}", json={"trim": {"start_s": 0.25, "end_s": 0.75}}))
        self.assertEqual(c["dur_s"], 0.5)
        self.ok(self.client.patch(f"/api/projects/{pid}/clips/{a['id']}", json={"chosen": 0}))
        self.err(self.client.patch(f"/api/projects/{pid}/clips/{a['id']}", json={"chosen": 3}), 400)
        self.err(self.client.patch(f"/api/projects/{pid}/clips/{a['id']}", json={"trim": {"start_s": 1, "end_s": 0.5}}), 400)
        self.err(self.client.patch(f"/api/projects/{pid}/clips/{a['id']}", json={"track": "t9"}), 404)
        self.err(self.client.patch(f"/api/projects/{pid}/clips/c99", json={"name": "x"}), 404)
        self.assertEqual(self.ok(self.client.delete(f"/api/projects/{pid}/clips/{a['id']}")), {"ok": True})
        self.err(self.client.delete(f"/api/projects/{pid}/clips/{a['id']}"), 404)
        self.assertEqual(list(self.ok(self.client.get(f"/api/projects/{pid}"))["clips"]), [b["id"]])

    def test_stereo_position_cannot_change_the_level_on_rejected_requests(self):
        pid = self.new()["id"]
        clip = self.ok(self.upload(pid, wav_bytes(1.0), "a.wav"))["clip"]
        url = f"/api/projects/{pid}/clips/{clip['id']}"
        changed = self.ok(self.client.patch(url, json={"pan": 0.25}))
        self.assertEqual(changed["pan"], 0.25)
        for bad in (False, 1.01, -3, "0.2"):
            self.err(self.client.patch(url, json={"pan": bad, "gain_db": 2}), 400)
        current = self.ok(self.client.get(f"/api/projects/{pid}"))["clips"][clip["id"]]
        self.assertEqual((current["pan"], current["gain_db"]), (0.25, 0))
        self.assertNotIn("pan", self.ok(self.client.patch(url, json={"pan": 0})))

    def test_a_clip_cannot_be_placed_absurdly_far_out(self):
        pid = self.new()["id"]
        a = self.ok(self.upload(pid, wav_bytes(1.0, freq=300), "a.wav"))["clip"]
        url = f"/api/projects/{pid}/clips/{a['id']}"
        self.assertEqual(self.err(self.client.patch(url, json={"start_s": 1e6}), 400),
                         "A start time can be at most 24 hours (86400 seconds).")
        for bad in (b'{"start_s": Infinity}', b'{"start_s": NaN}', b'{"start_s": "1e400"}'):  # Python's json reads them
            self.err(self.client.patch(url, content=bad, headers={"content-type": "application/json"}), 400)
        self.err(self.upload(pid, wav_bytes(0.5), "b.wav", start_s="inf", track=a["track"]), 400)
        self.err(self.upload(pid, wav_bytes(0.5), "b.wav", start_s="90000", track=a["track"]), 400)
        self.ok(self.client.patch(url, json={"start_s": 86000}))
        self.assertEqual(self.ok(self.client.get(f"/api/projects/{pid}"))["clips"][a["id"]]["start_s"], 86000)

    def test_flow_track_resolves_start_s_in_the_view(self):
        pid = self.new()["id"]
        self.ok(self.client.post(f"/api/projects/{pid}/tracks", json={"name": "F", "kind": "dialogue", "layout": "flow"}))
        a = self.ok(self.upload(pid, wav_bytes(1.0, freq=300), "a.wav", track="t1"))["clip"]
        b = self.ok(self.upload(pid, wav_bytes(1.0, freq=500), "b.wav", track="t1"))["clip"]
        self.assertEqual((a["start_s"], b["start_s"]), (0.0, 1.0))
        self.assertEqual(b["placement"], {"after": a["id"], "gap_s": 0.0})
        c = self.ok(self.client.patch(f"/api/projects/{pid}/clips/{b['id']}", json={"start_s": 1.5}))
        self.assertEqual((c["start_s"], c["placement"]["gap_s"]), (1.5, 0.5))

    def test_artifacts_record_audio_ranges_and_peaks(self):
        pid = self.new()["id"]
        data = wav_bytes(1.0)
        key = self.ok(self.upload(pid, data, "a.wav"))["artifact"]["key"]
        rec = self.ok(self.client.get(f"/api/artifacts/{key}"))
        self.assertEqual((rec["key"], rec["bytes"]), (key, len(data)))
        full = self.client.get(f"/api/artifacts/{key}/audio")
        self.assertEqual((full.status_code, full.content), (200, data))
        part = self.client.get(f"/api/artifacts/{key}/audio", headers={"Range": "bytes=0-99"})
        self.assertEqual(part.status_code, 206)
        self.assertEqual(part.content, data[:100])
        self.assertTrue(part.headers["content-range"].startswith("bytes 0-99/"))
        pk = self.ok(self.client.get(f"/api/artifacts/{key}/peaks", params={"n": 50}))
        self.assertEqual(len(pk["peaks"]), 50)
        self.assertAlmostEqual(pk["dur"], 1.0)
        self.assertAlmostEqual(max(x[1] for x in pk["peaks"]), 0.25, delta=0.01)
        self.assertEqual(len(self.ok(self.client.get(f"/api/artifacts/{key}/peaks"))["peaks"]), 800)
        self.err(self.client.get(f"/api/artifacts/{key}/peaks", params={"n": "many"}), 400)
        self.err(self.client.get(f"/api/artifacts/{key}/peaks", params={"n": 0}), 400)
        for path in ("", "/audio", "/peaks"):
            self.err(self.client.get(f"/api/artifacts/{'0' * 64}{path}"), 404)
            self.err(self.client.get(f"/api/artifacts/nope{path}"), 404)

    # ---------------- export and run
    def test_export_wav_and_mp3(self):
        pid = self.new()["id"]
        self.ok(self.upload(pid, wav_bytes(1.0), "a.wav", start_s=0))
        r = self.ok(self.client.post(f"/api/projects/{pid}/export", json={"format": "wav"}))
        self.assertEqual(r["duration_s"], 1.0)
        self.assertTrue(r["path"].startswith("studio/exports/"))
        self.assertTrue(r["url"].startswith("/audio?path=studio/exports/"))
        full = os.path.join(self.ws, r["path"])
        self.assertEqual((sf.info(full).channels, sf.info(full).samplerate), (2, SR))
        r2 = self.ok(self.client.post(f"/api/projects/{pid}/export", json={"format": "wav", "channels": 1}))
        self.assertNotEqual(r2["path"], r["path"])
        self.assertEqual(sf.info(os.path.join(self.ws, r2["path"])).channels, 1)
        if HAVE_FFMPEG:
            r3 = self.ok(self.client.post(f"/api/projects/{pid}/export", json={"format": "mp3"}))
            self.assertTrue(r3["path"].endswith(".mp3") and os.path.getsize(os.path.join(self.ws, r3["path"])) > 1000)
        self.err(self.client.post(f"/api/projects/{pid}/export", json={"format": "ogg"}), 400)
        self.err(self.client.post(f"/api/projects/{pid}/export", json={"format": "wav", "channels": 5}), 400)
        self.err(self.client.post("/api/projects/p-none00/export", json={"format": "wav"}), 404)

    def test_run_answers_501_until_a_runner_is_set_up(self):
        pid = self.new()["id"]
        plan = {"plan": [{"op": "separate/1", "args": {"stems": ["speech", "music"]}}]}
        self.assertEqual(self.err(self.client.post(f"/api/projects/{pid}/run", json=plan), 501), self.api.NO_MODEL)
        self.err(self.client.post(f"/api/projects/{pid}/run", json={"plan": []}), 400)
        self.err(self.client.post(f"/api/projects/{pid}/run", json={"plan": [{"args": {}}]}), 400)
        self.err(self.client.post(f"/api/projects/{pid}/run", json={"plan": [{"op": "x", "clip": "c9"}]}), 404)
        self.err(self.client.post("/api/projects/p-none00/run", json=plan), 404)

    def test_run_goes_to_an_injected_runner(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        seen = []

        def runner(project_id, plan):
            seen.append((project_id, plan))
            if plan[0]["op"] == "refuse/1":
                raise self.api.RunError("That operation is not allowed here.", 409)
            return "job-1"

        app = FastAPI()
        app.include_router(self.api.make_router(self.ws, runner=runner))
        with TestClient(app) as client:
            pid = client.post("/api/projects", json={"name": "R"}).json()["id"]
            r = client.post(f"/api/projects/{pid}/run", json={"plan": [{"op": "speak/1", "plugin": "a.b", "args": {"text": "hi"}}]})
            self.assertEqual(r.json(), {"job": "job-1"})
            self.assertEqual(seen, [(pid, [{"op": "speak/1", "plugin": "a.b", "args": {"text": "hi"}}])])
            r = client.post(f"/api/projects/{pid}/run", json={"plan": [{"op": "refuse/1"}]})
            self.assertEqual((r.status_code, r.json()), (409, {"detail": "That operation is not allowed here."}))


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class MountedInStudioTest(WorkspaceCase):
    def test_the_studio_serves_the_projects_api_and_the_exported_file(self):
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        engine = speech_engine(self)
        try:
            with TestClient(server.create_app(engine)) as client:
                pid = client.post("/api/projects", json={"name": "Mounted"}).json()["id"]
                r = client.post(f"/api/projects/{pid}/import", files={"file": ("a.wav", wav_bytes(0.5))})
                self.assertEqual(r.status_code, 200, r.text)
                out = client.post(f"/api/projects/{pid}/export", json={"format": "wav"}).json()
                got = client.get(out["url"])
                self.assertEqual(got.status_code, 200)
                self.assertEqual(sf.info(io.BytesIO(got.content)).frames, int(0.5 * SR))
                self.assertTrue(os.path.isdir(os.path.join(self.ws, "studio/projects", pid)))
        finally:
            engine.close()


if __name__ == "__main__":
    unittest.main()
