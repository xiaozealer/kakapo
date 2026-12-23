"""Timeline track edits through the projects API: move clips between tracks, unstack a track, mute clips, undo."""
import unittest

import numpy as np

from tests.helpers import WorkspaceCase
from tests.test_book_bridge import BID, HAVE_FFMPEG, PACE, BuiltBook
from tests.test_projects_api import HAVE_WEB, wav_bytes


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class TimelineTrackEditsTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from kakapo.project.store import ProjectStore
        from kakapo.studio import projects_api

        app = FastAPI()
        app.include_router(projects_api.make_router(self.ws))
        self.client = TestClient(app)
        self.store = ProjectStore(self.ws)
        self.pid = self.client.post("/api/projects", json={"name": "Tracks"}).json()["id"]
        self.base = f"/api/projects/{self.pid}"

    def tearDown(self):
        self.client.close()
        super().tearDown()

    def ok(self, r):
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def err(self, r, status=400):
        self.assertEqual(r.status_code, status, r.text)
        self.assertTrue(r.json()["detail"].endswith("."))

    def upload(self, data, name="a.wav", **form):
        return self.ok(self.client.post(self.base + "/import", files={"file": (name, data)},
                                        data={k: str(v) for k, v in form.items()}))

    def view(self):
        return self.ok(self.client.get(self.base + "?all=1"))

    def post(self, action, **args):
        return self.client.post(self.base + "/audio/" + action, json=dict(revision=self.view()["edit_revision"], **args))

    def edit(self, action, **args):
        return self.ok(self.post(action, **args))

    def mix(self):
        from kakapo.project import mixdown

        return mixdown.mix(self.store.load(self.pid), self.store.artifacts).audio

    def artifacts(self):
        return sorted(p.name for p in self.store.artifacts.root.rglob("*") if p.is_file())

    def song_and_voice(self):
        """t1 "Song" holds Song (0-1 s, split at .5) and an overlapping Voice (.2-1.2 s) plus Bell (3-3.5 s)."""
        self.upload(wav_bytes(1, freq=300), "Song.wav")
        self.upload(wav_bytes(1, freq=500), "Voice.wav", track="t1", start_s=.2)
        self.upload(wav_bytes(.5, freq=900), "Bell.wav", track="t1", start_s=3)
        self.store.change_track(self.pid, "t1", gain_db=-2, solo=True)
        self.store.change_clip(self.pid, "c2", gain_db=3, pan=-.5, trim={"start_s": .1, "fade_out_s": .1})
        self.edit("split", clips=["c1"], at=.5)  # c4 is the right part of Song

    # ---------------- move
    def test_move_to_a_new_track_keeps_exact_timing_and_controls_without_rendering(self):
        self.song_and_voice()
        before, mixed, files = self.store.load(self.pid), self.mix(), self.artifacts()
        moved = self.edit("move", clips=["c2"], track=None)
        p = self.store.load(self.pid)
        self.assertEqual([t.id for t in p.tracks], ["t1", "t2"])
        lane = p.track("t2")
        self.assertEqual((lane.name, lane.kind, lane.layout, lane.gain_db, lane.solo, lane.clips),
                         ("Voice", "dialogue", "anchored", -2, True, ["c2"]))
        self.assertEqual(p.track("t1").clips, ["c1", "c4", "c3"])
        old, new = before.clip("c2").to_dict(), p.clip("c2").to_dict()
        self.assertEqual({**old, "track": "t2"}, new)
        self.assertEqual(self.store.times(before), self.store.times(p))
        np.testing.assert_array_equal(mixed, self.mix())
        self.assertEqual(files, self.artifacts())
        self.assertEqual(moved["clip"], "c2")
        self.err(self.client.post(self.base + "/audio/move", json=dict(clips=["c1"], track=None, revision="0" * 64)), 409)
        self.ok(self.client.post(self.base + "/audio/undo", json=dict(token=moved["undo"], revision=moved["revision"])))
        restored = self.store.load(self.pid)
        self.assertEqual((restored.tracks, restored.clips), (before.tracks, before.clips))

    def test_move_to_an_existing_track_and_retime_keeps_spacing(self):
        self.song_and_voice()
        self.upload(wav_bytes(.5, freq=700), "Other.wav")  # t2, c5
        self.edit("move", clips=["c1", "c4"], track="t2", start_s=2.25)
        p, times = self.store.load(self.pid), self.store.times(self.store.load(self.pid))
        self.assertEqual(p.track("t2").clips, ["c5", "c1", "c4"])
        self.assertEqual((p.clip("c1").track, p.clip("c4").track), ("t2", "t2"))
        self.assertEqual((times["c1"][0], times["c4"][0]), (2.25, 2.75))
        self.edit("move", clips=["c5"], track="t2", start_s=1)  # same track: retime only, order kept
        p = self.store.load(self.pid)
        self.assertEqual((p.track("t2").clips, p.clip("c5").placement), (["c5", "c1", "c4"], {"start_s": 1.0}))
        self.edit("move", clips=["c3"], track=None)
        p = self.store.load(self.pid)
        self.assertEqual([t.name for t in p.tracks], ["Song", "Bell", "Other"])  # right below its source track

    def test_move_refuses_locked_hidden_flow_and_unclear_targets(self):
        from kakapo.project.store import HIDDEN, LOCKED

        self.song_and_voice()
        _, flow = self.store.add_track(self.pid, "Read", layout="flow")
        _, locked = self.store.add_track(self.pid, "Kept")
        _, shy = self.store.add_track(self.pid, "Hidden")
        p = self.store.load(self.pid)
        p.track(locked.id).extra[LOCKED] = "Kept elsewhere."
        p.track(shy.id).extra[HIDDEN] = True
        self.store.save(p)
        before = self.store.load(self.pid).to_dict()
        for args in [dict(track=flow.id), dict(track=locked.id), dict(track=shy.id), dict(track="t9"), {},
                     dict(track=7), dict(track="t1"), dict(track=None, start_s="soon"), dict(track=None, start_s=-1)]:
            r = self.post("move", clips=["c2"], **args)
            self.assertIn(r.status_code, (400, 404), (args, r.text))
        self.err(self.post("move", clips=["c2", "missing"], track=None), 404)
        _, flowed = self.store.add_clip(self.pid, flow.id, self.store.load(self.pid).clip("c1").takes)
        self.err(self.post("move", clips=[flowed.id], track=None))
        after = self.store.load(self.pid).to_dict()
        after["clips"].pop(flowed.id), after["tracks"][1]["clips"].remove(flowed.id)
        self.assertEqual({k: v for k, v in after.items() if k != "updated"}, {k: v for k, v in before.items() if k != "updated"})

    # ---------------- unstack
    def test_unstack_gives_each_recording_a_track_and_keeps_split_parts_together(self):
        self.song_and_voice()
        before, mixed, files = self.store.load(self.pid), self.mix(), self.artifacts()
        result = self.edit("unstack", clips=["c3"])
        p = self.store.load(self.pid)
        self.assertEqual([(t.id, t.name, t.clips) for t in p.tracks],
                         [("t1", "Song", ["c1", "c4"]), ("t2", "Voice", ["c2"]), ("t3", "Bell", ["c3"])])
        for t in p.tracks:
            self.assertEqual((t.gain_db, t.mute, t.solo, t.kind, t.layout), (-2, False, True, "dialogue", "anchored"))
        for cid, c in before.clips.items():
            self.assertEqual({**c.to_dict(), "track": p.clip(cid).track}, p.clip(cid).to_dict())
        self.assertEqual(self.store.times(before), self.store.times(p))
        np.testing.assert_array_equal(mixed, self.mix())
        self.assertEqual(files, self.artifacts())
        self.err(self.post("unstack", clips=["c1"]))  # one recording left on the track
        self.ok(self.client.post(self.base + "/audio/undo", json=dict(token=result["undo"], revision=result["revision"])))
        restored = self.store.load(self.pid)
        self.assertEqual((restored.tracks, restored.clips), (before.tracks, before.clips))

    def test_unstack_separates_overlapping_parts_of_one_recording_and_refuses_locked_clips(self):
        from kakapo.project.store import LOCKED

        self.upload(wav_bytes(2, freq=300), "Song.wav")
        self.edit("split", clips=["c1"], at=1)
        self.edit("split", clips=["c2"], at=1.5)  # c1 0-1, c2 1-1.5, c3 1.5-2
        self.edit("move", clips=["c2"], track="t1", start_s=.5)  # now overlaps c1, still before c3
        self.edit("unstack", clips=["c1"])
        p = self.store.load(self.pid)
        self.assertEqual([t.clips for t in p.tracks], [["c1", "c3"], ["c2"]])
        self.assertEqual([t.name for t in p.tracks], ["Song", "Song (2)"])
        self.edit("move", clips=["c2"], track="t1")
        p = self.store.load(self.pid)
        p.clip("c3").extra[LOCKED] = "Kept elsewhere."
        self.store.save(p)
        self.err(self.post("unstack", clips=["c1"]))

    # ---------------- clip mute
    def test_clip_mute_silences_mix_survives_split_and_guards_merge(self):
        from kakapo.project.model import Clip

        self.upload(wav_bytes(1, freq=300), "Song.wav")
        self.upload(wav_bytes(1, freq=500), "Voice.wav", track="t1", start_s=2)
        silent = self.store.load(self.pid)
        self.assertNotIn("mute", silent.clip("c1").to_dict())  # files without mute keep their revision
        self.assertEqual([c["mute"] for c in self.view()["clips"].values()], [False, False])
        loud = self.mix()
        for value in (1, "yes", None):
            self.err(self.post("clip-mute", clips=["c1"], mute=value))
        muted = self.edit("clip-mute", clips=["c1"], mute=True)
        self.assertEqual([c["mute"] for c in self.view()["clips"].values()], [True, False])
        self.assertIs(self.store.load(self.pid).clip("c1").to_dict()["mute"], True)
        self.assertIs(Clip.from_dict({"id": "x", "track": "t1", "mute": "true"}).mute, False)
        quiet = self.mix()
        self.assertEqual(len(quiet), len(loud))
        self.assertEqual(float(np.abs(quiet[:44100]).max()), 0.0)
        np.testing.assert_array_equal(quiet[88200:], loud[88200:])
        self.edit("split", clips=["c1"], at=.5)
        p = self.store.load(self.pid)
        self.assertEqual((p.clip("c1").mute, p.clip("c3").mute), (True, True))
        self.err(self.post("merge", clips=["c3", "c2"]))  # one muted, one not
        self.edit("merge", clips=["c1", "c3"])  # an unchanged split rejoins as one muted clip
        p = self.store.load(self.pid)
        self.assertEqual((set(p.clips), p.clip("c1").mute, p.clip("c1").trim["end_s"]), ({"c1", "c2"}, True, None))
        self.edit("clip-mute", clips=["c1"], mute=False)
        np.testing.assert_array_equal(self.mix(), loud)
        self.err(self.client.post(self.base + "/audio/undo", json=dict(token=muted["undo"], revision=muted["revision"])), 409)

    def test_merging_muted_clips_renders_their_audio_into_a_muted_clip(self):
        self.upload(wav_bytes(1, freq=300), "Song.wav")
        self.upload(wav_bytes(1, freq=500), "Voice.wav", track="t1", start_s=1)
        self.store.change_clip(self.pid, "c2", gain_db=-6)
        self.edit("clip-mute", clips=["c1", "c2"], mute=True)
        self.edit("merge", clips=["c1", "c2"])
        p = self.store.load(self.pid)
        self.assertEqual((list(p.clips), p.clip("c1").mute), (["c1"], True))
        self.assertEqual(float(np.abs(self.mix()).max()), 0.0)
        self.edit("clip-mute", clips=["c1"], mute=False)
        self.assertGreater(float(np.abs(self.mix()[44100:]).max()), .05)

    # ---------------- clip gain
    def test_clip_gain_uses_the_clip_range_scales_the_mix_and_undoes(self):
        self.upload(wav_bytes(1, freq=300), "Song.wav")
        self.upload(wav_bytes(1, freq=500), "Voice.wav", track="t1", start_s=1)
        loud, before = self.mix(), self.store.load(self.pid)
        for value in (-60.5, 24.5, "loud", None, [3]):
            self.err(self.post("clip-gain", clips=["c1"], gain_db=value))
        self.err(self.post("clip-gain", clips=["c1", "c9"], gain_db=-6), 404)
        self.assertEqual(self.store.load(self.pid).clips, before.clips)
        for edge in (-60, 24):
            self.edit("clip-gain", clips=["c1"], gain_db=edge)
            self.assertEqual(self.store.load(self.pid).clip("c1").gain_db, edge)
        changed = self.edit("clip-gain", clips=["c1", "c2"], gain_db=-6)
        p = self.store.load(self.pid)
        self.assertEqual((p.clip("c1").gain_db, p.clip("c2").gain_db), (-6, -6))
        np.testing.assert_allclose(self.mix(), loud * np.float32(10 ** (-6 / 20)), atol=1e-6)
        self.edit("undo", token=changed["undo"])
        self.assertEqual(self.store.load(self.pid).clip("c1").gain_db, 24)

    # ---------------- deleting what a move emptied
    def test_deleting_an_emptied_source_track_keeps_every_moved_clip(self):
        self.song_and_voice()
        before, mixed = self.store.load(self.pid), self.mix()
        self.edit("unstack", clips=["c1"])  # t1 keeps Song, t2 Voice, t3 Bell
        self.edit("move", clips=["c2"], track="t3")
        self.edit("move", clips=["c1", "c4"], track=None)  # t1 is now empty; a new track holds Song
        p = self.store.load(self.pid)
        self.assertEqual([(t.id, t.clips) for t in p.tracks], [("t1", []), ("t4", ["c1", "c4"]), ("t2", []), ("t3", ["c3", "c2"])])
        for tid in ("t1", "t2"):
            self.ok(self.client.delete(f"{self.base}/tracks/{tid}"))
        p = self.store.load(self.pid)
        self.assertEqual(set(p.clips), set(before.clips))
        self.assertEqual({cid: p.track(c.track).id for cid, c in p.clips.items()}, {"c1": "t4", "c4": "t4", "c2": "t3", "c3": "t3"})
        self.assertEqual(self.store.times(p), self.store.times(before))
        np.testing.assert_array_equal(self.mix(), mixed)

    # ---------------- undo
    def test_successive_undo_steps_back_through_each_edit(self):
        self.upload(wav_bytes(1, freq=300), "Song.wav")
        self.upload(wav_bytes(1, freq=500), "Voice.wav", track="t1", start_s=.5)
        original = self.store.load(self.pid)
        steps = [self.edit("split", clips=["c1"], at=.25), self.edit("clip-mute", clips=["c3"], mute=True),
                 self.edit("unstack", clips=["c1"]), self.edit("move", clips=["c3"], track=None, start_s=2)]
        states = []
        for step in reversed(steps):
            undone = self.ok(self.client.post(self.base + "/audio/undo", json=dict(token=step["undo"], revision=self.view()["edit_revision"])))
            self.assertEqual(undone["revision"], self.view()["edit_revision"])
            states.append(self.store.load(self.pid))
        self.assertEqual((states[-1].tracks, states[-1].clips), (original.tracks, original.clips))
        self.assertEqual(states[-2].clip("c3").mute, False)
        self.err(self.client.post(self.base + "/audio/undo", json=dict(token=steps[0]["undo"], revision=self.view()["edit_revision"])), 409)


