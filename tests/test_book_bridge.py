"""A chapter opened as a project on the timeline (studio/book_bridge.py): a built book in a temporary workspace, the
project it becomes, its mixdown against the chapter export's own joining, "Your own chapter", and the two routes."""
import hashlib
import importlib.util
import os
import shutil
import unittest

import numpy as np
import soundfile as sf

from tests.helpers import WorkspaceCase, speech_engine

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
HAVE_FFMPEG = bool(shutil.which("ffmpeg"))  # the export's levelling measures loudness with ffmpeg
SR = 24000
BID = "0123456789ab"
PACE = {"gap_same": 0.45, "gap_change": 0.70}

# five lines, two voices; line 3 has no audio
LINES = [
    {"label": "NARRATOR", "voice": "Ann", "text": "Once upon a time there was a giant.", "amp": 0.05, "secs": 1.0, "volume": None},
    {"label": "Giant", "voice": "Bob", "text": "This is my own garden!", "amp": 0.2, "secs": 0.8, "volume": 3.0, "mood": "angry",
     "words": "loud, slow"},
    {"label": "NARRATOR", "voice": "Ann", "text": "The children ran away.", "amp": 0.2, "secs": 0.7, "volume": None, "skip": True},
    {"label": "NARRATOR", "voice": "Ann", "text": "He built a high wall.", "amp": 0.15, "secs": 0.9, "volume": None},
    {"label": "Giant", "voice": "Bob", "text": "Trespassers will be prosecuted.", "amp": 0.12, "secs": 1.1, "volume": -2.0, "take": 2},
]


def tone(path, secs, amp, freq, sr=SR):
    t = np.arange(int(round(secs * sr))) / sr
    sf.write(path, (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32), sr, subtype="PCM_16")


