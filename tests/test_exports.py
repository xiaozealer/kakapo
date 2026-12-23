"""The exported audio in one place (exports.py) and the studio's routes for it."""
import importlib.util
import json
import os
import shutil
import sys
import time
import unittest
import zipfile
from unittest import mock

from kakapo import exports
from tests.helpers import WorkspaceCase, clip, speech_engine

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
BOOK = "0123456789ab"


class Shelf:
    """A stand-in for books.Shelf with one book of two chapters; chapter 2 counts as changed since its export."""

    def __init__(self, root):
        self.dir = os.path.join(root, "studio/books")
        self.lines = {1: [], 2: []}

    def path(self, bid, *rest):
        return os.path.join(self.dir, bid, *rest)

    def ids(self):
        return [BOOK]

    def get(self, bid):
        return {"id": bid, "title": "测试之书", "author": "某作者"}

    def shown(self, book):
        return book

    def progress(self, bid, n):
        if n not in self.lines:
            raise KeyError(n)
        return {"exported": None if n == 2 else f"{n:03d} x.mp3"}

    def view(self, bid, n):
        return self.lines[n], {}


class LibraryTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.shelf = Shelf(self.ws)
        self.lib = exports.Library(self.ws, self.shelf, gaps=lambda voices: [0.5] * (len(voices) - 1))

    def file(self, rel, data=b"mp3"):
        path = os.path.join(self.ws, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def test_titles_become_file_names(self):
        self.assertEqual(exports.safe_title('  a/b:c*?"<>|\n d.  '), "a_b_c______ d")
        self.assertEqual((exports.safe_title(""), exports.safe_title(None), exports.safe_title("..")), ("", "", ""))
        self.assertEqual(len(exports.safe_title("长" * 200)), exports.TITLE_MAX)

    def test_the_file_manager_is_asked_as_each_system_does(self):
        f = self.file("studio/exports/a.mp3")
        none = lambda name: None
        self.assertEqual(exports.reveal_command(f, "darwin", none), ["open", "-R", f])  # the file, selected in its folder
        self.assertEqual(exports.reveal_command(os.path.dirname(f), "darwin", none), ["open", os.path.dirname(f)])
        self.assertEqual(exports.reveal_command(f, "linux", lambda name: name == "xdg-open" and "/usr/bin/xdg-open"), ["xdg-open", os.path.dirname(f)])
        self.assertEqual(exports.reveal_command(f, "linux", lambda name: "/bin/" + name)[-1], os.path.dirname(f))  # WSL: Explorer, by the Windows path
        self.assertIsNone(exports.reveal_command(f, "linux", none))

    def test_a_chapter_pasted_into_the_studio_is_kept_under_its_title(self):
        day = time.mktime((2026, 11, 30, 12, 0, 0, 0, 0, -1))
        a = self.lib.keep(self.file("studio/cache/export_1.mp3", b"one"), "k1", "那天夜里，风很大", now=day)
        self.assertEqual(os.path.relpath(a, self.ws), "studio/exports/那天夜里，风很大 2026-11-30.mp3")
        self.assertFalse(os.path.exists(os.path.join(self.ws, "studio/cache/export_1.mp3")))  # moved out of the cache
        again = self.lib.keep(self.file("studio/cache/export_1.mp3", b"one again"), "k1", "另一个名字", now=day)
        self.assertEqual(again, a)  # the same audio exported again takes the place of its file
        b = self.lib.keep(self.file("studio/cache/export_2.mp3", b"two"), "k2", "那天夜里，风很大", now=day)
        self.assertEqual(os.path.basename(b), "那天夜里，风很大 2026-11-30 (2).mp3")  # other audio: another file
        c = self.lib.keep(self.file("studio/cache/export_3.mp3"), "k3", "", kind="edited", now=day)
        self.assertEqual(os.path.basename(c), "Edited audio 2026-11-30.mp3")
        other = self.lib.other()
        self.assertEqual(sorted((e["title"], e["kind"], e["rename"]) for e in other),
                         [("Edited audio", "edited", True), ("那天夜里，风很大", "chapter", True), ("那天夜里，风很大", "chapter", True)])
        self.assertTrue(all(e["id"].startswith("x-") and e["file"].startswith(self.lib.kept) for e in other))

    def test_a_kept_export_is_renamed_and_deleted(self):
        a = self.lib.keep(self.file("studio/cache/e.mp3"), "k1", "旧名")
        self.file("studio/exports/新名.mp3", b"taken")  # a file put there by hand: listed too, and its name is not taken over
        eid = next(e["id"] for e in self.lib.other() if e["file"] == a)
        new = self.lib.rename(eid, "新名")
        self.assertEqual((new["name"], new["title"], os.path.exists(a)), ("新名 (2).mp3", "新名", False))
        with self.assertRaises(KeyError):
            self.lib.find(eid)  # the old address is gone with the old name
        with self.assertRaises(ValueError):
            self.lib.rename(new["id"], " .. ")
        self.lib.delete(new["id"])
        self.assertEqual([e["name"] for e in self.lib.other()], ["新名.mp3"])
        with open(self.lib.index_path) as f:
            self.assertEqual(json.load(f), {})
        for bad in ("x-000000000000", "../../etc/passwd", "b-0123456789ab-9", "b-ffffffffffff-1", ""):
            with self.assertRaises(KeyError):
                self.lib.find(bad)

    def test_a_projects_mixdowns_are_listed_under_their_project(self):
        """A project's mixdown (WAV or MP3) has its licence note beside it, which names the project: listed per project,
        newest first, renamed and deleted with its note."""
        def mix(name, pid, pname, t):
            path = self.file(f"studio/exports/{name}")
            self.file(f"studio/exports/{name}.licence.json", json.dumps({"project": pid, "name": pname, "file": name}).encode())
            os.utime(path, (t, t))
            return path
        mix("访谈 2026-12-07.wav", "p-1", "访谈", 100)
        mix("访谈 2026-12-08.mp3", "p-1", "访谈 定稿", 300)
        mix("Night 2026-12-08.wav", "p-2", "Night", 200)
        self.lib.keep(self.file("studio/cache/e.mp3"), "k1", "章节")
        other = self.lib.other()
        self.assertEqual(sorted((e["name"], e["kind"]) for e in other if e["kind"] == "project"),
                         [("Night 2026-12-08.wav", "project"), ("访谈 2026-12-07.wav", "project"), ("访谈 2026-12-08.mp3", "project")])
        groups = self.lib.projects()
        self.assertEqual([(g["project"], [e["name"] for e in g["items"]]) for g in groups],
                         [({"id": "p-1", "name": "访谈 定稿"}, ["访谈 2026-12-08.mp3", "访谈 2026-12-07.wav"]), ({"id": "p-2", "name": "Night"}, ["Night 2026-12-08.wav"])])
        e = next(e for e in other if e["name"] == "访谈 2026-12-07.wav")
        new = self.lib.rename(e["id"], "访谈 初稿")
        self.assertEqual((new["name"], new["kind"], new["project"]), ("访谈 初稿.wav", "project", "p-1"))
        kept = os.listdir(self.lib.kept)
        self.assertIn("访谈 初稿.wav.licence.json", kept)
        self.assertNotIn("访谈 2026-12-07.wav.licence.json", kept)
        self.lib.delete(new["id"])
        self.assertFalse({"访谈 初稿.wav", "访谈 初稿.wav.licence.json"} & set(os.listdir(self.lib.kept)))
        self.assertEqual([len(g["items"]) for g in self.lib.projects()], [1, 1])

    def test_what_the_commands_made_is_listed_and_keeps_its_name(self):
        self.file("deliverables/story.mp3")
        self.file("deliverables/story_lines.json", b"{}")
        (e,) = self.lib.other()
        self.assertEqual((e["kind"], e["title"], e["rename"], e["id"][:2]), ("speak", "story", False, "d-"))
        with self.assertRaises(ValueError):
            self.lib.rename(e["id"], "other")
        self.lib.delete(e["id"])
        self.assertEqual(os.listdir(os.path.join(self.ws, "deliverables")), ["story_lines.json"])  # only the MP3 goes

    def test_a_books_chapters_are_listed_in_order_with_what_changed_since(self):
        for name in ("002 第二章 山路.mp3", "001 第一章 出发.mp3", ".1.json", "notes.txt"):
            self.file(f"studio/books/{BOOK}/export/{name}", b"{}" if name.endswith("json") else b"mp3")
        (b,) = self.lib.books()
        self.assertEqual((b["book"]["title"], b["folder"]), ("测试之书", self.shelf.path(BOOK, "export")))
        self.assertEqual([(e["id"], e["title"], e["chapter"], e["stale"], e["rename"]) for e in b["items"]],
                         [(f"b-{BOOK}-1", "第一章 出发", 1, False, False), (f"b-{BOOK}-2", "第二章 山路", 2, True, False)])
        out = self.lib.zip(BOOK, os.path.join(self.ws, "all.zip"))
        with zipfile.ZipFile(out) as z:
            self.assertEqual(z.namelist(), ["001 第一章 出发.mp3", "002 第二章 山路.mp3"])
        self.lib.delete(f"b-{BOOK}-1")
        self.assertEqual(sorted(os.listdir(self.shelf.path(BOOK, "export"))), ["002 第二章 山路.mp3", "notes.txt"])  # the MP3 and its note
        del self.shelf.lines[2]  # the chapter is gone from the book: its MP3 stays listed
        self.assertEqual([e["stale"] for e in self.lib.books()[0]["items"]], [True])

    def test_where_each_line_starts_in_a_chapters_export(self):
        import numpy as np
        import soundfile as sf

        lines = []
        for k, (voice, secs) in enumerate((("NARRATOR", 1.0), ("阿明", 2.0), ("NARRATOR", 0.5))):
            wav = self.file(f"studio/cache/l{k}.wav")
            sf.write(wav, np.zeros(int(8000 * secs), dtype=np.float32), 8000)
            lines.append({"voice": voice, "label": "老王" if voice == "阿明" else voice, "text": f"第{k}句", "res": {"path": f"studio/cache/l{k}.wav"}})
        want = [{"start": 0.0, "voice": "NARRATOR", "text": "第0句"}, {"start": 1.5, "voice": "老王", "text": "第1句"}, {"start": 4.0, "voice": "NARRATOR", "text": "第2句"}]
        self.assertEqual(exports.line_starts([os.path.join(self.ws, x["res"]["path"]) for x in lines], [0.5, 0.5], lines), want)
        self.shelf.lines[1] = lines + [{"voice": "NARRATOR", "text": "no audio yet", "res": None}]
        for n in (1, 2):
            self.file(f"studio/books/{BOOK}/export/{n:03d} x.mp3")
        one, two = self.lib.books()[0]["items"]
        self.assertEqual((one["lines"], two["lines"]), (True, False))  # an export made before the starts were saved: known while it is up to date
        self.assertEqual(self.lib.lines(one["id"]), want)
        self.assertIsNone(self.lib.lines(two["id"]))
        self.file(f"studio/books/{BOOK}/export/.2.json", json.dumps({"files": [], "lines": want[:1]}).encode())
        self.assertEqual((self.lib.books()[0]["items"][1]["lines"], self.lib.lines(two["id"])), (True, want[:1]))  # saved with the export: also when out of date
        os.remove(os.path.join(self.ws, "studio/cache/l1.wav"))
        self.assertIsNone(self.lib.lines(one["id"]))  # a line's audio is gone: not known


@unittest.skipUnless(HAVE_WEB and shutil.which("ffmpeg"), "needs fastapi, httpx and ffmpeg")
class ExportsApiTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": [clip("m1")]})
        self.server = server
        self.engine = speech_engine(self, start=True)
        self.addCleanup(self.engine.close)
        no_llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        no_llm.start()
        self.addCleanup(no_llm.stop)
        self.app = server.create_app(self.engine, line_checker=None)
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8770", client=("127.0.0.1", 50000))  # a page opened on the computer the studio runs on
        self.addCleanup(self.client.close)

    def book_with_an_exported_chapter(self):
        from tests.test_books import epub

        with open(epub(self.ws), "rb") as f:
            b = self.client.post("/api/books", files={"file": ("b.epub", f, "application/octet-stream")}).json()
        lines = [{"label": "NARRATOR", "voice": "NARRATOR", "text": "天亮了。", "mood": "auto", "req": {"text": "天亮了。", "voice": "NARRATOR"}},
                 {"label": "老王", "voice": "阿明", "text": "“走吧。”", "mood": "auto", "req": {"text": "“走吧。”", "voice": "阿明"}}]
        self.client.put(f"/api/books/{b['id']}/chapters/1/lines", json={"lines": lines})
        self.client.post("/api/books/run", json={"book": b["id"], "chapters": [1], "steps": ["generate", "export"]})
        for _ in range(500):
            v = self.client.get("/api/books/job").json()
            if v["state"] != "running" and not v["queue"]:
                break
            time.sleep(0.02)
        self.assertEqual(v["state"], "done")
        return b

    def run_the_job(self, b):
        self.client.post("/api/books/run", json={"book": b["id"], "chapters": [1], "steps": ["generate", "export"]})
        for _ in range(500):
            v = self.client.get("/api/books/job").json()
            if v["state"] != "running" and not v["queue"]:
                break
            time.sleep(0.02)
        self.assertEqual(v["state"], "done")

    def test_a_job_exports_the_chapter_with_its_music_and_sounds(self):
        from tests.test_chapter_strip import band, decode, wav_bytes

        b = self.book_with_an_exported_chapter()
        mp3 = os.path.join(self.ws, "studio/books", b["id"], "export", "001 第一章 出发.mp3")
        alone = decode(mp3)
        p = self.client.post(f"/api/books/{b['id']}/chapters/1/extras").json()
        r = self.client.post(f"/api/projects/{p['id']}/import", data={"track": p["tracks"][0]["id"], "start_s": "0"},
                             files={"file": ("bed.wav", wav_bytes(0.5, 3000.0, 0.2), "audio/wav")})
        self.assertEqual(r.status_code, 200, r.text)
        self.run_the_job(b)  # Generate All with every line made: the Export step alone
        mixed = decode(mp3)
        self.assertGreater(band(mixed, 44100, 2900, 3100), 100 * band(alone, 44100, 2900, 3100) + 1e-6, "the music is in the job's MP3")
        with open(os.path.join(self.ws, "studio/books", b["id"], "export", ".1.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["mix"], p["id"])
        (e,) = self.client.get("/api/exports").json()["books"][0]["items"]
        self.assertFalse(e["stale"])

    def test_a_books_export_is_listed_played_found_by_line_zipped_and_deleted(self):
        self.assertEqual(self.client.get("/api/exports").json() | {"reveal": None}, {"books": [], "projects": [], "other": [], "reveal": None})
        b = self.book_with_an_exported_chapter()
        (shown,) = self.client.get("/api/exports").json()["books"]
        (e,) = shown["items"]
        self.assertEqual((shown["book"]["id"], shown["book"]["title"], e["id"], e["name"], e["stale"], e["lines"]),
                         (b["id"], "测试之书", f"b-{b['id']}-1", "001 第一章 出发.mp3", False, True))
        self.assertEqual(self.client.get(e["url"], headers={"Range": "bytes=0-99"}).status_code, 206)  # the player seeks in it
        lines = self.client.get(f"/api/exports/{e['id']}/lines").json()["lines"]
        self.assertEqual([(x["voice"], x["text"]) for x in lines], [("NARRATOR", "天亮了。"), ("老王", "“走吧。”")])
        self.assertEqual(lines[0]["start"], 0.0)
        ch = self.client.get(f"/api/books/{b['id']}/chapters/1").json()
        first = ch["lines"][0]["res"]["dur"]
        self.assertAlmostEqual(lines[1]["start"], first + 0.7, delta=0.05)  # after the first line and the voice-change pause
        # a line changes: the export stays listed, marked, and still knows its own lines
        changed = [dict(ch["lines"][0], text="天黑了。", req={"text": "天黑了。", "voice": "NARRATOR"}, res=None), ch["lines"][1]]
        self.client.put(f"/api/books/{b['id']}/chapters/1/lines", json={"lines": changed})
        (stale,) = self.client.get("/api/exports").json()["books"][0]["items"]
        self.assertEqual((stale["stale"], stale["lines"]), (True, True))
        self.assertEqual(self.client.get(f"/api/exports/{e['id']}/lines").json()["lines"][0]["text"], "天亮了。")
        z = self.client.get(f"/api/exports/book/{b['id']}/zip")
        self.assertEqual((z.status_code, z.headers["content-type"]), (200, "application/zip"))
        with open(os.path.join(self.ws, "got.zip"), "wb") as f:
            f.write(z.content)
        with zipfile.ZipFile(os.path.join(self.ws, "got.zip")) as got:
            self.assertEqual(got.namelist(), ["001 第一章 出发.mp3"])
        with mock.patch.object(self.server.exports, "reveal_command", return_value=[sys.executable, "-c", "pass"]) as cmd:
            self.assertTrue(self.client.post("/api/exports/reveal", json={"id": e["id"]}).json()["ok"])
            self.assertEqual(cmd.call_args[0][0], e["file"])
            self.assertTrue(self.client.post("/api/exports/reveal", json={"book": b["id"]}).json()["ok"])
            self.assertEqual(cmd.call_args[0][0], shown["folder"])
            self.assertEqual(self.client.post("/api/exports/reveal", json={"id": "x-nope"}).status_code, 404)
            from fastapi.testclient import TestClient
            with TestClient(self.app, client=("10.0.0.7", 50000)) as far:  # a page on another computer cannot open windows on this one
                self.assertEqual(far.post("/api/exports/reveal", json={"id": e["id"]}).status_code, 403)
        with mock.patch.object(self.server.exports, "reveal_command", return_value=None):
            self.assertEqual(self.client.post("/api/exports/reveal", json={"id": e["id"]}).status_code, 501)
        self.assertEqual(self.client.post(f"/api/exports/{e['id']}/rename", json={"title": "x"}).status_code, 400)  # named after its chapter
        self.assertTrue(self.client.delete(f"/api/exports/{e['id']}").json()["ok"])
        self.assertEqual(self.client.get("/api/exports").json()["books"], [])
        self.assertEqual(self.client.delete(f"/api/exports/{e['id']}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/exports/book/{b['id']}/zip").status_code, 404)
        self.assertEqual(len(self.client.get(f"/api/books/{b['id']}/chapters/1").json()["lines"]), 2)  # the chapter and its lines stay

    def test_a_pasted_chapters_export_is_kept_listed_renamed_and_deleted(self):
        paths = [self.client.post("/api/tts", json={"text": t, "voice": "NARRATOR"}).json()["path"] for t in ("第一句。", "第二句。")]
        body = {"paths": paths, "voices": ["NARRATOR", "NARRATOR"], "asked": [0, 0], "title": "那天夜里:风很大", "kind": "chapter"}
        r = self.client.post("/api/export", json=body).json()
        self.assertRegex(r["name"], r"^那天夜里_风很大 \d{4}-\d\d-\d\d\.mp3$")
        self.assertEqual(self.client.get(r["url"]).status_code, 200)
        self.assertEqual(self.client.post("/api/export", json=body).json()["name"], r["name"])  # the same lines again: the same file
        edited = self.client.post("/api/export", json={"paths": paths[:1], "voices": [""], "title": "访谈", "kind": "edited"}).json()
        other = self.client.get("/api/exports").json()["other"]
        self.assertEqual(sorted((e["title"], e["kind"]) for e in other), [("访谈", "edited"), ("那天夜里_风很大", "chapter")])
        self.assertEqual(self.client.get("/api/exports").json()["projects"], [], "no project was mixed down")
        self.assertTrue(all(os.path.dirname(e["file"]) == os.path.join(self.ws, "studio/exports") for e in other))
        eid = next(e["id"] for e in other if e["name"] == edited["name"])
        new = self.client.post(f"/api/exports/{eid}/rename", json={"title": "访谈 第一段"}).json()
        self.assertEqual((new["name"], new["title"], self.client.get(new["url"]).status_code), ("访谈 第一段.mp3", "访谈 第一段", 200))
        self.assertEqual(self.client.post(f"/api/exports/{new['id']}/rename", json={"title": "  "}).status_code, 400)
        self.assertTrue(self.client.delete(f"/api/exports/{new['id']}").json()["ok"])
        self.assertEqual([e["kind"] for e in self.client.get("/api/exports").json()["other"]], ["chapter"])
        # a page from before the Exports view sends no title: its MP3 stays in the cache and is not listed
        old = self.client.post("/api/export", json={"paths": paths, "voices": ["NARRATOR", "NARRATOR"]}).json()
        self.assertEqual((old["name"], len(self.client.get("/api/exports").json()["other"])), ("audiobook_chapter.mp3", 1))


if __name__ == "__main__":
    unittest.main()