@unittest.skipUnless(HAVE_WEB and HAVE_FFMPEG, "needs fastapi, httpx and ffmpeg")
class ChapterLayerEditsTest(BuiltBook):
    """A chapter's Music and Sounds tracks take every timeline edit; its locked Narration never changes."""

    def setUp(self):
        super().setUp()
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from kakapo.studio import chapter_strip, projects_api

        app = FastAPI()
        app.include_router(projects_api.make_router(self.ws))
        self.client = TestClient(app)
        p, _ = chapter_strip.companion(self.store, BID, 1, "Chapter", create=True)
        self.lines = chapter_strip.chapter_layout(self.ws, BID, 1, PACE, self.store)["lines"]
        self.pid, self.base = p.id, f"/api/projects/{p.id}"
        bed, rain, bell = (self.store.artifacts.put_bytes(wav_bytes(s, freq=f), "wav") for s, f in ((2, 200), (1.5, 400), (.4, 900)))
        self.store.add_clip(self.pid, "t1", [bed], name="Bed", start_s=.3)  # c6 under line 1
        self.store.add_clip(self.pid, "t1", [rain], name="Rain", start_s=1)  # c7 overlaps the bed
        self.store.add_clip(self.pid, "t2", [bell], name="Bell", start_s=self.lines[3]["start_s"] + .25)  # c8 under line 4

    def tearDown(self):
        self.client.close()
        super().tearDown()

    def view(self):
        r = self.client.get(self.base + "?all=1")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def post(self, action, **args):
        return self.client.post(self.base + "/audio/" + action, json=dict(revision=self.view()["edit_revision"], **args))

    def edit(self, action, **args):
        r = self.post(action, **args)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def narration(self, p=None):
        from kakapo import book_project

        p = p or self.store.load(self.pid)
        track = book_project.narration_track(p)
        return track.to_dict(), {cid: p.clip(cid).to_dict() for cid in track.clips}, p.tracks[-1] is track

    def test_every_action_edits_layers_and_keeps_their_line_anchors(self):
        from kakapo import book_project

        start = self.store.load(self.pid)
        lines = self.narration(start)
        self.assertTrue(lines[2] and lines[0]["locked"] == book_project.NARRATION_LOCKED)
        self.assertEqual(start.clip("c8").placement["anchor"], start.track("t3").clips[3])
        times = self.store.times(start)
        shown = self.client.get(self.base).json()  # the chapter's own view, without the hidden lines, can edit too
        self.assertEqual(shown["edit_revision"], self.view()["edit_revision"])
        self.assertNotIn("t3", [t["id"] for t in shown["tracks"]])
        revision = self.view()["mix_revision"]
        steps = [self.edit("clip-gain", clips=["c6", "c7"], gain_db=-9), self.edit("clip-mute", clips=["c7"], mute=True)]
        self.assertNotEqual(self.view()["mix_revision"], revision)  # a chapter export notices the new mix
        steps.append(self.edit("split", clips=["c6"], at=1.5))  # c9 is the bed's right part
        steps.append(self.edit("unstack", clips=["c6"]))
        p = self.store.load(self.pid)
        self.assertEqual([(t.name, t.clips) for t in p.tracks[:3]], [("Music", ["c6", "c9"]), ("Rain", ["c7"]), ("Sounds", ["c8"])])
        self.assertEqual(p.track("t4").kind, "music")
        steps.append(self.edit("move", clips=["c8"], track="t1"))
        steps.append(self.edit("move", clips=["c7"], track=None, start_s=self.lines[2]["start_s"] + .5))
        p = self.store.load(self.pid)
        self.assertEqual([t.name for t in p.tracks], ["Music", "Rain", "Rain (2)", "Sounds", "Narration"])  # below its source
        later = self.store.times(p)
        self.assertEqual(later["c8"], times["c8"])
        self.assertEqual((later["c6"][0], sum(later["c9"])), (times["c6"][0], sum(times["c6"])))  # the split bed
        self.assertEqual(p.clip("c8").placement, start.clip("c8").placement)  # still under line 4
        self.assertEqual(p.clip("c7").placement["anchor"], p.track("t3").clips[2])  # re-anchored under line 3
        self.assertAlmostEqual(p.clip("c7").placement["offset_s"], .5, places=5)
        self.assertEqual(self.narration(p), lines)
        for step in reversed(steps):
            self.edit("undo", token=step["undo"])
        p = self.store.load(self.pid)
        self.assertEqual((p.tracks, p.clips), (start.tracks, start.clips))
        self.assertEqual(self.view()["mix_revision"], revision)

    def test_locked_narration_refuses_every_action(self):
        start = self.store.load(self.pid)
        lines, files = self.narration(start), sorted(p.name for p in self.store.artifacts.root.rglob("*"))
        line, other = start.track("t3").clips[:2]
        for action, args in [("move", dict(clips=[line], track=None)), ("move", dict(clips=[line], track="t1")),
                             ("move", dict(clips=["c6"], track="t3")), ("move", dict(clips=[line], track="t3", start_s=9)),
                             ("unstack", dict(clips=[line])), ("clip-mute", dict(clips=[line], mute=True)),
                             ("clip-gain", dict(clips=[line], gain_db=-3)), ("split", dict(clips=[line], at=.2)),
                             ("merge", dict(clips=[line, other])), ("remove-take", dict(clips=[line], take="x")),
                             ("clip-mute", dict(clips=["c6", line], mute=True))]:
            r = self.post(action, **args)
            self.assertEqual(r.status_code, 400, (action, args, r.text))
        p = self.store.load(self.pid)
        self.assertEqual((p.tracks, p.clips), (start.tracks, start.clips))
        self.assertEqual(self.narration(p), lines)
        self.assertEqual(files, sorted(p.name for p in self.store.artifacts.root.rglob("*")))


if __name__ == "__main__":
    unittest.main()
