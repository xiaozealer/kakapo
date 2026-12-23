"""The record of takes (kakapo/feedback.py): what the studio writes when a line is made, made again, checked and
exported; that it stays out of what makes a line; and that it can be turned off."""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import time
import unittest
from unittest import mock

from kakapo import feedback
from kakapo.studio.page import read_page
from tests.helpers import WorkspaceCase, clip, speech_engine

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
REQ = {"text": " 走吧。 ", "voice": "阿明", "ref_id": None, "mood": "auto", "speed": 1.0, "delivery_id": None, "delivery_strength": None,
       "mood_strength": None, "gain_db": 0.0, "mood2": None, "mood_mix": 0.0, "pitch": None, "volume": None, "hold": 1.0, "sound": "none",
       "take": 0, "words": None, "replaces": None}


def res(path, **more):
    return {"path": path, "dur": 1.5, "secs": 0.4, "cached": False, "ref_id": "m1", "composed": None, **more}


class RecordTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.rec = feedback.Record(self.ws, on=True, now=lambda: 100.0)

    def events(self):
        return feedback.read(self.rec.path)

    def test_a_take_is_written_with_what_was_asked_and_nothing_that_was_left_alone(self):
        self.assertTrue(self.rec.take(dict(REQ, mood="angry", mood_strength=0.6), res("studio/cache/a.wav"), "2.0", "page", 0.8))
        self.assertEqual(self.rec.path, os.path.join(self.ws, "studio", "feedback", "takes.jsonl"))
        self.assertEqual(self.events(), [{"e": "take", "ts": 100.0, "path": "studio/cache/a.wav", "model": "2.0", "by": "page", "cached": False,
                                          "text": "走吧。", "voice": "阿明", "ref_id": "m1", "asked": {"mood": "angry", "mood_strength": 0.6},
                                          "dur": 1.5, "secs": 0.4, "strength": 0.8}])

    def test_the_words_the_model_was_told_and_the_take_it_replaces(self):
        self.rec.take(dict(REQ, words="低声", take=2, replaces="studio/cache/a.wav"),
                      res("studio/cache/b.wav", composed={"words": "略微低声", "word": None}), "voxcpm2", "page")
        e = self.events()[0]
        self.assertEqual((e["replaces"], e["told"], e["asked"]), ("studio/cache/a.wav", "略微低声", {"words": "低声", "take": 2}))

    def test_a_take_does_not_replace_itself_and_a_cached_one_is_written_once(self):
        self.rec.take(dict(REQ), res("studio/cache/a.wav"), "2.0")
        self.assertFalse(self.rec.take(dict(REQ, replaces="studio/cache/a.wav"), res("studio/cache/a.wav", cached=True), "2.0"))  # asked again, the same came back
        self.assertFalse(self.rec.take(dict(REQ), res("studio/cache/a.wav", cached=True), "2.0"))  # the page was opened again
        self.assertTrue(self.rec.take(dict(REQ, replaces="studio/cache/b.wav"), res("studio/cache/a.wav", cached=True), "2.0"))  # gone back to
        got = self.events()
        self.assertEqual([(e["path"], e.get("replaces"), e["cached"]) for e in got],
                         [("studio/cache/a.wav", None, False), ("studio/cache/a.wav", "studio/cache/b.wav", True)])
        other = feedback.Record(self.ws, on=True)  # another run of the studio: what it finds in the cache it writes once
        self.assertTrue(other.take(dict(REQ), res("studio/cache/a.wav", cached=True), "2.0"))
        self.assertFalse(other.take(dict(REQ), res("studio/cache/a.wav", cached=True), "2.0"))

    def test_checks_and_exports(self):
        self.assertFalse(self.rec.heard("studio/cache/a.wav", None))  # a line the check could not hear
        self.rec.heard("studio/cache/a.wav", {"cer": 0.25, "heard": "走八", "extra": 0})
        self.assertFalse(self.rec.kept([]))
        self.rec.kept(["studio/cache/a.wav", "studio/cache/b.wav"], "book", "chapter", "出发", "abc", 1)
        self.assertEqual(self.events(), [{"e": "heard", "ts": 100.0, "path": "studio/cache/a.wav", "cer": 0.25, "heard": "走八", "extra": 0},
                                         {"e": "kept", "ts": 100.0, "by": "book", "kind": "chapter", "title": "出发", "book": "abc", "chapter": 1,
                                          "takes": ["studio/cache/a.wav", "studio/cache/b.wav"]}])

    def test_off_keeps_nothing(self):
        with mock.patch.dict(os.environ, {"KAKAPO_FEEDBACK": "off"}):
            rec = feedback.Record(self.ws)
        self.assertFalse(rec.take(dict(REQ), res("studio/cache/a.wav"), "2.0"))
        self.assertFalse(rec.kept(["studio/cache/a.wav"]))
        self.assertFalse(os.path.exists(os.path.dirname(rec.path)))
        with mock.patch.dict(os.environ, {"KAKAPO_FEEDBACK": ""}):
            self.assertTrue(feedback.Record(self.ws).on)  # on unless it is turned off

    def test_a_record_that_cannot_be_written_never_fails_the_line(self):
        os.makedirs(os.path.join(self.ws, "studio"), exist_ok=True)
        with open(os.path.join(self.ws, "studio", "feedback"), "w") as f:  # a file where the folder should be
            f.write("x")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertFalse(self.rec.take(dict(REQ), res("studio/cache/a.wav"), "2.0"))
            self.assertFalse(self.rec.kept(["studio/cache/a.wav"]))
        self.assertEqual(out.getvalue().count("could not be written"), 1)  # said once

    def test_the_summary_says_what_became_of_each_take(self):
        r = self.rec
        r.take(dict(REQ, mood="sad"), res("c/a1.wav"), "voxcpm2", "page")
        r.take(dict(REQ, mood="sad", take=1, replaces="c/a1.wav"), res("c/a2.wav"), "voxcpm2", "page")   # tried again as it was
        r.take(dict(REQ, mood="angry", take=1, replaces="c/a2.wav"), res("c/a3.wav"), "voxcpm2", "page")  # changed first
        r.take(dict(REQ, text="天亮了。"), res("c/b1.wav"), "voxcpm2", "book")
        r.take(dict(REQ, text="好。"), res("c/c1.wav"), "2.0", "page")
        r.heard("c/b1.wav", {"cer": 0.0, "heard": "天亮了", "extra": 0})
        r.kept(["c/b1.wav"], "book", book="abc", chapter=1)
        r.kept(["c/a3.wav", "c/zz.wav"], "page", title="x")  # zz: made before the record began
        with open(r.path, "a", encoding="utf-8") as f:
            f.write('{"e": "take", "path": "c/cut\n')  # a write cut short is skipped
        s = feedback.summary(feedback.read(r.path))
        self.assertEqual(s, {"takes": 5, "by_page": 4, "by_book": 1, "replaced": 2, "tried_again": 1, "changed_first": 1, "kept": 1,
                             "kept_by_book_job": 1, "turned_down": 2, "open": 1, "checked": 1, "exports": 2, "models": ["2.0", "voxcpm2"]})
        self.assertEqual(s["kept"] + s["kept_by_book_job"] + s["turned_down"] + s["open"], s["takes"])

    def test_the_command_says_where_the_record_is_and_what_it_holds(self):
        self.rec.take(dict(REQ), res("c/a1.wav"), "2.0", "page")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(feedback.main([]), 0)
            self.assertEqual(feedback.main(["--json"]), 0)
        text = out.getvalue()
        self.assertIn(self.rec.path, text)
        self.assertIn("Nothing here is sent anywhere.", text)
        self.assertEqual(json.loads(text[text.index("{"):])["takes"], 1)

    def test_the_command_is_listed(self):
        from kakapo import cli

        self.assertEqual(cli.COMMANDS["feedback"][0], "kakapo.feedback")


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class StudioRecordTest(WorkspaceCase):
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
        self.checker = mock.Mock(transcribe=mock.Mock(return_value="天亮了"))
        self.client = TestClient(server.create_app(self.engine, line_checker=self.checker), base_url="http://127.0.0.1:8770", client=("127.0.0.1", 50000))
        self.addCleanup(self.client.close)

    def events(self, kind=None):
        return [e for e in feedback.read(feedback.file_of(self.ws)) if kind in (None, e["e"])]

    def test_lines_made_made_again_and_exported_on_the_page(self):
        tts = lambda **body: self.client.post("/api/tts", json=body).json()
        a = tts(text="走吧。", voice="阿明")
        b = tts(text="走吧。", voice="阿明", mood="angry", replaces=a["path"])
        self.assertNotEqual(a["path"], b["path"])
        self.assertEqual(tts(text="走吧。", voice="阿明", mood="angry")["path"], b["path"])  # `replaces` is no part of what makes a line
        many = self.client.post("/api/tts_many", json={"lines": [{"text": "天亮了。", "voice": "NARRATOR"},
                                                                 {"text": "走吧。", "voice": "阿明", "mood": "sad", "replaces": b["path"]}]}).json()["lines"]
        got = self.events("take")
        self.assertEqual([(e["path"], e.get("replaces"), e["by"], e["model"], e["asked"]) for e in got],
                         [(a["path"], None, "page", "2.0", {}), (b["path"], a["path"], "page", "2.0", {"mood": "angry"}),
                          (many[0]["path"], None, "page", "2.0", {}), (many[1]["path"], b["path"], "page", "2.0", {"mood": "sad"})])
        self.assertEqual((got[0]["text"], got[0]["voice"], got[0]["ref_id"]), ("走吧。", "阿明", "m1"))
        self.assertNotIn("strength", got[0])  # no manner asked for: Strength had no part in it
        self.assertEqual(got[1]["strength"], float(getattr(self.engine, "direction", 1.0)))  # a mood was asked for: how strongly it was applied
        self.assertTrue(os.path.isfile(os.path.join(self.ws, a["path"])))  # paths are the workspace's
        if shutil.which("ffmpeg"):
            self.client.post("/api/export", json={"paths": [many[0]["path"], many[1]["path"]], "voices": ["NARRATOR", "阿明"], "title": "试听"})
            self.assertEqual([(e["by"], e["kind"], e["title"], e["takes"]) for e in self.events("kept")],
                             [("page", "chapter", "试听", [many[0]["path"], many[1]["path"]])])
            s = feedback.summary(self.events())
            self.assertEqual((s["takes"], s["replaced"], s["kept"], s["turned_down"], s["changed_first"]), (4, 2, 2, 2, 2))
        self.assertEqual(self.client.post("/api/tts", json={"text": "", "voice": "阿明"}).status_code, 400)
        self.assertEqual(len(self.events("take")), 4)  # a line that was not made is not written

    def test_a_book_job_writes_its_takes_its_checks_and_its_own_export(self):
        from tests.test_books import epub

        with open(epub(self.ws), "rb") as f:
            b = self.client.post("/api/books", files={"file": ("b.epub", f, "application/octet-stream")}).json()
        lines = [{"label": "NARRATOR", "voice": "NARRATOR", "text": "天亮了。", "mood": "auto", "req": {"text": "天亮了。", "voice": "NARRATOR"}},
                 {"label": "老王", "voice": "阿明", "text": "“走吧。”", "mood": "auto", "req": {"text": "“走吧。”", "voice": "阿明", "replaces": "studio/cache/old.wav"}}]
        keys = self.client.put(f"/api/books/{b['id']}/chapters/1/lines", json={"lines": lines}).json()["keys"]
        del lines[1]["req"]["replaces"]
        self.assertEqual(self.client.put(f"/api/books/{b['id']}/chapters/1/lines", json={"lines": lines}).json()["keys"], keys)  # a line's key is as it was
        steps = ["generate", "export"] if shutil.which("ffmpeg") else ["generate"]
        self.client.post("/api/books/run", json={"book": b["id"], "chapters": [1], "steps": steps})
        for _ in range(500):
            v = self.client.get("/api/books/job").json()
            if v["state"] != "running" and not v["queue"]:
                break
            time.sleep(0.02)
        self.assertEqual(v["state"], "done")
        made = self.events("take")
        self.assertEqual([(e["by"], e["text"], e.get("replaces")) for e in made], [("book", "天亮了。", None), ("book", "“走吧。”", None)])
        self.assertEqual([(e["path"], e["heard"]) for e in self.events("heard")], [(e["path"], "天亮了") for e in made])
        if "export" in steps:
            kept = self.events("kept")
            self.assertEqual([(e["by"], e["book"], e["chapter"], e["takes"]) for e in kept], [("book", b["id"], 1, [e["path"] for e in made])])
            self.client.post(f"/api/books/{b['id']}/chapters/1/export")  # someone presses Export
            self.assertEqual([e["by"] for e in self.events("kept")], ["book", "page"])
            s = feedback.summary(self.events())
            self.assertEqual((s["kept"], s["kept_by_book_job"], s["open"]), (2, 0, 0))

    def test_turned_off_the_studio_writes_nothing(self):
        with mock.patch.dict(os.environ, {"KAKAPO_FEEDBACK": "off"}):
            from fastapi.testclient import TestClient

            client = TestClient(self.server.create_app(self.engine, line_checker=None))
            self.addCleanup(client.close)
            self.assertEqual(client.post("/api/tts", json={"text": "走吧。", "voice": "阿明"}).status_code, 200)
        self.assertFalse(os.path.exists(feedback.file_of(self.ws)))


class PageTest(unittest.TestCase):
    def test_the_page_says_which_take_a_new_one_replaces_and_keeps_that_out_of_the_chapter(self):
        page = read_page()
        self.assertIn('api("/api/tts", {...ttsBody(l), job: l.job, replaces: tookPlaceOf(l)})', page)
        self.assertIn("({...ttsBody(L[i]), replaces: tookPlaceOf(L[i])})", page)
        body = page[page.index("function ttsBody(l)"):page.index("async function genNow")]
        self.assertNotIn("replaces", body)  # the request that names a line (its key, a book job's request) is as it was
        self.assertIn('"editing", "was"])', page)
        self.assertIn("if (!localLineFields.has(key))", page)  # never persist take feedback


if __name__ == "__main__":
    unittest.main()
