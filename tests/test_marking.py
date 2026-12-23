"""The AI mark every export carries (kakapo/marking.py): the module alone, then each export the studio hands out,
made through the test app with the model-free stand-in worker and read back from the file it wrote."""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import time
import unittest
import zipfile
from unittest import mock

import numpy as np
import soundfile as sf

from kakapo import marking
from tests.helpers import WorkspaceCase, clip, speech_engine
from tests.test_book_bridge import BID, BuiltBook

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
HAVE_FFMPEG = bool(shutil.which("ffmpeg"))
IX = "indexteam.indextts2"


def silence(path, secs=0.5, sr=16000):
    sf.write(path, np.zeros(int(sr * secs), np.float32), sr)
    return path


def encode(src, out, *args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src, *args, out], check=True, capture_output=True)
    return out


class FieldsTest(WorkspaceCase):
    def test_the_models_come_from_the_take_names_and_a_file_no_model_made_makes_it_composite(self):
        self.assertEqual([marking.model_of(f"c/{p}abc.wav") for p in ("ix_", "vx_", "dr_", "ed_")],
                         [IX, "openbmb.voxcpm2", "fishaudio.drama3", "dots.tts-edit"])
        self.assertEqual(marking.model_of("c/ix_abc_g+3.0L.wav"), IX)
        self.assertIsNone(marking.model_of("studio/cache/orig_ep1_1.00_2.00.wav"))  # a cut of a recording
        cache = os.path.join(self.ws, "cache")
        os.makedirs(cache)
        self.write_json("cache/sp_k1.json", {"plugin": "funaudiollm.cosyvoice3"})
        self.assertEqual(marking.model_of(os.path.join(cache, "sp_k1_g-2.0L.wav")), "funaudiollm.cosyvoice3")  # its record says
        self.assertEqual(marking.model_of(os.path.join(cache, "sp_gone.wav")), "unknown")
        f = marking.of_files(["a/vx_1.wav", "a/ix_2.wav", "a/ix_3.wav"], when=0)
        self.assertEqual((f["digital_source_type"], f["ai_models"], f["ai_generated"]), (marking.GENERATED, f"{IX}, openbmb.voxcpm2", "yes"))
        self.assertEqual(f["date"], time.strftime("%Y-%m-%d", time.localtime(0)))
        self.assertTrue(f["comment"].startswith("AI-generated audio. tool=Kakapo "))
        self.assertIn(marking.GENERATED, f["comment"])
        g = marking.of_files(["a/ix_1.wav", "rec/my words.wav"])
        self.assertEqual(g["digital_source_type"], marking.COMPOSITE)
        self.assertTrue(g["comment"].startswith("Contains AI-generated audio."))
        self.assertEqual(marking.parse(g["comment"])["models"], [IX])
        self.assertEqual(marking.parse(marking.fields()["comment"])["models"], [])
        for no in (None, "", "Cover (front)", "AI audio maybe"):
            self.assertIsNone(marking.parse(no))
        self.assertEqual(marking.ffmpeg_args({"comment": "c", "ai_models": ""}), ["-metadata", "comment=c"])  # no empty tags
        self.assertEqual(marking.sf_strings({}), {})

    def test_ffmetadata_is_read_with_its_escapes(self):
        text = ";FFMETADATA1\ncomment=a\\=b\\;c\\\\d\\\ne\nencoded_by=Kakapo\n[STREAM]\ntitle=Album cover\n"
        self.assertEqual(marking._ffmetadata(text), {"comment": "a=b;c\\d\ne", "encoded_by": "Kakapo"})

    def test_the_command_is_listed(self):
        from kakapo import cli

        self.assertEqual(cli.COMMANDS["mark"][0], "kakapo.marking")


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class ContainerTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.src = silence(os.path.join(self.ws, "src.wav"))
        self.f = marking.of_files(["c/ix_1.wav", "c/dr_2.wav"])

    def test_every_container_keeps_the_comment_and_mp3_and_flac_the_custom_keys(self):
        for ext, custom in (("mp3", True), ("flac", True), ("wav", False), ("m4a", False)):
            out = encode(self.src, os.path.join(self.ws, "o." + ext), *marking.ffmpeg_args(self.f))
            m = marking.read(out)
            self.assertIsNotNone(m, ext)
            self.assertEqual((m["digital_source_type"], m["models"], m["date"]), (marking.GENERATED, ["fishaudio.drama3", IX], self.f["date"]), ext)
            self.assertEqual(m["tags"].get("digital_source_type") == marking.GENERATED, custom, ext)
            self.assertEqual(m["tags"].get("ai_generated") == "yes", custom, ext)
        self.assertIsNone(marking.read(self.src))  # nothing written: no mark

    def test_without_ffprobe_ffmpeg_reads_the_tags(self):
        out = encode(self.src, os.path.join(self.ws, "o.mp3"), *marking.ffmpeg_args(self.f))
        real = shutil.which
        with mock.patch.object(marking.shutil, "which", lambda name: None if name == "ffprobe" else real(name)):
            m = marking.read(out)
        self.assertEqual((m["comment"], m["tags"]["ai_models"]), (self.f["comment"], f"fishaudio.drama3, {IX}"))

    def test_a_wav_soundfile_writes_carries_it_in_its_info_chunk(self):
        out = os.path.join(self.ws, "mix.wav")
        marking.write_wav(out, np.zeros((800, 2), np.float32), 16000, "PCM_24", self.f)
        self.assertEqual((sf.info(out).channels, sf.info(out).subtype), (2, "PCM_24"))
        m = marking.read(out)
        self.assertEqual((m["comment"], m["tags"]["date"]), (self.f["comment"], self.f["date"]))
        self.assertTrue(m["tags"]["encoder"].startswith(marking.TOOL))  # ISFT, as ffprobe calls it

    def test_tag_marks_a_finished_mp3_keeping_its_audio_its_tags_and_its_cover(self):
        cover = os.path.join(self.ws, "cover.jpg")
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=red:s=16x16", "-frames:v", "1", cover], check=True)
        mp3 = os.path.join(self.ws, "001 ch.mp3")
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", self.src, "-i", cover, "-map", "0:a", "-map", "1:v", "-c:v", "mjpeg",
                        "-disposition:v", "attached_pic", "-metadata", "title=Chapter", "-metadata", "album=Book", "-id3v2_version", "3", mp3], check=True)
        self.assertIsNone(marking.read(mp3))
        before = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", mp3, "-map", "0:a", "-f", "md5", "-"], capture_output=True, text=True).stdout
        marking.tag(mp3, self.f)
        m = marking.read(mp3)
        self.assertEqual((m["comment"], m["tags"]["title"], m["tags"]["album"]), (self.f["comment"], "Chapter", "Book"))
        after = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", mp3, "-map", "0:a", "-f", "md5", "-"], capture_output=True, text=True).stdout
        self.assertEqual(before, after)  # the audio is copied, not encoded again
        streams = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:stream_disposition=attached_pic", "-of", "json", mp3],
                                            capture_output=True, text=True).stdout)["streams"] if shutil.which("ffprobe") else None
        if streams is not None:
            self.assertEqual([(s["codec_type"], s["disposition"]["attached_pic"]) for s in streams], [("audio", 0), ("video", 1)])
        self.assertEqual([f for f in os.listdir(self.ws) if "marking" in f], [])  # no temporary copy is left

    def test_a_zip_carries_it_as_its_comment_and_each_file_its_own(self):
        out = encode(self.src, os.path.join(self.ws, "a.mp3"), *marking.ffmpeg_args(self.f))
        bare = encode(self.src, os.path.join(self.ws, "b.mp3"))
        z = os.path.join(self.ws, "all.zip")
        with zipfile.ZipFile(z, "w") as w:
            w.write(out, "a.mp3")
            w.write(bare, "b.mp3")
        m = marking.read(z)
        self.assertEqual((m["comment"], bool(m["files"]["a.mp3"]), m["files"]["b.mp3"]), (None, True, None))
        marking.tag(z, self.f)
        m = marking.read_zip(z)
        self.assertEqual((m["comment"], m["models"]), (self.f["comment"], ["fishaudio.drama3", IX]))
        with zipfile.ZipFile(z) as r:
            self.assertEqual(r.namelist(), ["a.mp3", "b.mp3"])
        empty = os.path.join(self.ws, "none.zip")
        with zipfile.ZipFile(empty, "w") as w:
            w.write(bare, "b.mp3")
        self.assertIsNone(marking.read(empty))

    def test_the_command_prints_the_mark(self):
        out = encode(self.src, os.path.join(self.ws, "a.mp3"), *marking.ffmpeg_args(self.f))
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            self.assertEqual(marking.main([out]), 0)
            self.assertEqual(marking.main([self.src]), 1)
            self.assertEqual(marking.main([os.path.join(self.ws, "nope.mp3")]), 2)
        said = text.getvalue()
        self.assertIn(marking.GENERATED, said)
        self.assertIn(f"fishaudio.drama3, {IX}", said)
        self.assertIn("no AI mark", said)
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            self.assertEqual(marking.main([out, "--json"]), 0)
        self.assertEqual(json.loads(text.getvalue())["digital_source_type"], marking.GENERATED)