def tree_hashes(root):
    out = {}
    for d, _, files in os.walk(root):
        for f in files:
            p = os.path.join(d, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


def concat_list_audio(list_path):
    """What ffmpeg's concat demuxer joins: the files the list names, one after another (mono, at their own rate)."""
    parts = []
    with open(list_path) as f:
        for row in f:
            row = row.strip()
            if row.startswith("file '"):
                x, _ = sf.read(row[6:-1], dtype="float32", always_2d=True)
                parts.append(x[:, 0])
    return np.concatenate(parts)


class BuiltBook(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.cache = os.path.join(self.ws, "studio/cache")
        os.makedirs(self.cache)
        book = os.path.join(self.ws, "studio/books", BID)
        os.makedirs(os.path.join(book, "text"))
        os.makedirs(os.path.join(book, "state"))
        self.write_json(f"studio/books/{BID}/book.json", {
            "id": BID, "title": "The Selfish Giant", "author": "Oscar Wilde", "format": "txt", "lang": "en", "file": "giant.txt",
            "sha256": "0" * 64, "added": 0, "traditional": False, "simplify": False, "cover": None, "characters": {"Giant": "Bob"},
            "chapters": [{"n": 1, "title": "The Garden", "chars": 120, "kind": "body", "include": True},
                         {"n": 2, "title": "Silent", "chars": 20, "kind": "body", "include": True}]})
        for n in (1, 2):
            with open(os.path.join(book, "text", f"{n}.txt"), "w") as f:
                f.write("text")
        lines, results = [], {}
        for i, x in enumerate(LINES, 1):
            req = {"text": x["text"], "voice": x["voice"], "ref_id": f"{x['voice']}-1", "mood": x.get("mood") or "auto",
                   "volume": x["volume"], "gain_db": 0.0, "take": x.get("take", 0), "words": x.get("words")}
            key = f"k{i:015d}"
            line = {"label": x["label"], "voice": x["voice"], "text": x["text"], "mood": x.get("mood") or "auto", "req": req, "key": key}
            if x.get("words"):
                line["words"] = x["words"]
            lines.append(line)
            if not x.get("skip"):
                rel = f"studio/cache/line{i}.wav"
                tone(os.path.join(self.ws, rel), x["secs"], x["amp"], 220.0 * i)
                results[key] = {"path": rel, "dur": x["secs"], "secs": 0.5, "ref_id": req["ref_id"]}
        self.write_json(f"studio/books/{BID}/state/1.json", {"lines": lines, "results": results, "failures": {}, "checks": {}, "split": None})
        self.write_json(f"studio/books/{BID}/state/2.json", {"lines": lines[:2], "results": {}, "failures": {}, "checks": {}, "split": None})
        from kakapo.project.artifacts import ArtifactStore
        from kakapo.project.store import ProjectStore

        self.artifacts = ArtifactStore(self.ws)
        self.store = ProjectStore(self.ws, self.artifacts)

    def brought_in(self):
        """Every chapter's state file the fixture wrote, read in by the book once (as an older studio's would be: each
        becomes its chapter's project, the file gets the lines' ids); from then on reading the book changes nothing."""
        from kakapo import books

        for n in (1, 2):
            books.Shelf(self.ws).state(BID, n)

    def projects(self):
        """The projects the projects list shows: not the chapters' own."""
        return [p for p in self.store.list() if p.kind != "chapter"]


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class ChapterToProjectTest(BuiltBook):
    def open(self, **k):
        from kakapo.studio import book_bridge

        return book_bridge.chapter_project(self.ws, BID, 1, self.store, self.artifacts, pace=PACE, **k)

    def test_the_chapter_becomes_one_flow_track_of_speech_clips(self):
        self.brought_in()
        before = tree_hashes(os.path.join(self.ws, "studio/books"))
        got = self.open()
        self.assertEqual((got.clips, got.skipped), (4, 1))
        p = self.store.load(got.project)
        self.assertEqual((p.kind, p.sample_rate, p.channels, p.name), ("audiobook", SR, 2, "The Selfish Giant · The Garden"))
        self.assertEqual(len(p.tracks), 1)
        t = p.tracks[0]
        self.assertEqual((t.kind, t.layout, t.name), ("dialogue", "flow", "The Garden"))
        clips = [p.clips[c] for c in t.clips]
        self.assertEqual([c.kind for c in clips], ["speech"] * 4)
        self.assertEqual([c.payload["source"]["line"] for c in clips], [1, 2, 4, 5])
        self.assertEqual(clips[1].payload["source"], {"book": BID, "chapter": 1, "line": 2, "key": "k000000000000002"})
        self.assertEqual([c.payload["text"] for c in clips], [LINES[i]["text"] for i in (0, 1, 3, 4)])
        self.assertEqual({c.payload["lang"] for c in clips}, {"en"})
        self.assertEqual([c.payload["speaker"] for c in clips], ["NARRATOR", "Giant", "NARRATOR", "Giant"])
        self.assertEqual(clips[1].payload["voice"]["name"], "Bob")
        self.assertEqual(clips[1].payload["direction"], {"mood": "angry", "words": "loud, slow", "volume": 3.0})
        # the gap before each clip is the export's pause after the line before it (the skipped line is not there)
        self.assertEqual(clips[0].placement, {"after": None, "gap_s": 0.0})
        self.assertEqual([c.placement["gap_s"] for c in clips[1:]], [0.70, 0.70, 0.70])
        self.assertEqual(clips[2].placement["after"], clips[1].id)
        # each take: a legacy copy of the line's audio, with what the book recorded of how it was made
        for c, i in zip(clips, (1, 2, 4, 5)):
            rec = self.artifacts.record(c.take)
            self.assertEqual((rec["origin"], rec["sample_rate"]), ("legacy", SR))
            self.assertEqual(rec["args"]["voice"], LINES[i - 1]["voice"])
            with open(self.artifacts.path(c.take), "rb") as a, open(os.path.join(self.ws, f"studio/cache/line{i}.wav"), "rb") as b:
                self.assertEqual(a.read(), b.read())
        self.assertEqual(self.artifacts.record(clips[3].take)["args"]["take"], 2)
        self.assertEqual(self.artifacts.record(clips[3].take)["args"]["request"]["volume"], -2.0)
        # the level gains the export gives
        from kakapo.tts import joining

        files = [os.path.join(self.ws, f"studio/cache/line{i}.wav") for i in (1, 2, 4, 5)]
        want = joining.level_gains(files, [0.0, 3.0, 0.0, -2.0])
        self.assertEqual([c.gain_db for c in clips], want)
        self.assertTrue(any(want), "the fixture's lines should need levelling")
        self.assertEqual(tree_hashes(os.path.join(self.ws, "studio/books")), before)

    def test_the_mixdown_is_the_exports_joining(self):
        from kakapo.project import mixdown
        from kakapo.tts import joining

        got = self.open()
        p = self.store.load(got.project)
        files = [os.path.join(self.ws, f"studio/cache/line{i}.wav") for i in (1, 2, 4, 5)]
        voices = ["Ann", "Bob", "Ann", "Bob"]
        gains = joining.level_gains(files, [0.0, 3.0, 0.0, -2.0])
        lst = joining.write_concat_list(files, joining.line_gaps(voices, PACE), os.path.join(self.cache, "x.txt"), self.cache, gains)
        want = concat_list_audio(lst)
        m = mixdown.mix(p, self.artifacts, channels=1, apply_limit=False)
        self.assertEqual(m.sample_rate, SR)
        self.assertEqual(len(m.audio), len(want))
        # the export's levelled copies are written as 16-bit: the same audio to within a step of that
        self.assertLess(float(np.abs(m.audio[:, 0] - want).max()), 2.0 / 32768)
        stereo = mixdown.mix(p, self.artifacts)
        self.assertEqual(stereo.audio.shape, (len(want), 2))

    def test_opening_again_makes_a_second_project(self):
        a, b = self.open(), self.open(name="Second go")
        self.assertNotEqual(a.project, b.project)
        self.assertEqual(self.store.load(b.project).name, "Second go")
        self.assertEqual(len(self.projects()), 2)
        self.assertEqual(self.store.load(a.project).tracks[0].clips, self.store.load(b.project).tracks[0].clips)

    def test_the_short_form_returns_the_id(self):
        from kakapo.studio import book_bridge

        pid = book_bridge.chapter_to_project(self.ws, BID, 1, self.store, self.artifacts)
        self.assertTrue(self.store.exists(pid))

    def test_a_chapter_without_audio_or_a_missing_one_is_refused_plainly(self):
        from kakapo.studio import book_bridge

        with self.assertRaises(book_bridge.BridgeError) as e:
            book_bridge.chapter_project(self.ws, BID, 2, self.store, self.artifacts)
        self.assertEqual(e.exception.status, 409)
        self.assertIn("no lines with audio", str(e.exception))
        for bid, n in ((BID, 9), ("ffffffffffff", 1), ("../etc", 1)):
            with self.assertRaises(book_bridge.BridgeError) as e:
                book_bridge.chapter_project(self.ws, bid, n, self.store, self.artifacts)
            self.assertEqual(e.exception.status, 404)
        self.assertEqual(self.projects(), [])  # nothing half-made is left behind


def own_lines(ws):
    """Your own chapter as the page keeps it (localStorage "studio.own"): the line's own fields, the audio in res."""
    out = []
    for i, x in enumerate(LINES, 1):
        line = {"label": x["label"], "voice": x["voice"], "text": x["text"], "mood": x.get("mood") or "auto", "volume": x["volume"], "gain": 0,
                "ref_id": None, "res": None if x.get("skip") else {"path": f"studio/cache/line{i}.wav", "dur": x["secs"], "ref_id": "r"}}
        out.append(line)
    return out


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class OwnChapterTest(BuiltBook):
    def test_your_own_chapter_becomes_a_project(self):
        from kakapo.project import mixdown
        from kakapo.studio import book_bridge

        got = book_bridge.own_to_project(self.ws, own_lines(self.ws), self.store, self.artifacts, pace=PACE)
        self.assertEqual((got.clips, got.skipped), (4, 1))
        p = self.store.load(got.project)
        self.assertEqual(p.name, "Your own chapter · Once upon a time there w")
        clips = [p.clips[c] for c in p.tracks[0].clips]
        self.assertEqual(clips[0].payload["source"], {"own": "own", "line": 1, "key": None})
        self.assertEqual(clips[1].payload["direction"], {"mood": "angry", "volume": 3.0})
        book = book_bridge.chapter_project(self.ws, BID, 1, self.store, self.artifacts, pace=PACE)
        bp = self.store.load(book.project)
        self.assertEqual([c.gain_db for c in clips], [bp.clips[c].gain_db for c in bp.tracks[0].clips])
        a = mixdown.mix(p, self.artifacts, channels=1, apply_limit=False).audio
        b = mixdown.mix(bp, self.artifacts, channels=1, apply_limit=False).audio
        self.assertTrue(np.array_equal(a, b))

    def test_failed_copy_can_be_retried_without_leaving_a_partial_project(self):
        from kakapo.project.model import ProjectError
        from kakapo.studio import book_bridge

        lines = own_lines(self.ws)
        lines[3]["gain"] = 80
        with self.assertRaisesRegex(ProjectError, "gain"):
            book_bridge.own_to_project(self.ws, lines, self.store, self.artifacts)
        self.assertEqual(self.projects(), [])

        lines[3]["gain"] = 0
        got = book_bridge.own_to_project(self.ws, lines, self.store, self.artifacts)
        self.assertEqual([p.id for p in self.projects()], [got.project])
        self.assertEqual(len(self.store.load(got.project).clips), 4)

    def test_audio_outside_the_workspace_is_not_taken(self):
        from kakapo.studio import book_bridge

        lines = own_lines(self.ws)
        for x in lines:
            if x["res"]:
                x["res"]["path"] = "../../" + x["res"]["path"]
        with self.assertRaises(book_bridge.BridgeError):
            book_bridge.own_to_project(self.ws, lines, self.store, self.artifacts)


@unittest.skipUnless(HAVE_WEB and HAVE_FFMPEG, "needs fastapi, httpx and ffmpeg")
class RoutesTest(BuiltBook):
    def test_the_two_routes_through_the_studio(self):
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.brought_in()
        before = tree_hashes(os.path.join(self.ws, "studio/books"))
        engine = speech_engine(self)
        try:
            with TestClient(server.create_app(engine)) as client:
                r = client.post(f"/api/books/{BID}/chapters/1/project")
                self.assertEqual(r.status_code, 200, r.text)
                body = r.json()
                self.assertEqual((body["clips"], body["skipped"]), (4, 1))
                v = client.get(f"/api/projects/{body['project']}").json()
                self.assertEqual(v["kind"], "audiobook")
                self.assertEqual(len(v["tracks"][0]["clips"]), 4)
                starts = [v["clips"][c]["start_s"] for c in v["tracks"][0]["clips"]]
                self.assertAlmostEqual(starts[1], 1.0 + engine.pace["gap_change"], places=4)

                r = client.post(f"/api/books/{BID}/chapters/1/project", json={"name": "Mine"})
                self.assertEqual(client.get(f"/api/projects/{r.json()['project']}").json()["name"], "Mine")

                r = client.post(f"/api/books/{BID}/chapters/2/project")
                self.assertEqual(r.status_code, 409)
                self.assertEqual(set(r.json()), {"detail"})
                self.assertIn("no lines with audio", r.json()["detail"])
                self.assertEqual(client.post(f"/api/books/{BID}/chapters/7/project").status_code, 404)
                self.assertEqual(client.post("/api/books/nope/chapters/1/project").status_code, 404)

                r = client.post("/api/own/project", json={"lines": own_lines(self.ws), "mode": "sample"})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual((r.json()["clips"], r.json()["skipped"]), (4, 1))
                self.assertTrue(client.get(f"/api/projects/{r.json()['project']}").json()["name"].startswith("Sample chapter"))
                bad = client.post("/api/own/project", json={"lines": "nope"})
                self.assertEqual(bad.status_code, 400)
                self.assertIn("detail", bad.json())
                none = client.post("/api/own/project", json={"lines": [{"text": "x", "voice": "Ann", "res": None}]})
                self.assertEqual(none.status_code, 409)
                self.assertEqual(client.post("/api/own/project", content=b"[1]").status_code, 400)
        finally:
            engine.close()
        self.assertEqual(tree_hashes(os.path.join(self.ws, "studio/books")), before)


if __name__ == "__main__":
    unittest.main()
