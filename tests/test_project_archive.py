"""A project as one .vsproj file (project/archive.py) and its routes (studio/archive_api.py), in a temporary workspace."""
import hashlib
import importlib.util
import io
import json
import os
import unittest
import zipfile

import numpy as np
import soundfile as sf

from kakapo.project import archive
from kakapo.project.artifacts import ArtifactStore
from kakapo.project.model import ProjectError
from kakapo.project.store import ProjectStore
from tests.helpers import WorkspaceCase

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
SR = 22050
MISSING = "f" * 64


def wav_bytes(secs=0.5, freq=440.0):
    t = np.arange(int(secs * SR)) / SR
    buf = io.BytesIO()
    sf.write(buf, (0.2 * np.sin(2 * np.pi * freq * t)).astype(np.float32), SR, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def sha(b):
    return hashlib.sha256(b).hexdigest()


def comparable(view):
    v = json.loads(json.dumps(view))
    for k in ("id", "created", "updated"):
        v.pop(k, None)
    return v


class ArchiveCase(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.art = ArtifactStore(self.ws)
        self.store = ProjectStore(self.ws, self.art)
        self.out = os.path.join(self.ws, "out")

    def build(self):
        """Three tracks, trimmed and levelled clips, a clip with three takes (the last made from an artifact that is no
        take), a reference, and an input no longer in the store."""
        s, a = self.store, self.art
        p = s.create("Interview clean-up")
        pid = p.id
        self.video = a.put_bytes(b"not really a video", "mp4", name="/Users/someone/Movies/clip.mp4", origin="imported")
        s.set_reference(pid, self.video, "video", "clip.mp4")
        t1 = s.add_track(pid, "Speech")[1].id
        t2 = s.add_track(pid, "Music", "music")[1].id
        t3 = s.add_track(pid, "Flow", "dialogue", "flow")[1].id
        k1 = a.put_bytes(wav_bytes(1.0, 220), "wav", name="speech.wav")
        k2 = a.put_bytes(wav_bytes(1.0, 330), "wav", name="music.wav")
        c1 = s.add_clip(pid, t1, [k1], name="speech", start_s=0.5)[1].id
        s.change_clip(pid, c1, trim={"start_s": 0.1, "end_s": 0.8}, gain_db=-3.0)
        c2 = s.add_clip(pid, t2, [k2], name="music", start_s=0.0)[1].id
        s.change_clip(pid, c2, gain_db=4.5)
        self.source = a.put_bytes(wav_bytes(0.5, 500), "wav", name="source.wav")  # an input, not a take
        k_t1 = a.put_bytes(wav_bytes(0.5, 600), "wav", name="take1.wav")
        k_t2 = a.put_bytes(wav_bytes(0.5, 700), "wav", name="take2.wav", origin="made", plugin="acme.voice", inputs=[MISSING],
                           licence={"outputs": "unrestricted", "commercial_use": "no"})
        k_t3 = a.put_bytes(wav_bytes(0.5, 800), "wav", name="take3.wav", origin="made", plugin="acme.voice@1.2.0",
                           inputs=[self.source], weights=os.path.join(self.ws, "models", "w.safetensors"),
                           args={"prompt": "/Users/someone/voice.wav", "text": "hello"})
        takes = [k_t1, k_t2, k_t3]
        c3 = s.add_clip(pid, t3, [takes[0]], name="three takes")[1].id
        s.add_take(pid, c3, takes[1])
        s.add_take(pid, c3, takes[2], choose=False)
        s.add_clip(pid, t3, [k1], name="flow two", gap_s=0.3)
        self.takes, self.c3, self.k1, self.k2 = takes, c3, k1, k2
        return pid

    def write(self, pid, takes="all", name="p.vsproj"):
        return archive.write(pid, self.store, self.art, os.path.join(self.out, name), takes=takes)

    def hostile(self, entries, name="bad.vsproj"):
        path = os.path.join(self.ws, name)
        with zipfile.ZipFile(path, "w") as z:
            for n, data in entries:
                z.writestr(n, data if isinstance(data, bytes) else json.dumps(data))
        return path

    def minimal(self, extra=(), project=None, facts=None):
        wav = wav_bytes(0.2)
        k = sha(wav)
        project = project or {"schema": 1, "id": "p-aaaa", "name": "Hostile", "tracks": [{"id": "t1", "clips": ["c1"]}],
                              "clips": {"c1": {"id": "c1", "track": "t1", "takes": [k]}}}
        rec = {"key": k, "ext": "wav", "origin": "imported", "inputs": []}
        entries = [("archive.json", facts or {"format": 1}), ("project.json", project),
                   (f"artifacts/{k[:2]}/{k}.wav", wav), (f"artifacts/{k[:2]}/{k}.json", rec), *extra]
        return entries, k


class RoundTripTest(ArchiveCase):
    def test_round_trip_keeps_everything(self):
        pid = self.build()
        before = self.store.view(self.store.load(pid))
        facts = self.write(pid)
        path = facts["path"]
        self.assertTrue(path.endswith(".vsproj"))
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            for info in z.infolist():
                if info.filename.endswith(".wav"):
                    self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
            blob = b"".join(z.read(n) for n in names if n.endswith(".json"))
            rec3 = json.loads(z.read(f"artifacts/{self.takes[2][:2]}/{self.takes[2]}.json"))
            vrec = json.loads(z.read(f"artifacts/{self.video[:2]}/{self.video}.json"))
        self.assertIn("archive.json", names)
        self.assertIn("project.json", names)
        self.assertNotIn(self.ws.encode(), blob)
        self.assertNotIn(b"/Users/someone", blob)
        self.assertEqual(rec3["weights"], "models/w.safetensors")
        self.assertEqual(rec3["args"], {"prompt": "voice.wav", "text": "hello"})
        self.assertEqual(vrec["name"], "clip.mp4")
        self.assertIn("record.weights", facts["paths_treated"])
        # the input of take 3 is carried; the missing input of take 2 is only named
        self.assertIn(self.source, facts["artifacts"]["included"])
        self.assertEqual(facts["artifacts"]["named"], [MISSING])
        self.assertEqual(facts["counts"], {"tracks": 3, "clips": 4, "takes": 6, "artifacts": 7, "named": 1})
        self.assertEqual(facts["format"], 1)
        self.assertEqual([(e["id"], e["version"]) for e in facts["plugins"]], [("acme.voice", None), ("acme.voice", "1.2.0")])
        self.assertEqual(facts["plugins"][0]["licence"], [{"outputs": "unrestricted", "commercial_use": "no"}])
        self.assertEqual(facts["bytes"], sum(self.art.path(k).stat().st_size for k in facts["artifacts"]["included"]))

        # open it in another workspace: a new project equal to the original but for id and times
        other = os.path.join(self.ws, "other")
        art2 = ArtifactStore(other)
        store2 = ProjectStore(other, art2)
        new = archive.read(path, store2, art2)
        self.assertNotEqual(new, pid)
        after = store2.view(store2.load(new))
        self.assertEqual(comparable(after), comparable(before))
        self.assertEqual(after["name"], "Interview clean-up")
        self.assertEqual(art2.record(self.source)["name"], "source.wav")
        self.assertEqual(art2.record(self.takes[2])["inputs"], [self.source])
        self.assertEqual(art2.path(self.k1).read_bytes(), self.art.path(self.k1).read_bytes())
        self.assertFalse(art2.exists(MISSING))

    def test_chosen_leaves_other_takes_out(self):
        pid = self.build()
        facts = self.write(pid, takes="chosen")
        with zipfile.ZipFile(facts["path"]) as z:
            names = z.namelist()
        self.assertFalse(any(self.takes[0] in n for n in names))
        self.assertFalse(any(self.takes[2] in n for n in names))
        self.assertFalse(any(self.source in n for n in names))  # an input of an unchosen take goes with it
        self.assertTrue(any(self.takes[1] in n for n in names))
        self.assertEqual(facts["counts"]["takes"], 4)
        new = archive.read(facts["path"], self.store, self.art)
        c = self.store.view(self.store.load(new))["clips"][self.c3]
        self.assertEqual((c["takes"], c["chosen"]), ([self.takes[1]], 0))  # one take left, chosen
        orig = self.store.view(self.store.load(pid))["clips"][self.c3]
        self.assertEqual((c["start_s"], c["dur_s"]), (orig["start_s"], orig["dur_s"]))

    def test_same_archive_twice_two_projects_one_set_of_artifacts(self):
        pid = self.build()
        path = self.write(pid)["path"]
        other = os.path.join(self.ws, "other")
        art2 = ArtifactStore(other)
        store2 = ProjectStore(other, art2)
        a = archive.read(path, store2, art2)
        keys = art2.keys()
        b = archive.read(path, store2, art2)
        self.assertNotEqual(a, b)
        self.assertEqual(art2.keys(), keys)
        self.assertEqual(sorted(p.name for p in store2.list()), ["Interview clean-up", "Interview clean-up 2"])
        c = archive.read(path, store2, art2, name="Mine")
        self.assertEqual(store2.load(c).name, "Mine")

    def test_existing_artifact_keeps_the_stores_record(self):
        pid = self.build()
        path = self.write(pid)["path"]
        rec = self.art.record(self.k1)
        archive.read(path, self.store, self.art)
        self.assertEqual(self.art.record(self.k1), rec)
        self.assertEqual(len(self.store.list()), 2)

    def test_duplicate_shares_artifacts(self):
        pid = self.build()
        keys = self.art.keys()
        new = archive.duplicate(pid, self.store)
        self.assertNotEqual(new, pid)
        self.assertEqual(self.store.load(new).name, "Interview clean-up 2")
        self.assertEqual(comparable(self.store.view(self.store.load(new)))["clips"],
                         comparable(self.store.view(self.store.load(pid)))["clips"])
        self.assertEqual(self.art.keys(), keys)
        self.store.rename(new, "Copy")
        self.assertEqual(self.store.load(pid).name, "Interview clean-up")
        self.assertEqual(self.store.load(archive.duplicate(pid, self.store, "Named")).name, "Named")
        with self.assertRaises(ProjectError):
            archive.duplicate("p-nope", self.store)


class RefusalTest(ArchiveCase):
    def refused(self, path, words, **kw):
        before_keys = self.art.keys()
        before_projects = [p.id for p in self.store.list()]
        with self.assertRaises(archive.ArchiveError) as cm:
            archive.read(path, self.store, self.art, **kw)
        msg = str(cm.exception)
        self.assertIn(words, msg)
        self.assertTrue(msg.endswith("."), msg)
        self.assertEqual(self.art.keys(), before_keys)
        self.assertEqual([p.id for p in self.store.list()], before_projects)
        tmp = os.path.join(self.ws, "studio", "tmp")
        self.assertEqual(os.listdir(tmp) if os.path.isdir(tmp) else [], [])
        return msg

    def test_a_good_minimal_archive_opens(self):
        entries, k = self.minimal()
        pid = archive.read(self.hostile(entries), self.store, self.art)
        self.assertEqual(self.store.load(pid).clips["c1"].takes, [k])

    def test_not_an_archive(self):
        path = os.path.join(self.ws, "x.vsproj")
        with open(path, "wb") as f:
            f.write(b"hello")
        self.refused(path, "not a Kakapo project archive")
        self.refused(self.hostile([("readme.txt", b"hi")]), "not a Kakapo project archive")
        self.refused(self.hostile([("archive.json", b"{nope"), ("project.json", {})]), "not a Kakapo project archive")

    def test_newer_format(self):
        entries, _ = self.minimal(facts={"format": 2})
        self.refused(self.hostile(entries), "newer Kakapo (format 2)")

    def test_entry_leaving_the_archive(self):
        for bad in ("../evil.wav", "/etc/passwd", "artifacts/../../x", "C:\\x.wav", "a\\..\\b"):
            entries, _ = self.minimal(extra=[(bad, b"x")])
            self.refused(self.hostile(entries, name="leave.vsproj"), "path leaves it")

    def test_entry_too_large(self):
        entries, _ = self.minimal()
        self.refused(self.hostile(entries), "larger than the 1000-byte limit", max_entry=1000)

    def test_total_too_large(self):
        entries, _ = self.minimal(extra=[("pad1", b"0" * 6000), ("pad2", b"0" * 6000)])
        self.refused(self.hostile(entries), "unpacks to more than 15000 bytes", max_total=15000)

    def test_bytes_not_matching_key(self):
        entries, k = self.minimal()
        wav = entries[2][1]
        entries[2] = (entries[2][0], wav[:-2] + b"\x00\x01")
        self.refused(self.hostile(entries), f"artifact {k} does not match its key")

    def test_mismatch_after_a_good_artifact_leaves_nothing(self):
        entries, k = self.minimal()
        bad = wav_bytes(0.3, 900)
        kb = sha(bad)
        entries[1] = ("project.json", {"schema": 1, "id": "p-aaaa", "name": "H", "tracks": [{"id": "t1", "clips": ["c1", "c2"]}],
                                       "clips": {"c1": {"id": "c1", "track": "t1", "takes": [k]},
                                                 "c2": {"id": "c2", "track": "t1", "takes": [kb]}}})
        entries += [(f"artifacts/{kb[:2]}/{kb}.wav", bad[:-1] + b"\x07"), (f"artifacts/{kb[:2]}/{kb}.json", {"key": kb})]
        self.refused(self.hostile(entries), "does not match its key")

    def test_missing_artifact(self):
        entries, k = self.minimal()
        self.refused(self.hostile([e for e in entries if not e[0].endswith(".wav")]), f"artifact {k}, which the archive does not hold")
        project = {"schema": 1, "id": "p-aaaa", "name": "H", "reference": {"artifact": MISSING, "kind": "video", "name": "v"},
                   "tracks": [], "clips": {}}
        entries, _ = self.minimal(project=project)
        self.refused(self.hostile(entries), f"artifact {MISSING}, which the archive does not hold")

    def test_a_clip_placed_absurdly_far_out(self):
        wav = wav_bytes(0.2)
        k = sha(wav)
        for start, words in ((1e6, "longer than 24 hours"), (86400.5, "longer than 24 hours"), (-1, "not a number of seconds")):
            project = {"schema": 1, "id": "p-aaaa", "name": "Far", "tracks": [{"id": "t1", "clips": ["c1"]}],
                       "clips": {"c1": {"id": "c1", "track": "t1", "takes": [k], "placement": {"start_s": start}}}}
            entries, _ = self.minimal(project=project)
            self.refused(self.hostile(entries), words)
        # json writes Infinity, and Python's json reads it back
        entries, _ = self.minimal(project={"schema": 1, "id": "p-aaaa", "name": "Far", "tracks": [{"id": "t1", "clips": ["c1"]}],
                                           "clips": {"c1": {"id": "c1", "track": "t1", "takes": [k], "placement": {"start_s": float("inf")}}}})
        self.refused(self.hostile(entries), "not a number of seconds")


class ReceivedDecisionsTest(ArchiveCase):
    def test_what_the_sender_decided_is_not_kept(self):
        wav = wav_bytes(0.2)
        k = sha(wav)
        project = {"schema": 1, "id": "p-aaaa", "name": "Sent", "policy": "commercial-safe", "remote": True,
                   "attested": [{"condition": "acme.voice", "attested": "2026-12-05T10:00:00Z"}],
                   "tracks": [{"id": "t1", "clips": ["c1"]}], "clips": {"c1": {"id": "c1", "track": "t1", "takes": [k]}}}
        rec = {"key": k, "ext": "wav", "origin": "made", "plugin": "acme.voice", "inputs": [],
               "rights": {"basis": "mine", "note": "", "attested": "2026-12-05T10:00:00Z"}, "attested": ["acme.voice"],
               "licence": {"commercial_use": "yes", "outputs": "unrestricted", "verified": True}}
        entries = [("archive.json", {"format": 1}), ("project.json", project),
                   (f"artifacts/{k[:2]}/{k}.wav", wav), (f"artifacts/{k[:2]}/{k}.json", rec)]
        pid = archive.read(self.hostile(entries), self.store, self.art)
        got = self.art.record(k)
        self.assertNotIn("rights", got)
        self.assertNotIn("attested", got)
        self.assertIs(got["licence"]["verified"], False)
        self.assertEqual(got["licence"]["commercial_use"], "yes")  # the facts are kept, only not trusted
        p = self.store.load(pid)
        self.assertFalse(p.remote)
        self.assertNotIn("attested", p.extra)
        self.assertEqual(p.policy, "commercial-safe")
        from kakapo.runtime import policy

        self.assertFalse(policy.check_project(p, self.art)["ok"])  # the licence counts as unverified here

    def test_duplicate_keeps_them(self):
        p = self.store.create("Mine")
        p.remote = True
        p.extra["attested"] = [{"condition": "acme.voice", "attested": "2026-12-05T10:00:00Z"}]
        self.store.save(p)
        q = self.store.load(archive.duplicate(p.id, self.store))
        self.assertTrue(q.remote)
        self.assertEqual(q.extra["attested"], p.extra["attested"])


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class ArchiveApiTest(ArchiveCase):
    def setUp(self):
        super().setUp()
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from kakapo.studio import archive_api, projects_api

        app = FastAPI()
        app.include_router(projects_api.make_router(self.ws))
        app.include_router(archive_api.make_router(self.ws))
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        super().tearDown()

    def err(self, r, status):
        self.assertEqual(r.status_code, status, r.text)
        d = r.json()["detail"]
        self.assertIsInstance(d, str)
        self.assertTrue(d.endswith("."), d)

    def test_routes(self):
        pid = self.build()
        r = self.client.get(f"/api/projects/{pid}/archive?takes=all")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("Interview%20clean-up.vsproj", r.headers["content-disposition"])
        data = r.content
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(data)))
        self.assertEqual(os.listdir(os.path.join(self.ws, "studio", "tmp")), [])
        chosen = self.client.get(f"/api/projects/{pid}/archive?takes=chosen")
        self.assertLess(len(chosen.content), len(data))
        self.err(self.client.get(f"/api/projects/{pid}/archive?takes=some"), 400)
        self.err(self.client.get("/api/projects/p-nope/archive"), 404)

        r = self.client.post("/api/projects/open-archive", files={"file": ("x.vsproj", data)})
        self.assertEqual(r.status_code, 200, r.text)
        opened = r.json()
        self.assertEqual(opened["name"], "Interview clean-up 2")
        self.assertEqual(opened, self.client.get(f"/api/projects/{opened['id']}").json())
        self.assertEqual(comparable(opened) | {"name": "x"}, comparable(self.store.view(self.store.load(pid))) | {"name": "x"})
        self.err(self.client.post("/api/projects/open-archive", files={"file": ("x.vsproj", b"nope")}), 400)
        self.err(self.client.post("/api/projects/open-archive"), 400)

        r = self.client.post(f"/api/projects/{pid}/duplicate", json={"name": "Copy"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["name"], "Copy")
        self.assertEqual(r.json(), self.client.get(f"/api/projects/{r.json()['id']}").json())
        r = self.client.post(f"/api/projects/{pid}/duplicate")
        self.assertEqual(r.json()["name"], "Interview clean-up 3")
        self.err(self.client.post("/api/projects/p-nope/duplicate"), 404)
        self.err(self.client.post(f"/api/projects/{pid}/duplicate", content=b"[1]"), 400)


if __name__ == "__main__":
    unittest.main()