# ---------------- every export route
def ix_lines(case, bid):
    """Name chapter 1's line audio as the IndexTTS engine names its takes (ix_<key>.wav)."""
    from tests.test_chapter_strip import fill_line_3, read_json

    fill_line_3(case)
    st = read_json(case, f"studio/books/{bid}/state/1.json")
    for r in st["results"].values():
        new = os.path.join(os.path.dirname(r["path"]), "ix_" + os.path.basename(r["path"]))
        os.replace(os.path.join(case.ws, r["path"]), os.path.join(case.ws, new))
        r["path"] = new
    case.write_json(f"studio/books/{bid}/state/1.json", st)


@unittest.skipUnless(HAVE_WEB and HAVE_FFMPEG, "needs fastapi, httpx and ffmpeg")
class StudioExportTest(WorkspaceCase):
    """/api/export (a pasted chapter, Edit Audio's paragraphs), a book chapter's export and the zip of a book's exports."""

    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": [clip("m1")]})
        self.engine = speech_engine(self, start=True)
        self.addCleanup(self.engine.close)
        no_llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        no_llm.start()
        self.addCleanup(no_llm.stop)
        self.client = TestClient(server.create_app(self.engine), base_url="http://127.0.0.1:8770", client=("127.0.0.1", 50000))
        self.addCleanup(self.client.close)

    def path_of(self, url):
        import urllib.parse

        return os.path.join(self.ws, urllib.parse.unquote(url.split("path=", 1)[1]))

    def test_a_pasted_chapter_and_edit_audios_paragraphs(self):
        a = self.client.post("/api/tts", json={"text": "天亮了。", "voice": "NARRATOR"}).json()
        b = self.client.post("/api/tts", json={"text": "走吧。", "voice": "阿明"}).json()
        r = self.client.post("/api/export", json={"paths": [a["path"], b["path"]], "voices": ["NARRATOR", "阿明"], "title": "试听"}).json()
        out = self.path_of(r["url"])
        self.assertTrue(out.startswith(os.path.join(self.ws, "studio/exports")))
        m = marking.read(out)
        self.assertEqual((m["digital_source_type"], m["models"], m["tags"]["ai_generated"]), (marking.GENERATED, [IX], "yes"))
        # Edit Audio: a paragraph left as it was recorded is the recording's own words, not a model's
        own = silence(os.path.join(self.ws, "studio/cache/orig_ep_0.00_1.00.wav"), sr=22050)
        r = self.client.post("/api/export", json={"paths": [os.path.relpath(own, self.ws), b["path"]], "title": "改过的", "kind": "edited"}).json()
        m = marking.read(self.path_of(r["url"]))
        self.assertEqual((m["digital_source_type"], m["models"]), (marking.COMPOSITE, [IX]))
        # a page from before the Exports view: the MP3 in the cache is marked too
        r = self.client.post("/api/export", json={"paths": [a["path"]]}).json()
        self.assertEqual(marking.read(self.path_of(r["url"]))["digital_source_type"], marking.GENERATED)

    def book(self):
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

    def test_a_book_chapter_its_export_again_and_the_zip_of_the_book(self):
        b = self.book()
        mp3 = os.path.join(self.ws, "studio/books", b["id"], "export", "001 第一章 出发.mp3")
        m = marking.read(mp3)  # the book job's Export step
        self.assertEqual((m["digital_source_type"], m["models"]), (marking.GENERATED, [IX]))
        self.assertEqual(m["tags"]["album"], "测试之书")  # the book's own tags stay
        r = self.client.post(f"/api/books/{b['id']}/chapters/1/export")  # someone presses Export
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(marking.read(mp3)["comment"], m["comment"])
        z = self.client.get(f"/api/exports/book/{b['id']}/zip")
        self.assertEqual(z.status_code, 200)
        got = os.path.join(self.ws, "got.zip")
        with open(got, "wb") as f:
            f.write(z.content)
        m = marking.read(got)
        self.assertEqual((m["digital_source_type"], m["models"]), (marking.GENERATED, [IX]))
        self.assertEqual(m["files"]["001 第一章 出发.mp3"]["comment"], marking.read(mp3)["comment"])

    def test_a_chapter_exported_before_the_mark_gets_it_in_the_zip(self):
        b = self.book()
        mp3 = os.path.join(self.ws, "studio/books", b["id"], "export", "001 第一章 出发.mp3")
        old = mp3 + ".old.mp3"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", mp3, "-map", "0", "-c", "copy", "-map_metadata", "-1",
                        "-metadata", "album=测试之书", old], check=True)
        os.replace(old, mp3)
        self.assertIsNone(marking.read(mp3))
        with open(mp3, "rb") as f:
            before = f.read()
        z = self.client.get(f"/api/exports/book/{b['id']}/zip")
        got = os.path.join(self.ws, "got.zip")
        with open(got, "wb") as f:
            f.write(z.content)
        inside = marking.read(got)["files"]["001 第一章 出发.mp3"]
        self.assertEqual((inside["digital_source_type"], inside["models"], inside["tags"]["album"]), (marking.GENERATED, [IX], "测试之书"))
        with open(mp3, "rb") as f:
            self.assertEqual(f.read(), before)  # the export itself is left as it is
        self.assertEqual([f for f in os.listdir(os.path.join(self.ws, "studio/cache")) if f.startswith("tmp")], [])


