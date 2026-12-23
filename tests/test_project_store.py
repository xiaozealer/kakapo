"""The artifact store and project files: content addressing, the request index, references, collection, forgetting
what was made from a voice, versioned atomic saves, both layouts, and every operation on tracks and clips."""
import io
import json
import os
import re
import tokenize
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from kakapo.project import model
from kakapo.project.artifacts import ArtifactStore
from kakapo.project.model import ProjectError
from kakapo.project.store import ProjectStore
from tests.helpers import WorkspaceCase

PROJECT_PKG = Path(__file__).resolve().parents[1] / "src" / "kakapo" / "project"


def tone(path, secs, sr=44100, ch=1, freq=440.0, amp=0.25):
    t = np.arange(int(round(secs * sr))) / sr
    x = (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    sf.write(path, np.repeat(x[:, None], ch, axis=1), sr, subtype="FLOAT")
    return path


class ArtifactStoreTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.store = ArtifactStore(self.ws)

    def wav(self, name, secs=1.0, **kw):
        return tone(os.path.join(self.ws, name), secs, **kw)

    def test_put_names_by_hash_measures_and_is_idempotent(self):
        src = self.wav("a.wav", 1.5, sr=22050, ch=2)
        k = self.store.put(src, name="a.wav")
        self.assertRegex(k, r"^[0-9a-f]{64}$")
        p = self.store.path(k)
        self.assertEqual(p, Path(self.ws) / "studio/artifacts" / k[:2] / f"{k}.wav")
        rec = self.store.record(k)
        self.assertEqual((rec["sample_rate"], rec["channels"]), (22050, 2))
        self.assertAlmostEqual(rec["dur"], 1.5, places=3)
        self.assertEqual(rec["origin"], "imported")
        self.assertEqual(rec["bytes"], os.path.getsize(src))
        self.assertEqual(rec["licence"], {"outputs": "unrestricted", "commercial_use": "yes"})
        made = rec["made"]
        self.assertEqual(self.store.put(src, name="other.wav"), k)  # same bytes: no-op
        self.assertEqual(self.store.record(k)["made"], made)
        self.assertEqual(self.store.record(k)["name"], "a.wav")
        self.assertEqual(len(self.store.keys()), 1)
        self.assertTrue(os.path.exists(src))  # copied, not moved

    def test_a_shared_put_is_a_file_of_its_own_cloned_where_it_can_be_and_copied_where_not(self):
        from unittest import mock

        from kakapo.project import artifacts

        src = self.wav("a.wav", 1.0)
        k = self.store.put(src, name="a.wav", share=True)
        self.assertEqual(k, artifacts.sha256_file(src))
        self.assertTrue(os.path.exists(src), "the source stays")
        with open(src, "r+b") as f:  # the source written over in place: the artifact is unchanged
            f.seek(100)
            f.write(b"\xff" * 64)
        self.assertEqual(artifacts.sha256_file(self.store.path(k)), k)
        with mock.patch.object(artifacts, "clone", return_value=False) as cloned:  # a file system without clones: a copy
            other = self.wav("b.wav", 0.5)
            k2 = self.store.put(other, share=True)
            cloned.assert_called_once()
        self.assertEqual(artifacts.sha256_file(self.store.path(k2)), k2)
        self.assertEqual(sorted(x.name for x in self.store.path(k).parent.iterdir() if x.name.startswith(".")), [], "nothing left over")

    def test_unknown_keys_and_bad_keys(self):
        with self.assertRaises(KeyError):
            self.store.record("0" * 64)
        with self.assertRaises(KeyError):
            self.store.path("../../etc/passwd")
        self.assertFalse(self.store.exists("nope"))

    def test_cached_path_follows_the_published_record(self):
        from unittest import mock

        src = self.wav("original.wav")
        key = self.store.put(src)
        old = self.store.path(key)
        with mock.patch.object(self.store, "record", side_effect=AssertionError("unnecessary read")):
            self.assertEqual(self.store.path(key), old)
        self.store.record_path(key).unlink()  # the media file can outlive its record
        with self.assertRaises(KeyError):
            self.store.path(key)
        self.assertEqual(self.store.put(src, ext="bin"), key)
        self.assertEqual(self.store.path(key), old.with_suffix(".bin"))
        with self.assertRaises(KeyError):
            self.store.path([])

    def test_request_index_is_a_hit_and_survives_rebuild(self):
        a = self.store.put(self.wav("a.wav", freq=300), origin="made", op="speak/1", request_key="rk1", inputs=["v1"])
        b = self.store.put(self.wav("b.wav", freq=500), origin="made", op="speak/1", request_key="rk1")
        self.assertEqual(self.store.lookup("rk1"), [a, b])
        self.assertEqual(self.store.lookup("rk2"), [])
        os.remove(self.store.index_path)
        self.assertEqual(sorted(self.store.lookup("rk1")), sorted([a, b]))

    def test_collect_keeps_referenced_and_goes_oldest_first_to_the_cap(self):
        ps = ProjectStore(self.ws, self.store)
        keys = [self.store.put(self.wav(f"{i}.wav", freq=200 + 50 * i)) for i in range(4)]
        for i, k in enumerate(keys):  # make the order of "made" explicit
            rec = self.store.record(k)
            rec["made"] = f"2026-01-0{i + 1}T00:00:00Z"
            Path(self.store.record_path(k)).write_text(json.dumps(rec))
        p = ps.create("Keep")
        _, t = ps.add_track(p.id, "T")
        ps.add_clip(p.id, t.id, [keys[0]])  # the oldest is referenced
        size = self.store.size(keys[1])
        total = self.store.total_bytes()
        removed = self.store.collect(cap_bytes=total - size)  # room for exactly one to go
        self.assertEqual(removed, [keys[1]])
        removed = self.store.collect(cap_bytes=0)
        self.assertEqual(removed, [keys[2], keys[3]])
        self.assertEqual(self.store.keys(), [keys[0]])
        self.assertEqual(self.store.collect(0), [])  # referenced: never touched

    def test_collect_counts_a_project_reference_and_extra_keys(self):
        ps = ProjectStore(self.ws, self.store)
        a = self.store.put(self.wav("a.wav", freq=300))
        b = self.store.put(self.wav("b.wav", freq=400))
        p = ps.create("Ref")
        ps.set_reference(p.id, a, "video", "a.mp4")
        self.assertEqual(self.store.collect(0, keep=[b]), [])
        self.assertEqual(self.store.references()[a], 1)

    def test_collect_counts_the_voice_references_in_a_clips_payload(self):
        ps = ProjectStore(self.ws, self.store)
        voice = self.store.put(self.wav("voice.wav", freq=150))
        take = self.store.put(self.wav("take.wav", freq=250))
        stray = self.store.put(self.wav("stray.wav", freq=350))
        p = ps.create("Dub")
        _, t = ps.add_track(p.id, "T")
        ps.add_clip(p.id, t.id, [take], kind="speech",
                    payload={"text": "hi", "voice": {"refs": [voice]}, "direction": {"exemplar": {"audio": "not a key"}}})
        self.assertEqual(self.store.references()[voice], 1)
        self.assertEqual(self.store.collect(0), [stray])
        self.assertTrue(self.store.exists(voice))

    def test_deleting_never_deletes_artifacts(self):
        ps = ProjectStore(self.ws, self.store)
        k = self.store.put(self.wav("a.wav"))
        p = ps.create("X")
        _, t = ps.add_track(p.id, "T")
        _, c = ps.add_clip(p.id, t.id, [k])
        ps.delete_clip(p.id, c.id)
        ps.delete_track(p.id, t.id)
        ps.delete(p.id)
        self.assertTrue(self.store.exists(k))
        self.assertEqual(self.store.collect(0), [k])

    def test_forget_inputs_is_transitive_and_reaches_projects(self):
        ps = ProjectStore(self.ws, self.store)
        voice = self.store.put(self.wav("voice.wav", freq=100))
        a = self.store.put(self.wav("a.wav", freq=300), origin="made", inputs=[voice], request_key="ra")
        b = self.store.put(self.wav("b.wav", freq=400), origin="made", inputs=[a])
        other = self.store.put(self.wav("o.wav", freq=500), origin="made", inputs=["unrelated"])
        p = ps.create("Forget")
        _, t = ps.add_track(p.id, "T")
        _, c = ps.add_clip(p.id, t.id, [other])
        ps.add_take(p.id, c.id, b)
        _, c2 = ps.add_clip(p.id, t.id, [a])
        out = ps.forget_inputs([voice])
        self.assertEqual(out["removed"], [a, b])
        self.assertEqual(out["projects"], [p.id])
        self.assertTrue(self.store.exists(voice))
        self.assertTrue(self.store.exists(other))
        self.assertFalse(self.store.exists(a) or self.store.exists(b))
        self.assertEqual(self.store.lookup("ra"), [])
        q = ps.load(p.id)
        self.assertEqual((q.clips[c.id].takes, q.clips[c.id].chosen), ([other], 0))
        self.assertEqual((q.clips[c2.id].takes, q.clips[c2.id].status), ([], "stale"))


class ProjectFileTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.ps = ProjectStore(self.ws)
        self.art = self.ps.artifacts

    def key(self, secs, freq=440.0, **kw):
        path = tone(os.path.join(self.ws, f"t{freq}_{secs}.wav"), secs, freq=freq, **kw)
        return self.art.put(path)

    def test_create_save_load_with_backup(self):
        p = self.ps.create("Interview clean-up")
        self.assertRegex(p.id, r"^p-[0-9a-f]{6}$")
        f = Path(self.ws) / "studio/projects" / p.id / "project.json"
        data = json.loads(f.read_text())
        self.assertEqual(data["schema"], 1)
        self.assertEqual((data["kind"], data["sample_rate"], data["channels"], data["policy"]), ("general", 44100, 2, "personal"))
        self.assertIsNone(data["reference"])
        self.assertFalse(f.with_suffix(".json.bak").exists())
        self.ps.rename(p.id, "Renamed")
        self.assertEqual(json.loads(f.with_suffix(".json.bak").read_text())["name"], "Interview clean-up")
        self.assertEqual(self.ps.load(p.id).name, "Renamed")
        f.unlink()  # a save interrupted after the backup: the backup is read
        self.assertEqual(self.ps.load(p.id).name, "Interview clean-up")

    def test_unknown_keys_round_trip(self):
        p = self.ps.create("X")
        f = Path(self.ws) / "studio/projects" / p.id / "project.json"
        data = json.loads(f.read_text())
        data["future"] = {"a": 1}
        f.write_text(json.dumps(data))
        self.ps.rename(p.id, "Y")
        self.assertEqual(json.loads(f.read_text())["future"], {"a": 1})

    def test_newer_schema_is_refused(self):
        p = self.ps.create("X")
        f = Path(self.ws) / "studio/projects" / p.id / "project.json"
        data = json.loads(f.read_text())
        data["schema"] = 2
        f.write_text(json.dumps(data))
        with self.assertRaisesRegex(ProjectError, r"newer Kakapo .*schema 2"):
            self.ps.load(p.id)
        del data["schema"]
        f.write_text(json.dumps(data))
        with self.assertRaisesRegex(ProjectError, "no schema"):
            self.ps.load(p.id)

    def test_list_change_delete(self):
        a = self.ps.create("A")
        b = self.ps.create("B", kind="audiobook")
        self.assertEqual({p.id for p in self.ps.list()}, {a.id, b.id})
        self.ps.change(a.id, sample_rate=48000, channels=1)
        q = self.ps.load(a.id)
        self.assertEqual((q.sample_rate, q.channels), (48000, 1))
        for bad in ({"sample_rate": 10}, {"channels": 3}, {"name": "  "}):
            with self.assertRaises(ProjectError):
                self.ps.change(a.id, **bad)
        self.ps.delete(a.id)
        self.assertFalse(self.ps.exists(a.id))
        with self.assertRaisesRegex(ProjectError, "There is no project"):
            self.ps.load(a.id)
        with self.assertRaises(ProjectError):
            self.ps.load("../../etc")

    def test_tracks(self):
        p = self.ps.create("T")
        _, t1 = self.ps.add_track(p.id, "Speech")
        _, t2 = self.ps.add_track(p.id, "Bed", "music", "flow")
        self.assertEqual((t1.id, t2.id, t2.layout), ("t1", "t2", "flow"))
        _, t = self.ps.change_track(p.id, "t1", name="Voice", gain_db=-3, mute=True, solo=True)
        self.assertEqual((t.name, t.gain_db, t.mute, t.solo), ("Voice", -3.0, True, False))
        with self.assertRaises(ProjectError):
            self.ps.add_track(p.id, "X", "wrong")
        with self.assertRaises(ProjectError):
            self.ps.add_track(p.id, "X", "music", "spiral")
        with self.assertRaises(ProjectError):
            self.ps.change_track(p.id, "t1", gain_db=100)
        self.ps.add_track(p.id, "Sounds", "effects")
        order = lambda: [t.id for t in self.ps.load(p.id).tracks]  # noqa: E731
        self.ps.change_track(p.id, "t3", index=0)
        self.assertEqual(order(), ["t3", "t1", "t2"], "moved to the top")
        self.ps.change_track(p.id, "t3", index=99)
        self.assertEqual(order(), ["t1", "t2", "t3"], "clamped to the last place")
        self.ps.change_track(p.id, "t1", index=1, name="Voice 2")
        self.assertEqual((order(), self.ps.load(p.id).track("t1").name), (["t2", "t1", "t3"], "Voice 2"), "with other changes")
        for bad in ("1", 1.5, True):
            with self.assertRaises(ProjectError):
                self.ps.change_track(p.id, "t1", index=bad)
        self.assertEqual(order(), ["t2", "t1", "t3"], "a refused index changes nothing")
        self.ps.delete_track(p.id, "t3")
        k = self.key(1.0)
        _, c = self.ps.add_clip(p.id, "t1", [k])
        q = self.ps.delete_track(p.id, "t1")
        self.assertNotIn(c.id, q.clips)
        self.assertEqual([t.id for t in q.tracks], ["t2"])
        self.assertEqual(self.ps.add_track(p.id, "again")[1].id, "t1")

    def test_anchored_layout(self):
        p = self.ps.create("A")
        _, t = self.ps.add_track(p.id, "T")
        k1, k2 = self.key(1.0, 300), self.key(2.0, 500)
        _, c1 = self.ps.add_clip(p.id, t.id, [k1], start_s=0.5)
        _, c2 = self.ps.add_clip(p.id, t.id, [k2])  # default: where the track ends
        times = self.ps.times(self.ps.load(p.id))
        self.assertAlmostEqual(times[c1.id][0], 0.5)
        self.assertAlmostEqual(times[c1.id][1], 1.0, places=4)
        self.assertAlmostEqual(times[c2.id][0], 1.5, places=4)
        self.ps.move_clip(p.id, c2.id, start_s=10)
        v = self.ps.view(self.ps.load(p.id))
        self.assertAlmostEqual(v["clips"][c2.id]["start_s"], 10.0)
        self.assertAlmostEqual(v["duration_s"], 12.0, places=4)

    def test_flow_layout_order_gaps_and_moves(self):
        p = self.ps.create("F")
        _, t = self.ps.add_track(p.id, "Flow", "dialogue", "flow")
        k1, k2, k3 = self.key(1.0, 300), self.key(2.0, 400), self.key(0.5, 500)
        _, a = self.ps.add_clip(p.id, t.id, [k1], gap_s=0.25)
        _, b = self.ps.add_clip(p.id, t.id, [k2], gap_s=0.5)
        _, c = self.ps.add_clip(p.id, t.id, [k3], gap_s=0.5)
        q = self.ps.load(p.id)
        self.assertEqual(q.clips[b.id].placement, {"after": a.id, "gap_s": 0.5})
        self.assertIsNone(q.clips[a.id].placement["after"])
        times = self.ps.times(q)
        self.assertAlmostEqual(times[a.id][0], 0.25, places=4)
        self.assertAlmostEqual(times[b.id][0], 1.75, places=4)
        self.assertAlmostEqual(times[c.id][0], 4.25, places=4)
        # trimming the first clip pulls the rest along
        self.ps.trim_clip(p.id, a.id, 0.0, 0.5)
        times = self.ps.times(self.ps.load(p.id))
        self.assertAlmostEqual(times[b.id][0], 1.25, places=4)
        # moving the last clip to the front reorders the flow
        self.ps.move_clip(p.id, c.id, start_s=0.0)
        q = self.ps.load(p.id)
        self.assertEqual(q.track(t.id).clips, [c.id, a.id, b.id])
        self.assertEqual(q.clips[a.id].placement["after"], c.id)
        times = self.ps.times(q)
        self.assertAlmostEqual(times[c.id][0], 0.0)
        self.assertAlmostEqual(times[a.id][0], 0.75, places=4)

    def test_move_between_tracks_keeps_time(self):
        p = self.ps.create("M")
        _, ta = self.ps.add_track(p.id, "A")
        _, tf = self.ps.add_track(p.id, "F", "music", "flow")
        k = self.key(1.0)
        _, c = self.ps.add_clip(p.id, ta.id, [k], start_s=3.0)
        _, c = self.ps.move_clip(p.id, c.id, track=tf.id)
        q = self.ps.load(p.id)
        self.assertEqual((c.track, q.track(ta.id).clips, q.track(tf.id).clips), (tf.id, [], [c.id]))
        self.assertAlmostEqual(self.ps.times(q)[c.id][0], 3.0)
        _, c = self.ps.move_clip(p.id, c.id, track=ta.id, start_s=1.0)
        self.assertEqual(c.placement, {"start_s": 1.0})

    def test_clip_trim_gain_takes(self):
        p = self.ps.create("C")
        _, t = self.ps.add_track(p.id, "T")
        k1, k2 = self.key(2.0, 300), self.key(3.0, 400)
        _, c = self.ps.add_clip(p.id, t.id, [k1], name="first")
        _, c = self.ps.trim_clip(p.id, c.id, 0.5, None)
        self.assertAlmostEqual(self.ps.times(self.ps.load(p.id))[c.id][1], 1.5, places=4)
        _, c = self.ps.level_clip(p.id, c.id, -6)
        self.assertEqual(c.gain_db, -6.0)
        _, c = self.ps.add_take(p.id, c.id, k2)
        self.assertEqual((c.takes, c.chosen, c.take), ([k1, k2], 1, k2))
        _, c = self.ps.choose_take(p.id, c.id, 0)
        self.assertEqual(c.take, k1)
        for bad in ({"chosen": 5}, {"chosen": True}, {"trim": {"start_s": 1.0, "end_s": 0.5}}, {"trim": {"start_s": -1}},
                    {"trim": {"start_s": 9.0}}, {"trim": {"fade_out_s": -1}}, {"trim": {"fade_out_s": 31}},
                    {"trim": {"fade_out_s": "soft"}}, {"gain_db": "loud"}, {"start_s": -2}):
            with self.assertRaises(ProjectError, msg=bad):
                self.ps.change_clip(p.id, c.id, **bad)
        with self.assertRaises(ProjectError):
            self.ps.add_take(p.id, c.id, "f" * 64)
        with self.assertRaises(ProjectError):
            self.ps.add_clip(p.id, t.id, ["f" * 64])
        with self.assertRaisesRegex(ProjectError, "no clip"):
            self.ps.delete_clip(p.id, "c99")


class AnchorTest(WorkspaceCase):
    """Clips placed after the clips of a project's anchor track (store.ANCHOR_TRACK), placeholders, whole-sample gaps."""

    def setUp(self):
        super().setUp()
        from kakapo.project.store import ANCHOR_TRACK

        self.ps = ProjectStore(self.ws)
        p = self.ps.create("Anchored", sample_rate=24000)
        self.bed = self.ps.add_track(p.id, "Bed", "music")[1].id
        self.flow = self.ps.add_track(p.id, "Voice", "dialogue", "flow")[1].id
        keys = [self.ps.artifacts.put(tone(os.path.join(self.ws, f"v{i}.wav"), s, sr=24000, freq=300.0 + i)) for i, s in enumerate((1.0, 2.0))]
        self.a = self.ps.add_clip(p.id, self.flow, [keys[0]])[1]
        self.b = self.ps.add_clip(p.id, self.flow, [keys[1]], gap_s=0.7)[1]
        p = self.ps.load(p.id)
        p.extra[ANCHOR_TRACK] = self.flow
        self.p = self.ps.save(p)

    def times(self):
        return self.ps.times(self.ps.load(self.p.id))

    def test_a_gap_is_in_whole_samples_as_audio_is_joined(self):
        self.assertEqual(self.times()[self.b.id][0], 1.0 + int(24000 * 0.7) / 24000)

    def test_a_clip_sits_after_the_clip_it_was_placed_under_and_moves_with_it(self):
        _, c = self.ps.add_clip(self.p.id, self.bed, name="hit", start_s=2.0)  # under the second voice clip
        p = self.ps.load(self.p.id)
        self.assertEqual(p.clips[c.id].placement["anchor"], self.b.id)
        start = self.times()[c.id][0]
        self.assertAlmostEqual(start, 2.0, places=6)
        self.ps.change_clip(self.p.id, self.a.id, trim={"start_s": 0.0, "end_s": 0.5})  # the first is half a second shorter
        self.assertAlmostEqual(self.times()[c.id][0], 1.5, places=6)
        self.ps.move_clip(self.p.id, c.id, start_s=0.25)  # moved by hand: under the first now
        p = self.ps.load(self.p.id)
        self.assertEqual((p.clips[c.id].placement["anchor"], p.clips[c.id].placement["offset_s"]), (self.a.id, 0.25))
        self.ps.delete_clip(self.p.id, self.a.id)  # its anchor gone: where it was, under the clip there now
        p = self.ps.load(self.p.id)
        self.assertEqual(p.clips[c.id].placement["anchor"], self.b.id)
        self.assertAlmostEqual(self.times()[c.id][0], 0.25, places=6)

    def test_a_clip_waiting_for_its_audio_lasts_its_placeholder(self):
        p = self.ps.load(self.p.id)
        p.clips[self.a.id].status = "pending"
        p.clips[self.a.id].extra[model.PLACEHOLDER] = 3.0
        self.ps.save(p)
        self.assertEqual(self.times()[self.a.id], (0.0, 3.0))
        self.assertAlmostEqual(self.times()[self.b.id][0], 3.0 + int(24000 * 0.7) / 24000, places=9)
        p.clips[self.a.id].status = "ok"
        self.ps.save(p)
        self.assertEqual(self.times()[self.a.id], (0.0, 1.0), "with its audio, as long as that is")

    def test_without_an_anchor_track_nothing_is_anchored(self):
        p = self.ps.load(self.p.id)
        p.extra.pop("anchor_track")
        self.ps.save(p)
        _, c = self.ps.add_clip(self.p.id, self.bed, name="hit", start_s=2.0)
        self.assertEqual(self.ps.load(self.p.id).clips[c.id].placement, {"start_s": 2.0})


TEXT_TOKENS = {tokenize.NAME, tokenize.STRING, tokenize.COMMENT} | {getattr(tokenize, n) for n in ("FSTRING_MIDDLE", "TSTRING_MIDDLE")
                                                                     if hasattr(tokenize, n)}


class NoDomainWordsTest(unittest.TestCase):
    WORDS = {"book", "chapter", "line", "narrator", "character"}

    def test_project_package_has_no_book_words(self):
        hits = []
        for f in sorted(PROJECT_PKG.glob("*.py")):
            src = f.read_text(encoding="utf-8")
            for tok in tokenize.generate_tokens(io.StringIO(src).readline):
                if tok.type not in TEXT_TOKENS:
                    continue
                for word in re.findall(r"[A-Za-z]+", tok.string):
                    parts = [w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", word)] + [word.lower()]
                    if self.WORDS.intersection(w.rstrip("s") if w.endswith("s") else w for w in parts):
                        hits.append(f"{f.name}:{tok.start[0]}: {tok.string.strip()[:60]}")
        self.assertEqual(hits, [])

    def test_model_types_have_no_book_words(self):
        names = set()
        for cls in (model.Project, model.Track, model.Clip):
            names |= set(cls.FIELDS if hasattr(cls, "FIELDS") else ()) | set(getattr(cls, "SCALARS", ()))
        self.assertFalse({n for n in names if any(w in n for w in self.WORDS)})


if __name__ == "__main__":
    unittest.main()