@unittest.skipUnless(HAVE_WEB and HAVE_FFMPEG, "needs fastapi, httpx and ffmpeg")
class ChapterExportTest(BuiltBook):
    """The chapter export of a built book (chapter_strip.export_chapter), alone and with Music and Sounds under it."""

    def setUp(self):
        super().setUp()
        self.bid = BID
        ix_lines(self, BID)
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.engine = speech_engine(self)
        self.client = TestClient(server.create_app(self.engine))
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        super().tearDown()

    def test_the_narration_alone_then_with_imported_music_under_it(self):
        from tests.test_chapter_strip import wav_bytes

        r = self.client.post(f"/api/books/{self.bid}/chapters/1/export")
        self.assertEqual(r.status_code, 200, r.text)
        path = os.path.join(self.ws, "studio/books", self.bid, "export", r.json()["name"])
        m = marking.read(path)
        self.assertEqual((m["digital_source_type"], m["models"], m["tags"]["title"]), (marking.GENERATED, [IX], "The Garden"))
        p = self.client.post(f"/api/books/{self.bid}/chapters/1/extras").json()
        r = self.client.post(f"/api/projects/{p['id']}/import", data={"track": p["tracks"][0]["id"], "start_s": "0.5"},
                             files={"file": ("bed.wav", wav_bytes(1.0, 3000.0, 0.2), "audio/wav")})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.client.post(f"/api/books/{self.bid}/chapters/1/export")  # the same export, now with the music in it
        self.assertEqual(r.status_code, 200, r.text)
        m = marking.read(os.path.join(self.ws, "studio/books", self.bid, "export", r.json()["name"]))
        self.assertEqual((m["digital_source_type"], m["models"], m["tags"]["album"]), (marking.COMPOSITE, [IX], "The Selfish Giant"))


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class ProjectExportTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from kakapo.studio import projects_api

        app = FastAPI()
        router = projects_api.make_router(self.ws)
        app.include_router(router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.store = router.store

    def project(self, *takes):
        from tests.test_projects_api import wav_bytes

        pid = self.client.post("/api/projects", json={"name": "Ad read"}).json()["id"]
        _, t = self.store.add_track(pid, "Speech")
        for i, made in enumerate(takes):
            path = os.path.join(self.ws, f"take{i}.wav")
            with open(path, "wb") as f:
                f.write(wav_bytes(0.5, freq=300 + 100 * i + (0 if made else 50)))  # the store keeps one record per content
            k = self.store.artifacts.put(path, origin="made", op="speak/1", plugin="openbmb.voxcpm2", name="t.wav") if made else \
                self.store.artifacts.put(path, origin="imported", name="voice.wav")
            self.store.add_clip(pid, t.id, [k], name=f"read {i}", start_s=float(i))
        return pid

    def export(self, pid, fmt):
        r = self.client.post(f"/api/projects/{pid}/export", json={"format": fmt})
        self.assertEqual(r.status_code, 200, r.text)
        return os.path.join(self.ws, r.json()["path"])

    @unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
    def test_wav_and_mp3_of_a_project(self):
        pid = self.project(True)
        wav = self.export(pid, "wav")
        self.assertEqual(sf.info(wav).subtype, "PCM_24")
        m = marking.read(wav)
        self.assertEqual((m["digital_source_type"], m["models"]), (marking.GENERATED, ["openbmb.voxcpm2"]))
        m = marking.read(self.export(pid, "mp3"))
        self.assertEqual((m["digital_source_type"], m["models"], m["tags"]["ai_models"]), (marking.GENERATED, ["openbmb.voxcpm2"], "openbmb.voxcpm2"))
        mixed = self.project(True, False)  # with an imported recording
        self.assertEqual(marking.read(self.export(mixed, "wav"))["digital_source_type"], marking.COMPOSITE)
        self.assertIsNone(marking.read(self.export(self.project(False), "wav")))  # recordings alone: no model made it


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class RenderTest(WorkspaceCase):
    def test_kakapo_render_and_speak_write_a_marked_mp3(self):
        from kakapo.tools import render_lines

        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": [clip("m1")]})
        os.chdir(self.ws)
        L = [{"label": "NARRATOR", "voice": "NARRATOR", "text": "天亮了。"}, {"label": "阿明", "voice": "阿明", "text": "走吧。"}]
        res = render_lines.render(L, [1, 2], {}, "story", eng=speech_engine(self))
        m = marking.read(os.path.join(self.ws, res["mp3"]))
        self.assertEqual((m["digital_source_type"], m["models"]), (marking.GENERATED, [IX]))


if __name__ == "__main__":
    unittest.main()
