"""Books in the studio (books.py): the shelf, chapter state, the background runner with stand-ins for the LLM and the
speech model, and the HTTP routes around a real engine object whose worker is the model-free stand-in."""
import importlib.util
import json
import os
import shutil
import subprocess
import threading
import time
import unittest
from unittest import mock

import numpy as np
import soundfile as sf

from kakapo import books
from tests.helpers import WorkspaceCase, clip, speech_engine
from tests.test_ebook import make_epub

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
CHAPTERS = {"a.xhtml": ("<h1>第一章 出发</h1><p>天亮了。</p><p>“走吧。”老王说。</p>", ""), "b.xhtml": ("<h1>第二章 山路</h1><p>山很高。</p><p>“累了。”老王说。</p>", "")}


def epub(ws, name="b.epub"):
    nav = '<li><a href="a.xhtml">第一章 出发</a></li><li><a href="b.xhtml">第二章 山路</a></li>'
    return make_epub(os.path.join(ws, name), CHAPTERS, nav=nav)


class Stand:
    """Stand-ins for the studio's work: a split by sentences (quotes go to 老王), a speech model that writes a short wav."""

    def __init__(self, ws):
        self.ws, self.spoken, self.slow, self.fail = ws, [], 0.0, set()
        os.makedirs(os.path.join(ws, "studio/cache"), exist_ok=True)

    def split(self, text, known, partial, on_chunk, before=""):
        self.before = getattr(self, "before", []) + [before]
        lines = []
        for s in [x for x in text.replace("。", "。\n").split("\n") if x.strip()]:
            q = s.startswith("“")
            lines.append({"label": "老王" if q else "NARRATOR", "voice": "N", "text": s, "mood": "auto"})
        on_chunk([[x["label"], x["mood"]] for x in lines], len(lines))
        return lines, "llm"

    def request(self, line, refs=None):
        r = line.get("req") or {"text": line["text"], "voice": line["voice"], "mood": line.get("mood") or "auto", "ref_id": (refs or {}).get(line["voice"])}
        return {"text": r["text"], "voice": r["voice"], "mood": r.get("mood", "auto"), "ref_id": r.get("ref_id")}

    def speak(self, req, job):
        if any(f in req["text"] for f in self.fail):
            raise RuntimeError("the model failed")
        time.sleep(self.slow)
        path = f"studio/cache/{books.line_key(req)}.wav"
        sf.write(os.path.join(self.ws, path), np.zeros(1600), 16000)
        self.spoken.append(req["text"])
        return {"path": path, "dur": 0.1, "cached": False}


@unittest.skipUnless(importlib.util.find_spec("pypinyin"), "needs pypinyin")
class LineCheckTest(unittest.TestCase):
    """The check of a generated line compares what speech recognition heard with the text by sound."""

    def test_numbers_are_read_out_and_homophones_do_not_count(self):
        from kakapo.speech_models import number_words, sound_error_rate, spoken_numbers

        self.assertEqual([number_words(n) for n in (10, 12, 105, 110, 1001, 10086, 1234567)],
                         ["十", "十二", "一百零五", "一百一十", "一千零一", "一万零八十六", "一百二十三万四千五百六十七"])
        self.assertEqual(spoken_numbers("1919年12月1日，第3章"), "一九一九年十二月一日，第三章")
        self.assertEqual(sound_error_rate("（一九二〇年七月。）", "一九二零年七月"), 0.0)
        said = "则此文当作于1919年11月。初刊时无文末时间，是后来本文编集于《呐喊》时所添。"
        heard = "则此文当作于一九一九年十一月初刊时吴文墨时间是后来本文编辑于呐罕时所填"  # what Paraformer wrote for a correct reading
        self.assertEqual(sound_error_rate(said, heard), 0.0)
        self.assertGreater(sound_error_rate("天黑了，我们回家吧。", "天亮了我们回去吧"), 0.2)  # a wrong word still counts

    def test_speech_that_is_not_in_the_text_is_flagged_however_long_the_line(self):
        from kakapo.speech_models import extra_heard, sound_error_rate

        line = ("村口的老槐树下坐着三个人，一个在抽烟，一个在补网，还有一个望着河面出神，谁也没有说话，只听见风从芦苇荡里一阵一阵地吹过来，"
                "把晒在竹竿上的蓝布衫吹得鼓了起来，远处的渡船慢慢靠了岸，船夫把缆绳系在木桩上。")
        said = line.replace("，", "").replace("。", "")
        clip = "昨天夜里下了一场大雨院子里的水缸都满了"  # the voice's reference clip, 19 syllables: the model said its words first
        self.assertEqual((extra_heard(line, said), extra_heard(line, clip + said), extra_heard(line, said + clip)), (0, 19, 19))
        self.assertEqual(extra_heard(line, said.replace("补网", "布网").replace("出神", "出声")), 0)  # homophones and a wrong word: not more speech
        cer = sound_error_rate(line, clip + said)
        self.assertLess(cer, books.CHECK_FLAG)  # a long line: the error rate alone lets it pass
        self.assertEqual([books.mark({"cer": c, "heard": "", "extra": e})[k] for c, e in ((cer, 19), (0.4, 1), (0.1, 2)) for k in ("flag", "why")],
                         [True, "extra", True, "words", False, None])
        self.assertEqual(extra_heard("他笑了起来。", "哈哈哈哈哈哈哈他笑了起来"), 0)  # a laugh the line asked for is a sound, not words
        self.assertFalse(books.mark({"cer": 0.0, "heard": ""})["flag"])  # a check saved before extra speech was counted


class ShelfTest(WorkspaceCase):
    def test_the_one_chapter_of_your_own_an_older_studio_kept_is_called_by_its_first_words(self):
        """A book kept by step 5's studio: one chapter titled "Your own chapter" (or its last export's title), no "next"."""
        shelf = books.Shelf(self.ws)
        os.makedirs(shelf.path(books.OWN, "text"))
        with open(shelf.path(books.OWN, "text", "1.txt"), "w", encoding="utf-8") as f:
            f.write("天亮了，老王推开门，看见院子里落满了雪。")
        with open(shelf.path(books.OWN, "book.json"), "w", encoding="utf-8") as f:
            json.dump({"id": books.OWN, "own": True, "title": "", "chapters": [{"n": 1, "title": "Your own chapter", "chars": 20, "kind": "body", "include": True}]}, f)
        b = shelf.own()
        self.assertEqual((b["next"], b["chapters"][0]["title"], b["chapters"][0]["named"]), (2, "天亮了，老王推开门，看见院子里落满了雪", False))
        self.assertEqual(shelf.own_add(), 2)
        self.assertEqual(books.Shelf.own_name("One two three four five six seven"), "One two three four five", "whole words")
        self.assertEqual(books.Shelf.own_name("  "), "")
        self.assertEqual(books.Shelf.own_name('The lamp went out. "Who is there?"'), "The lamp went out", "its first sentence")

    def test_a_book_is_kept_once_and_its_chapters_can_be_edited(self):
        shelf = books.Shelf(self.ws)
        b = shelf.add(epub(self.ws), "b.epub")
        self.assertEqual((b["title"], [c["title"] for c in b["chapters"]], b["cover"]), ("测试之书", ["第一章 出发", "第二章 山路"], "cover.png"))
        again = os.path.join(self.ws, "again.epub")
        shutil.copyfile(os.path.join(self.ws, "b.epub"), again)  # (building it again would change the zip's timestamps)
        self.assertEqual(shelf.add(again, "again.epub")["id"], b["id"])  # the same file: the same book, its work kept
        self.assertEqual(shelf.text(b["id"], 1), "天亮了。\n“走吧。”老王说。")
        shelf.update(b["id"], title="新书名", chapters=[{"n": 2, "title": "第二章", "include": False}])
        s = shelf.summary(b["id"])
        self.assertEqual((s["title"], s["chapters"][1]["title"], s["totals"]["chapters"]), ("新书名", "第二章", 1))
        shelf.merge(b["id"], 1)
        self.assertEqual([c["n"] for c in shelf.get(b["id"])["chapters"]], [1])
        self.assertTrue(shelf.text(b["id"], 1).endswith("“累了。”老王说。"))
        with self.assertRaises(ValueError):
            shelf.merge(b["id"], 1)  # nothing after the last chapter
        shelf.delete(b["id"])
        self.assertEqual(shelf.ids(), [])

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_adding_a_book_again_fills_in_a_cover_found_since(self):
        shelf, path = books.Shelf(self.ws), epub(self.ws)
        real = books.ebook.read_book
        with mock.patch.object(books.ebook, "read_book", lambda *a: {**real(*a), "cover": None}):  # an older reader found none
            b = shelf.add(path, "b.epub")
        self.assertIsNone(b["cover"])
        shelf.save_lines(b["id"], 1, [{"text": "天亮了。", "voice": "NARRATOR", "label": "NARRATOR"}])
        again = shelf.add(path, "b.epub")
        self.assertEqual((again["id"], again["cover"]), (b["id"], "cover.png"))
        self.assertTrue(os.path.exists(shelf.path(b["id"], "cover.png")))
        self.assertEqual(len(shelf.view(b["id"], 1)[0]), 1)  # the chapter's lines stay

    def test_square_cover_for_album_art(self):
        src = os.path.join(self.ws, "c.png")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=60x90", "-frames:v", "1", src], check=True)
        out = books.square_cover(src, os.path.join(self.ws, "sq.jpg"), size=100)
        w, h = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", out], capture_output=True, text=True).stdout.strip().split(",")
        self.assertEqual((w, h), ("100", "100"))


class RunnerTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.shelf = books.Shelf(self.ws)
        self.bid = self.shelf.add(epub(self.ws), "b.epub")["id"]
        self.s = Stand(self.ws)
        self.checked = []
        self.exported = []
        self.addCleanup(lambda: (self.runner.pause(), self.wait()))
        self.runner = books.Runner(self.shelf, self.s.split, self.s.speak, self.s.request, voices=lambda: ["N", "阿明"], narrator=lambda: "N",
                                   check=lambda path, text: self.checked.append(text) or {"cer": 0.5 if "累" in text else 0.0, "heard": text},
                                   export=lambda book, n, files, voices: self.exported.append((n, len(files))), log=lambda m: None)

    def wait(self):
        for _ in range(500):
            v = self.runner.view()
            if v["state"] != "running" and not v["queue"]:
                return v
            time.sleep(0.01)
        self.fail("the job did not finish")

    def test_book_in_use_distinguishes_active_chapter_and_waiting_books(self):
        self.runner.status = {"state": "running", "book": self.bid, "chapter": 1}
        self.runner.queue = [{"book": "waiting", "chapters": [2], "steps": ["generate"]}]
        try:
            self.assertTrue(self.runner.uses(self.bid))
            self.assertTrue(self.runner.uses(self.bid, chapter=1))
            self.assertFalse(self.runner.uses(self.bid, chapter=2))
            self.assertFalse(self.runner.uses("waiting"))
            self.assertTrue(self.runner.uses("waiting", include_queue=True))
        finally:
            self.runner.status = {"state": "idle"}
            self.runner.queue.clear()

    def test_split_generate_check_export_then_nothing_left(self):
        self.runner.start(self.bid, [1, 2], ["split", "generate", "export"])
        v = self.wait()
        self.assertEqual((v["state"], v["chapters_done"]), ("done", 2))
        p = self.shelf.progress(self.bid, 2)
        self.assertEqual((p["state"], p["lines"], p["done"], p["flagged"]), ("done", 3, 3, 1))  # “累了。” was heard wrong by the stand-in check
        self.assertEqual(self.exported, [(1, 3), (2, 3)])
        # the split of a chapter is given the end of the chapter before it (a chapter can open in the middle of a conversation)
        self.assertEqual(self.s.before, ["", self.shelf.text(self.bid, 1)])
        self.shelf.update(self.bid, chapters=[{"n": 1, "include": False}])
        self.assertEqual(self.shelf.text_before(self.bid, 2), "")  # a chapter that is not read is not the story before
        self.shelf.update(self.bid, chapters=[{"n": 1, "include": True}])
        n = len(self.s.spoken)
        self.runner.start(self.bid, [1, 2], ["split", "generate"])
        self.wait()
        self.assertEqual(len(self.s.spoken), n)  # everything was made: running again makes nothing

    def batching_runner(self, batch, fail_together=False):
        """A runner whose speech model takes `batch` lines at once (as Drama 3 with Batch under Models)."""
        self.groups = []

        def speak_many(reqs, job):
            self.groups.append([r["text"] for r in reqs])
            if fail_together:
                raise RuntimeError("the batch failed")
            return [self.s.speak(r, job) for r in reqs]

        self.runner = books.Runner(self.shelf, self.s.split, self.s.speak, self.s.request, voices=lambda: ["N", "阿明"], narrator=lambda: "N",
                                   check=lambda path, text: self.checked.append(text) or {"cer": 0.0, "heard": text}, log=lambda m: None,
                                   speak_many=speak_many, batch=lambda: batch)

    def test_a_chapter_s_lines_go_to_the_model_a_batch_at_a_time(self):
        self.batching_runner(2)
        self.runner.start(self.bid, [1], ["split", "generate"])
        self.assertEqual(self.wait()["state"], "done")
        lines, _ = self.shelf.view(self.bid, 1)
        self.assertEqual([len(g) for g in self.groups], [2])  # three lines: two together, the last alone (speak)
        self.assertEqual(self.s.spoken, [x["text"] for x in lines])  # in order
        self.assertTrue(all(x["res"] for x in lines))
        self.assertEqual(self.checked, [x["text"] for x in lines])  # every line heard
        self.assertEqual(self.shelf.progress(self.bid, 1)["done"], 3)

    def test_lines_that_fail_together_are_made_one_at_a_time(self):
        self.batching_runner(8, fail_together=True)
        self.s.fail = {"天亮"}
        self.runner.start(self.bid, [1], ["split", "generate"])
        self.wait()
        lines, _ = self.shelf.view(self.bid, 1)
        self.assertEqual(len(self.groups), 1)
        self.assertEqual((lines[0]["failed"], [bool(x["res"]) for x in lines]), ("the model failed", [False, True, True]))  # only the bad line

    def directing_runner(self, answer=True):
        """A runner whose director writes "w<n>" for line n, two lines a passage, and whose requests carry the words."""
        self.asked = []

        def direct(talk, nums, should_stop):
            self.asked.append((nums, [x["words"] for x in talk]))
            return None if not answer else {str(n): {"words": f"w{n}", "sheet": {"n": n}, "sound": "none", "reason": "r"} for n in nums}

        def request(line, refs=None):
            return {**self.s.request(line, refs), "words": (line.get("req") or line).get("words") or None}

        self.runner = books.Runner(self.shelf, self.s.split, self.s.speak, request, voices=lambda: ["N", "阿明"], narrator=lambda: "N",
                                   log=lambda m: None, direct=direct)
        self.runner.PASSAGE = 2

    def test_the_director_goes_through_a_chapter_a_passage_at_a_time(self):
        self.directing_runner()
        self.runner.start(self.bid, [1], ["split", "direct", "generate"])
        self.assertEqual(self.wait()["state"], "done")
        # passages in order, each seeing the words decided before it
        self.assertEqual(self.asked, [([1, 2], ["", "", ""]), ([3], ["w1", "w2", ""])])
        lines, st = self.shelf.view(self.bid, 1)
        self.assertEqual(([x["words"] for x in lines], [x["mood"] for x in lines], st["directed"]), (["w1", "w2", "w3"], ["auto"] * 3, 3))
        self.assertEqual([x["req"]["words"] for x in lines], ["w1", "w2", "w3"])  # generated with their words
        self.assertTrue(all(x["res"] for x in lines))
        self.runner.start(self.bid, [1], ["direct", "generate"])  # done: not directed again, nothing made again
        self.wait()
        self.assertEqual(len(self.asked), 2)
        self.runner.start(self.bid, [2], ["split"])
        self.wait()
        est = self.shelf.estimate(self.bid, [1, 2], ["direct", "generate"])
        self.assertAlmostEqual(est["direct_s"], 3 * 0.4)  # chapter 1 is directed, chapter 2's three lines are not
        self.assertEqual(est["total_s"], round(est["split_s"] + est["direct_s"] + est["generate_s"]))

    def test_a_chapter_directed_by_hand_is_left_as_it_is(self):
        self.directing_runner()
        self.runner.start(self.bid, [1], ["split"])
        self.wait()
        lines, _ = self.shelf.view(self.bid, 1)
        lines[1]["words"] = "我的词"
        self.shelf.save_lines(self.bid, 1, lines)
        self.runner.start(self.bid, [1], ["direct", "generate"])
        self.wait()
        self.assertEqual(self.asked, [])
        self.assertEqual([x.get("words") for x in self.shelf.view(self.bid, 1)[0]], [None, "我的词", None])

    def test_without_a_chat_model_the_chapter_is_generated_as_it_is(self):
        self.directing_runner(answer=False)
        self.runner.start(self.bid, [1], ["split", "direct", "generate"])
        self.assertEqual(self.wait()["state"], "done")
        lines, st = self.shelf.view(self.bid, 1)
        self.assertEqual(([x.get("words") for x in lines], st.get("directed")), ([None] * 3, None))
        self.assertTrue(all(x["res"] for x in lines))

    def test_a_paused_direction_goes_on_from_the_passage_it_stopped_at(self):
        self.directing_runner()
        real = self.runner.direct

        def pause_after_first(talk, nums, should_stop):
            out = real(talk, nums, should_stop)
            self.runner.pause()
            return out

        self.runner.direct = pause_after_first
        self.runner.start(self.bid, [1], ["split", "direct"])
        self.assertEqual(self.wait()["state"], "paused")
        self.assertEqual(self.shelf.state(self.bid, 1).get("directed"), 0)  # stopped during the passage: it is done again
        self.runner.direct = real
        self.runner.start(self.bid, [1], ["direct"])
        self.wait()
        self.assertEqual([x[0] for x in self.asked], [[1, 2], [1, 2], [3]])
        self.assertEqual(self.shelf.state(self.bid, 1)["directed"], 3)

    def test_a_direction_is_written_as_the_page_writes_it(self):
        line = {"text": "走吧。", "voice": "N", "key": "k", "req": {"text": "走吧。", "words": None, "mood": "happy"}, "manner": "x"}
        self.assertTrue(books.direct_line(line, {"words": "轻声", "sound": "叹气", "sheet": {"a": 1}, "reason": "累了"}))
        self.assertEqual((line["words"], line["sound"], line["mood"], line["dhow"], "key" in line, "manner" in line),
                         ("轻声", "叹气", "auto", "累了", False, False))
        self.assertEqual((line["req"]["words"], line["req"]["sound"], line["req"]["mood"]), ("轻声", "叹气", "auto"))
        clip = {"text": "走吧。", "voice": "N"}
        self.assertTrue(books.direct_line(clip, {"delivery_id": "c7", "delivery_text": "好", "sheet": {}}))
        self.assertEqual((clip["delivery_id"], clip.get("words")), ("c7", None))
        self.assertFalse(books.direct_line({"text": "x"}, {"sheet": {}}))  # no decision for the line
        self.assertTrue(books.directed(clip) and not books.directed({"text": "x", "words": ""}))

    def test_pause_then_resume_continues_where_it_stopped(self):
        self.s.slow = 0.15
        self.runner.start(self.bid, [1], ["split", "generate"])
        for _ in range(300):
            if len(self.s.spoken) >= 1:
                break
            time.sleep(0.01)
        self.runner.pause()
        v = self.wait()
        self.assertEqual(v["state"], "paused")
        made = list(self.s.spoken)
        self.assertLess(len(made), 3)
        self.s.slow = 0
        self.runner.start(self.bid, [1], ["split", "generate"])
        self.assertEqual(self.wait()["state"], "done")
        self.assertEqual(sorted(self.s.spoken), sorted(set(self.s.spoken)))  # no line was made twice
        self.assertEqual(self.shelf.progress(self.bid, 1)["done"], 3)

    def test_a_failed_line_is_recorded_and_the_rest_go_on(self):
        self.s.fail = {"天亮"}
        self.runner.start(self.bid, [1], ["split", "generate"])
        self.assertEqual(self.wait()["state"], "done")
        lines, _ = self.shelf.view(self.bid, 1)
        self.assertEqual([bool(x["res"]) for x in lines], [False, True, True])
        self.assertEqual(lines[0]["failed"], "the model failed")
        self.assertEqual(self.shelf.progress(self.bid, 1)["state"], "failed")  # every line tried, one failed
        self.s.fail = set()
        self.runner.start(self.bid, [1], ["generate"])  # retry: only the failed line
        self.wait()
        self.assertEqual(self.s.spoken[-1], "天亮了。")
        self.assertEqual(self.shelf.progress(self.bid, 1)["state"], "done")

    def test_a_character_keeps_the_voice_given_in_an_earlier_chapter(self):
        self.runner.start(self.bid, [1], ["split"])
        self.wait()
        lines, _ = self.shelf.view(self.bid, 1)
        for x in lines:  # the page gives 老王 a voice (Speakers) and saves the chapter
            if x["label"] == "老王":
                x["voice"] = "阿明"
        self.shelf.save_lines(self.bid, 1, lines)
        self.shelf.update(self.bid, characters={"老王": "阿明"})
        self.runner.start(self.bid, [2], ["split"])
        self.wait()
        lines, _ = self.shelf.view(self.bid, 2)
        self.assertEqual([x["voice"] for x in lines if x["label"] == "老王"], ["阿明"])

    def cast_runner(self, cast):
        """A runner whose split gives the quotes of chapter 1 to 老王 and those of chapter 2 to 老王 and 小李, with a bank of N, 阿明, 阿花."""
        def split(text, known, partial, on_chunk, before=""):
            lines, _ = self.s.split(text, known, partial, on_chunk)
            if "累" in text:
                lines.append({"label": "小李", "voice": "N", "text": "“快到了。”", "mood": "auto"})
            return lines, "llm"

        self.runner = books.Runner(self.shelf, split, self.s.speak, self.s.request, voices=lambda: ["N", "阿明", "阿花"], narrator=lambda: "N", cast=cast, log=lambda m: None)

    def test_casting_asks_only_for_characters_new_to_the_book(self):
        asked = []

        def cast(lines, names, have, book=None):
            asked.append((names, dict(have)))
            return {"老王": "阿花", "小李": "阿花", "路人": "阿明"}  # (more than it was asked for: only the new characters count)

        self.cast_runner(cast)
        self.shelf.update(self.bid, characters={"老王": "阿明"})  # chosen by hand in an earlier chapter
        self.runner.start(self.bid, [2], ["split", "cast"])
        self.assertEqual(self.wait()["state"], "done")
        self.assertEqual(asked, [(["小李"], {"老王": "阿明"})])
        lines, _ = self.shelf.view(self.bid, 2)
        self.assertEqual({x["label"]: x["voice"] for x in lines}, {"NARRATOR": "N", "老王": "阿明", "小李": "阿花"})
        self.assertEqual(self.shelf.get(self.bid)["characters"], {"老王": "阿明", "小李": "阿花"})  # 老王 stays as chosen
        self.runner.start(self.bid, [2], ["cast"])
        self.wait()
        self.assertEqual(len(asked), 1)  # everyone has a voice: nothing is asked again

    def test_a_chapter_split_before_a_character_had_a_voice_gets_the_books_voice(self):
        asked = []
        self.cast_runner(lambda lines, names, have, book=None: asked.append(names) or {})
        self.runner.start(self.bid, [1], ["split"])  # 老王 is new: the narrator reads him
        self.wait()
        self.assertEqual([x["voice"] for x in self.shelf.view(self.bid, 1)[0]], ["N", "N", "N"])
        self.shelf.update(self.bid, characters={"老王": "阿明"})  # he gets a voice in a later chapter
        self.runner.start(self.bid, [1], ["cast"])
        self.wait()
        self.assertEqual(([x["voice"] for x in self.shelf.view(self.bid, 1)[0]], asked), (["N", "阿明", "N"], []))  # from the book, without casting

    def test_a_book_voice_the_bank_no_longer_has_is_cast_again(self):
        asked = []
        self.cast_runner(lambda lines, names, have, book=None: asked.append(names) or {"老王": "阿花"})
        self.shelf.update(self.bid, characters={"老王": "删掉的声音"})
        self.runner.start(self.bid, [1], ["split", "cast"])
        self.wait()
        self.assertEqual((asked, self.shelf.get(self.bid)["characters"]), ([["老王"]], {"老王": "阿花"}))

    def test_new_cast_drops_the_old_actors_reference_pair(self):
        self.cast_runner(lambda *args, **kw: {})
        self.runner.start(self.bid, [1], ["split"])
        self.wait()
        state = self.shelf.state(self.bid, 1)
        line = state["lines"][1]
        line.update(ref_id="old", support_ref_id="quiet", delivery_id="demo")
        self.shelf.put_state(self.bid, 1, state)
        self.runner._give(self.bid, 1, {line["label"]: "阿花"})
        changed = self.shelf.state(self.bid, 1)["lines"][1]
        self.assertEqual(changed["voice"], "阿花")
        self.assertFalse({"ref_id", "support_ref_id", "delivery_id"}.intersection(changed))

    def test_the_voice_of_a_character_in_a_chapter_is_the_one_most_of_their_lines_use(self):
        lines = [{"label": "NARRATOR", "voice": "N"}, {"label": "老王", "voice": "阿明"}, {"label": "老王", "voice": "阿明"}, {"label": "老王", "voice": "阿花"},
                 {"label": "小李", "voice": "N"}, {"label": "小张", "voice": "没有了"}, {"label": "阿花", "voice": "阿明"}, {"label": "OTHER", "voice": "阿明"}]
        self.assertEqual(books.chapter_voices(lines, {"N", "阿明", "阿花"}, "N"), {"老王": "阿明", "小李": None, "小张": None})

    def test_a_stopped_split_continues_from_its_saved_passages(self):
        from kakapo import script

        calls = []

        def label(segs, has_quotes, cast, ctx="", alias=None, first_person=None):
            calls.append(len(segs))
            if len(calls) == 2:
                raise books.Paused()
            return [("NARRATOR", "auto")] * len(segs)

        text = "".join(f"他说：“第{i}句。”" for i in range(60))  # narration and quotes alternate: 120 segments
        saved = {}
        with mock.patch.object(script, "label_segments", label), mock.patch.object(script, "CHUNK", 50):
            with self.assertRaises(books.Paused):
                script.split_text(text, ["N"], narrator="N", strict=True, on_chunk=lambda done, n: saved.update(done=done))
            lines, method = script.split_text(text, ["N"], narrator="N", strict=True, partial=saved["done"])
        self.assertEqual((len(saved["done"]), calls), (50, [50, 50, 50, 20]))  # passage 1 kept; 2 failed; then 2 and 3
        self.assertEqual((method, len(lines)), ("llm", 120))


class LineChecksTest(WorkspaceCase):
    """The lines a book job did not make (the page's own: Play, Play All, Regenerate) are heard in the background."""

    def setUp(self):
        super().setUp()
        self.shelf = books.Shelf(self.ws)
        self.bid = self.shelf.add(epub(self.ws), "b.epub")["id"]
        self.s, self.asked, self.logged = Stand(self.ws), [], []

    def check(self, path, text):
        self.asked.append(text)
        if "坏" in text:
            raise RuntimeError("the recogniser failed")
        return None if text.isascii() else {"cer": 0.1, "heard": "昨夜下了一场大雨" + text, "extra": 8 if "走" in text else 0}

    def save(self, texts, edited=()):
        lines = []
        for t in texts:
            req = self.s.request({"text": t.strip("-"), "voice": "N"})
            res = None if t.startswith("-") else dict(self.s.speak(req, "page"), **({"edit": {"label": "cut"}} if t in edited else {}))
            lines.append({"label": "N", "voice": "N", "text": req["text"], "req": req, "key": books.line_key(req), "res": res})
        self.shelf.save_lines(self.bid, 1, lines)

    def heard(self, checks, n=1):
        self.assertIn(checks.ask(self.bid, n), range(len(self.shelf.view(self.bid, n)[0]) + 1))
        for _ in range(500):
            if not checks.waiting(self.bid, n) and not checks.thread.is_alive():
                return [x["check"] for x in self.shelf.view(self.bid, n)[0]]
            time.sleep(0.01)
        self.fail("the checks did not finish")

    def test_lines_with_audio_and_no_check_are_heard_once(self):
        checks = books.LineChecks(self.shelf, self.check, log=self.logged.append)
        self.assertEqual(checks.ask(self.bid, 1), 0)  # a chapter without lines: nothing to hear, no thread
        self.assertIsNone(checks.thread)
        self.save(["天亮了。", "“走吧。”", "-没有音频。", "A cold day.", "坏了。", "改过的。"], edited=["改过的。"])
        got = self.heard(checks)
        self.assertEqual([(c or {}).get("flag") for c in got], [False, True, None, None, None, None])
        self.assertEqual((got[1]["why"], got[1]["extra"]), ("extra", 8))  # more speech than the line has
        self.assertEqual(sorted(self.asked), sorted(["天亮了。", "“走吧。”", "A cold day.", "坏了。"]))  # no audio, or edited: not heard
        self.assertEqual(self.logged, ["line check failed: the recogniser failed"])
        self.assertEqual(self.shelf.progress(self.bid, 1)["flagged"], 1)
        self.heard(checks)
        self.assertEqual(len(self.asked), 4)  # checked, cannot be checked or failed: none is heard again
        self.save(["天亮了。", "“走吧，走吧。”"])  # the line was changed and made again by the page
        self.assertEqual([c["flag"] for c in self.heard(checks)], [False, True])
        self.assertEqual(self.asked[4:], ["“走吧，走吧。”"])

    def test_shutdown_finishes_one_active_check_without_starting_another(self):
        self.save(["天亮了。", "走吧。"])
        started, finish = threading.Event(), threading.Event()

        def check(path, text):
            started.set()
            finish.wait(5)
            return self.check(path, text)

        calls = books.LineChecks(self.shelf, check, log=self.logged.append)
        calls.ask(self.bid, 1)
        self.assertTrue(started.wait(5))
        closing = threading.Thread(target=calls.close)
        closing.start()
        try:
            for _ in range(200):
                if calls.closed:
                    break
                time.sleep(.005)
            self.assertTrue(calls.closed and closing.is_alive())
        finally:
            finish.set()
            closing.join(5)
        self.assertFalse(closing.is_alive())
        self.assertEqual(self.asked, ["天亮了。"])
        self.assertEqual(calls.waiting(self.bid, 1), 0)
        self.assertEqual(calls.ask(self.bid, 1), 0)

    def test_a_check_of_audio_that_was_replaced_meanwhile_is_dropped(self):
        def slow(path, text):
            st = self.shelf.state(self.bid, 1)
            st["results"][st["lines"][0]["key"]]["path"] = "studio/cache/another_take.wav"  # the line was made again while it was heard
            sf.write(os.path.join(self.ws, "studio/cache/another_take.wav"), np.zeros(1600), 16000)
            self.shelf.put_state(self.bid, 1, st)
            return {"cer": 0.9, "heard": "别的", "extra": 0}

        checks = books.LineChecks(self.shelf, slow, log=self.logged.append)
        self.save(["天亮了。"])
        self.assertEqual(self.heard(checks), [None])  # what was heard is not this audio's


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class BookApiCase(WorkspaceCase):
    version = "2.0"

    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": [clip("m1")], "阿花": [clip("h1")]})
        self.server = server
        self.engine = speech_engine(self, version=self.version)
        self.no_llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        self.no_llm.start()
        heard = mock.Mock()
        heard.transcribe = lambda path: "天亮了"
        self.client = TestClient(server.create_app(self.engine, line_checker=heard))

    def tearDown(self):
        self.client.post("/api/books/job/pause", params={"stop": True})
        self.wait()
        self.client.close()
        self.no_llm.stop()
        self.engine.close()
        super().tearDown()

    def upload(self, path, name=None):
        with open(path, "rb") as f:
            return self.client.post("/api/books", files={"file": (name or os.path.basename(path), f, "application/octet-stream")})

    def wait(self):
        for _ in range(500):
            v = self.client.get("/api/books/job").json()
            if v["state"] != "running" and not v["queue"]:
                return v
            time.sleep(0.02)
        self.fail("the job did not finish")

    def chapter(self, voice, extra=()):
        row = lambda label, v, text: {"label": label, "voice": v, "text": text, "mood": "auto", "req": {"text": text, "voice": v}}
        return [row("NARRATOR", "NARRATOR", "天亮了。"), row("老王", voice, "“走吧。”")] + [row(c, v, "“好。”") for c, v in extra]


class BookGenerationTest(BookApiCase):
    def test_open_a_book_save_lines_generate_in_the_background_and_export(self):
        b = self.upload(epub(self.ws)).json()
        self.assertEqual(([c["title"] for c in b["chapters"]], b["totals"]["chapters"]), (["第一章 出发", "第二章 山路"], 2))
        self.assertEqual(self.client.get(b["cover"]).status_code, 200)
        self.assertEqual(self.client.get("/api/books").json()["books"][0]["id"], b["id"])
        ch = self.client.get(f"/api/books/{b['id']}/chapters/1").json()
        self.assertEqual((ch["text"], ch["lines"], ch["progress"]["state"]), ("天亮了。\n“走吧。”老王说。", [], "new"))
        # the page split the chapter and gave 老王 a voice; it saves the lines with their requests
        lines = [{"label": "NARRATOR", "voice": "NARRATOR", "text": "天亮了。", "mood": "auto", "req": {"text": "天亮了。", "voice": "NARRATOR"}},
                 {"label": "老王", "voice": "阿明", "text": "“走吧。”", "mood": "auto", "req": {"text": "“走吧。”", "voice": "阿明", "mood": "happy"}}]
        r = self.client.put(f"/api/books/{b['id']}/chapters/1/lines", json={"lines": lines}).json()
        self.assertEqual(len(set(r["keys"])), 2)
        self.assertEqual(self.client.get(f"/api/books/{b['id']}").json()["characters"], {"老王": "阿明"})  # carried to the next chapters
        steps = ["generate", "export"] if shutil.which("ffmpeg") else ["generate"]
        v = self.client.post("/api/books/run", json={"book": b["id"], "chapters": [1], "steps": steps}).json()
        self.assertIn(v["state"], ("running", "done"))
        self.assertEqual(self.wait()["state"], "done")
        ch = self.client.get(f"/api/books/{b['id']}/chapters/1").json()
        self.assertTrue(all(x["res"] for x in ch["lines"]))
        self.assertEqual(self.client.get(ch["lines"][0]["res"]["url"]).status_code, 200)
        self.assertEqual([x["check"]["cer"] for x in ch["lines"]], [0.0, 1.5])  # what the stand-in check heard against each line
        self.assertEqual(ch["progress"]["flagged"], 1)
        en = [{"label": "NARRATOR", "voice": "NARRATOR", "text": "It was a cold day.", "mood": "auto", "req": {"text": "It was a cold day.", "voice": "NARRATOR"}}]
        self.client.put(f"/api/books/{b['id']}/chapters/2/lines", json={"lines": en})
        self.client.post("/api/books/run", json={"book": b["id"], "chapters": [2], "steps": ["generate"]})
        self.wait()
        self.assertIsNone(self.client.get(f"/api/books/{b['id']}/chapters/2").json()["lines"][0]["check"])  # English: not checked by a Mandarin recogniser
        if shutil.which("ffmpeg"):
            self.assertTrue(ch["export_url"] and ch["progress"]["exported"].startswith("001 第一章"))
            listed = self.client.get(f"/api/books/{b['id']}").json()["chapters"]  # the book lists it too: the iPhone app plays from there
            self.assertEqual([c["export_url"] for c in listed], [ch["export_url"], None])
            self.assertEqual(self.client.get(listed[0]["export_url"], headers={"Range": "bytes=0-9"}).status_code, 206)  # seeking
            path = os.path.join(self.ws, "studio/books", b["id"], "export", ch["progress"]["exported"])
            tags = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=title,album,artist,track:stream=codec_type", "-of", "default=nw=1", path],
                                  capture_output=True, text=True).stdout
            for want in ("TAG:title=第一章 出发", "TAG:album=测试之书", "TAG:artist=某作者", "TAG:track=1/2", "codec_type=video"):
                self.assertIn(want, tags)  # the cover is the attached picture
        # the page's saved line that it generated itself counts as done
        again = self.client.put(f"/api/books/{b['id']}/chapters/1/lines", json={"lines": ch["lines"]}).json()
        self.assertEqual(again["progress"]["done"], 2)
        if shutil.which("ffmpeg"):
            self.assertTrue(again["progress"]["exported"])  # the MP3 is still what the lines are
            changed = [dict(ch["lines"][0], text="天黑了。", req={"text": "天黑了。", "voice": "NARRATOR"}, res=None), ch["lines"][1]]
            later = self.client.put(f"/api/books/{b['id']}/chapters/1/lines", json={"lines": changed}).json()
            self.assertIsNone(later["progress"]["exported"])  # a line changed: the MP3 is out of date, Export makes it again

    def test_a_line_the_page_made_itself_is_checked_too(self):
        bid = self.upload(epub(self.ws)).json()["id"]
        url, lines = f"/api/books/{bid}/chapters/1", self.chapter("阿明")
        self.assertEqual(self.client.put(url + "/lines", json={"lines": lines}).json()["checking"], 0)  # no audio yet
        lines[1]["res"] = self.client.post("/api/tts", json=lines[1]["req"]).json()  # Play, Play All or Regenerate: the page asks for the line
        saved = self.client.put(url + "/lines", json={"lines": lines}).json()
        self.assertIn(saved["checking"], (0, 1))  # heard in the background from the moment it is saved
        for _ in range(500):
            got = self.client.get(url + "/checks").json()
            if got["checks"] and not got["checking"]:
                break
            time.sleep(0.02)
        c = got["checks"][saved["keys"][1]]  # the stand-in heard 天亮了 for “走吧。”
        self.assertEqual((list(got["checks"]), c["heard"], c["flag"], c["why"], c["extra"]), ([saved["keys"][1]], "天亮了", True, "words", 1))
        ch = self.client.get(url).json()
        self.assertEqual(([bool(x["check"]) for x in ch["lines"]], ch["progress"]["flagged"], ch["checking"]), ([False, True], 1, 0))
        self.assertEqual(self.client.get(f"/api/books/{bid}/chapters/9/checks").json(), {"checks": {}, "checking": 0})
        self.assertEqual(self.client.get("/api/books/ffffffffffff/chapters/1/checks").status_code, 404)
        self.assertEqual(self.client.get("/api/books/000000000000/chapters/1/checks").json(), {"checks": {}, "checking": 0}, "Your own chapter is not heard")


class VoxBookGenerationTest(BookGenerationTest):
    version = "voxcpm2"


class BookApiTest(BookApiCase):
    def test_book_and_chapter_reads_hold_one_snapshot_across_a_competing_delete(self):
        from concurrent.futures import ThreadPoolExecutor

        bid = self.upload(epub(self.ws)).json()["id"]
        path = f"/api/books/{bid}"
        get = books.Shelf.get

        def can_delete(shelf):
            # Deletes need the shelf lock. Probe from another thread because
            # the read itself can acquire that same lock more than once.
            if not shelf.lock.acquire(blocking=False):
                return False
            shelf.lock.release()
            return True

        def read(shelf, key):
            row = get(shelf, key)
            if key == bid:
                available.append(writer.submit(can_delete, shelf).result(timeout=5))
            return row

        with ThreadPoolExecutor(max_workers=1) as writer, mock.patch.object(books.Shelf, "get", read):
            for endpoint in (path, path + "/chapters/1"):
                available = []
                response = self.client.get(endpoint)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(available)
                self.assertFalse(any(available), endpoint)
        self.assertEqual(self.client.delete(path).status_code, 200)
        for endpoint in (path, path + "/chapters/1"):
            self.assertEqual(self.client.get(endpoint).status_code, 404)

    def test_phone_key_another_computer_needs_it(self):
        """With a phone key the studio answers other computers (the test client is one) only when they bring it, in the
        header or the query (AVPlayer's audio URLs); without one, as always, nothing is asked."""
        from fastapi.testclient import TestClient

        self.assertEqual(self.client.get("/api/books").status_code, 200)  # no key: nothing asked
        self.assertIsNone(self.server.phone_key())  # no key file in a new workspace
        self.write_json("studio/custom/x.json", {})
        with open(os.path.join(self.ws, "studio/custom/phone_key"), "w") as f:
            f.write("s3cret\n")
        key = self.server.phone_key()
        self.assertEqual(key, "s3cret")
        with TestClient(self.server.create_app(self.engine, key=key)) as phone:
            self.assertEqual(phone.get("/api/books").status_code, 401)
            self.assertEqual(phone.get("/api/books", headers={"X-Kakapo-Key": "wrong"}).status_code, 401)
            self.assertEqual(phone.get("/api/books", headers={"X-Kakapo-Key": "s3cret"}).status_code, 200)
            self.assertEqual(phone.get("/api/info", params={"key": "s3cret"}).status_code, 200)
            self.assertEqual(phone.get("/").status_code, 401)  # the page too: it can do everything the studio does

    def test_invalid_line_does_not_replace_personal_chapter_text_or_title(self):
        base = f"/api/books/{books.OWN}"
        chapter = self.client.get(base).json()["chapters"][0]
        url = f"{base}/chapters/{chapter['n']}"
        before = self.client.get(url).json()
        result = self.client.put(url + "/lines", json={"text": "Rejected", "lines": [{"req": {"speed": "bad"}}]})
        self.assertEqual(result.status_code, 400)
        after = self.client.get(url).json()
        self.assertEqual(after["text"], before["text"])
        self.assertEqual(after["chapter"]["title"], before["chapter"]["title"])

    def test_a_voice_changed_by_hand_becomes_the_books_and_saving_an_older_chapter_changes_nothing(self):
        bid = self.upload(epub(self.ws)).json()["id"]
        put = lambda n, lines: self.client.put(f"/api/books/{bid}/chapters/{n}/lines", json={"lines": lines}).json()["characters"]
        self.assertEqual(put(1, self.chapter("阿明")), {"老王": "阿明"})  # the first voice he is given
        self.assertEqual(put(2, self.chapter("阿明")), {"老王": "阿明"})
        self.assertEqual(put(2, self.chapter("阿花")), {"老王": "阿花"})  # changed by hand in chapter 2: the book's voice from now on
        older = self.chapter("阿明")
        older[0]["text"] = older[0]["req"]["text"] = "天亮了！"
        self.assertEqual(put(1, older), {"老王": "阿花"})  # a fix in chapter 1, where he still has the old voice
        self.assertEqual(put(1, self.chapter("阿明", [("小李", "阿明"), ("小张", "NARRATOR")])), {"老王": "阿花", "小李": "阿明"})  # a new character with a voice
        self.assertEqual(self.client.get(f"/api/books/{bid}/chapters/1").json()["characters"], {"老王": "阿花", "小李": "阿明"})

    def test_cast_automatically_gives_the_books_voice_and_casts_only_new_characters(self):
        self.write_json("clone/bank/voice_cards.json", {"阿明": {"profile": {}, "sound": {}}, "阿花": {"profile": {}, "sound": {}}})
        self.write_json(os.path.relpath(self.engine.cast_map, self.ws), {"小李": {"voice": "阿明", "reason": "the 小李 of another book"}})
        bid = self.upload(epub(self.ws)).json()["id"]
        self.client.patch(f"/api/books/{bid}", json={"characters": {"老王": "阿花"}})
        lines = self.chapter("NARRATOR", [("小张", "阿明")])  # split before 老王 had a voice; 小张 was given one by hand
        cast = lambda **more: self.client.post("/api/cast", json={"lines": lines, "book": bid, **more})
        r = cast().json()  # without the LLM: the book's voice is still given
        self.assertEqual((r["voices"], r["kept"], r["cast"], r["unknown"]), (["NARRATOR", "阿花", "阿明"], {"老王": "阿花"}, {}, []))
        lines += self.chapter("NARRATOR", [("小李", "NARRATOR")])[2:]  # and a character new to the book
        r = cast().json()
        self.assertEqual((r["voices"], r["unknown"]), (["NARRATOR", "阿花", "阿明", "NARRATOR"], ["小李"]))  # no LLM: 小李 waits, 老王 does not
        with mock.patch.object(self.server.llm, "ready", lambda: True), \
                mock.patch.object(self.server.script.casting, "cast", return_value={"小李": {"voice": "阿花", "reason": "fits", "note": ""}}) as asked:
            r = cast().json()
            self.assertEqual((r["voices"], r["kept"], sorted(r["cast"])), (["NARRATOR", "阿花", "阿明", "阿花"], {"老王": "阿花"}, ["小李"]))
            # only the new character is asked for (not taken from the bank's file); the others' voices are known to casting
            self.assertEqual((asked.call_args[1]["only"], asked.call_args[0][2]), (["小李"], {"老王": {"voice": "阿花"}, "小张": {"voice": "阿明"}}))
            asked.return_value = {c: {"voice": "阿明", "reason": "fits", "note": ""} for c in ("老王", "小张", "小李")}
            r = cast(everyone=True).json()  # the separate action: everyone again
            self.assertEqual((r["voices"], asked.call_args[1]["only"], r["kept"]), (["NARRATOR", "阿明", "阿明", "阿明"], ["小张", "小李", "老王"], {}))
            self.assertEqual(r["characters"], {"老王": "阿明", "小张": "阿明", "小李": "阿明"})  # and what they got is the book's from now on
        with open(self.engine.cast_map) as f:  # a book keeps its own characters: the bank's file is as it was
            self.assertEqual(list(json.load(f)), ["小李"])
        self.assertEqual(self.client.post("/api/cast", json={"lines": lines, "book": "0123456789ab"}).status_code, 404)

    def test_listen_and_remember_only_the_current_take(self):
        bid = self.upload(epub(self.ws)).json()["id"]
        url, lines = f"/api/books/{bid}/chapters/1", self.chapter("阿明")
        lines[1]["res"] = self.client.post("/api/tts", json=lines[1]["req"]).json()
        saved = self.client.put(url + "/lines", json={"lines": lines}).json()
        key = saved["keys"][1]
        ticket = saved["take_choices"][saved["ids"][1]]["ticket"]
        def listen(choice, **kwargs):
            body = dict(index=1, key=key, path=lines[1]["res"]["path"], choice=choice)
            return self.client.post(url + "/listen", json={**body, **kwargs})

        self.assertEqual(listen("accept", path="stale.wav").status_code, 409)
        self.assertEqual(listen("reject", key="stale").status_code, 409)
        self.assertEqual(listen("correct", kind="bad").status_code, 400)
        self.assertEqual(listen("notes").json(), {"notes": []})
        self.assertTrue(listen("correct", note="Soften the last word.").json()["remembered"])
        self.assertEqual(listen("notes").json()["notes"][0]["note"], "Soften the last word.")
        self.assertTrue(listen("correct", note="").json()["remembered"])
        self.assertEqual(listen("notes").json(), {"notes": []})
        self.assertEqual(listen("accept").status_code, 409)
        self.assertTrue(listen("accept", ticket=ticket).json()["logged"])
        self.assertIn("signal", listen("review").json()["checked"])

    def test_compare_same_line_listen_save_tie_and_withdraw(self):
        from pathlib import Path
        from types import SimpleNamespace

        from kakapo.studio import take_comparisons
        from tests.test_projects_api import wav_bytes

        bid = self.upload(epub(self.ws)).json()["id"]
        url = f"/api/books/{bid}/chapters/1"
        history = Path(self.ws, "studio/books", bid, "comparisons.json")
        source = dict(index=0)

        def generate(number, text="“走吧。”", voice="阿明"):
            previous = self.client.get(url).json()["lines"]
            path = f"take-{number}.wav"
            Path(self.ws, path).write_bytes(wav_bytes(freq=407 + number * 5))
            one = dict(text=text, voice=voice, req=dict(text=text, voice=voice, take=number),
                       id=previous[0]["id"] if previous else "line-one", res=dict(path=path, dur=1))
            done = self.client.put(url + "/lines", json=dict(lines=[one]))
            self.assertEqual(done.status_code, 200, done.text)
            source.update(key=done.json()["keys"][0], path=path)

        def call(choice="compare", expected=200, **body):
            r = self.client.post(url + "/listen", json=dict(**source, choice=choice, **body))
            self.assertEqual(r.status_code, expected, r.text)
            return r.json()

        generate(1)
        self.assertEqual(call()["alternatives"], [])
        generate(2, text="“好。”")
        generate(3, voice="阿花")
        generate(4)
        link = call()
        self.assertTrue(link["enabled"])
        self.assertEqual(len(link["alternatives"]), 1)
        previous = link["alternatives"][0]
        self.assertEqual(self.client.get(previous["url"]).content, Path(self.ws, "take-1.wav").read_bytes())
        self.assertFalse(history.exists())
        ticket = previous["ticket"]
        call("save_pair", 409, ticket="stale", rating="tie")
        call("save_pair", 400, ticket=ticket, rating="invented")
        call("save_pair", 400, ticket=ticket, rating="tie", note="unrelated")
        self.assertFalse(history.exists())
        saved = call("save_pair", ticket=ticket, rating=previous["key"], note="pacing")["alternatives"][0]
        self.assertEqual(saved["choice"], previous["key"])
        self.assertEqual(call()["alternatives"][0], saved)
        self.assertNotIn("走吧", history.read_text())
        record, = json.loads(history.read_text()).values()
        self.assertFalse(record["training_allowed"])
        self.assertEqual({s["variation"] for s in record["takes"]}, {1, 4})
        self.assertEqual(self.client.get(url).json()["lines"][0]["res"]["path"], source["path"])
        call("save_pair", 409, ticket=ticket, rating="tie")
        updated = call("save_pair", ticket=saved["ticket"], rating="tie")["alternatives"][0]
        self.assertEqual(updated["choice"], "tie")
        call("withdraw_pair", 409, ticket=saved["version"])
        generate(5)
        call("save_pair", 409, ticket=updated["ticket"], rating="neither")
        self.assertTrue(call("withdraw_pair", ticket=updated["version"])["withdrawn"])
        self.assertFalse(history.exists())
        self.assertFalse(call()["history"])
        fresh = call()["alternatives"][0]
        shelf = books.Shelf(self.ws)
        with shelf.lock:
            line = shelf.view(bid, 1)[0][0]
            vote = SimpleNamespace(index=0, ticket=fresh["ticket"], rating="neither", note="")
            with self.assertRaises(ValueError):
                take_comparisons.compare(shelf, bid, 1, line, str, False, vote=vote)
            self.assertFalse(history.exists())
            saved = take_comparisons.compare(shelf, bid, 1, line, str, True, vote=vote)
            self.assertEqual(saved["alternatives"][0]["choice"], "neither")
            record = saved["history"][0]
            path = shelf.chapters.arts.path(fresh["key"])
            path.write_bytes(wav_bytes(freq=666))
            vote.ticket = saved["alternatives"][0]["ticket"]
            with self.assertRaises(take_comparisons.Changed):
                take_comparisons.compare(shelf, bid, 1, line, str, True, vote=vote)
            path.unlink()
            take_comparisons.withdraw(shelf, bid, 1, record["version"])
            self.assertFalse(history.exists())

        # The second chapter may go away. Its feedback must remain revocable without its audio.
        url = f"/api/books/{bid}/chapters/2"
        generate(6)
        generate(7)
        new_ticket = call()["alternatives"][0]["ticket"]
        saved = call("save_pair", ticket=new_ticket, rating="tie")["history"][0]
        self.assertEqual(saved["chapter"], 2)
        shelf.merge(bid, 1)
        url = f"/api/books/{bid}/chapters/1"
        generate(8)
        self.assertEqual(call()["history"], [saved])
        before = history.read_text()
        history.write_text('{"bad":{"version":"x","training_allowed":false}}')
        call("compare", 400)
        self.assertIn("bad", history.read_text())
        history.write_text(before)
        self.assertTrue(call("withdraw_pair", ticket=saved["version"])["withdrawn"])
        self.assertFalse(history.exists())

    def test_book_comparisons_can_be_withdrawn_after_a_reset_with_feedback_off(self):
        from pathlib import Path

        from fastapi.testclient import TestClient

        from tests.test_projects_api import wav_bytes

        upload = self.client.post("/api/books", files={"file": ("one.md", b"# One\n\nHello.\n", "text/markdown")})
        book = "/api/books/" + upload.json()["id"]
        chapter = book + "/chapters/1"
        history = book + "/comparisons"
        for take in (1, 2):
            path = f"word-{take}.wav"
            Path(self.ws, path).write_bytes(wav_bytes(freq=400 + take * 5))
            req = dict(text="Hello.", voice="NARRATOR", take=take)
            line = dict(**req, id="one", req=req, res=dict(path=path, dur=1))
            saved = self.client.put(chapter + "/lines", json=dict(lines=[line]))
            self.assertTrue(saved.is_success, saved.text)
        take = dict(index=0, key=saved.json()["keys"][0], path=path)
        pair = self.client.post(chapter + "/listen", json=dict(**take, choice="compare")).json()["alternatives"][0]
        vote = dict(**take, choice="save_pair", rating="tie", ticket=pair["ticket"])
        result = self.client.post(chapter + "/listen", json=vote).json()
        version = result["history"][0]["version"]
        self.assertTrue(self.client.post(chapter + "/reset").is_success)

        with mock.patch.dict(os.environ, KAKAPO_FEEDBACK="off"):
            client = TestClient(self.server.create_app(self.engine, line_checker=None))
        self.addCleanup(client.close)
        listing = client.get(history)
        self.assertEqual(listing.headers["cache-control"], "no-store")
        self.assertEqual(listing.json(), {"history": [dict(chapter=1, position=1, version=version)]})
        self.assertEqual(client.get("/api/books/000000000000/comparisons").status_code, 400)
        self.assertEqual(client.get("/api/books/ffffffffffff/comparisons").status_code, 404)
        self.assertEqual(client.delete(history + "/stale").status_code, 409)
        self.assertEqual(client.delete(history + "/" + version).json(), {"withdrawn": True})
        self.assertEqual(client.delete(history + "/" + version).status_code, 409)
        self.assertEqual(client.get(history).json(), {"history": []})
        self.assertEqual(client.get(chapter).json()["lines"], [])

    def test_labelled_script_needs_no_model_in_parse_or_book_queue(self):
        text = "[Door opens]\nAnna: Hello.\n旁白：天黑了。\n阿明：你来了。"
        path = os.path.join(self.ws, "visit.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write("# A visit\n\n" + text)
        b = self.upload(path).json()
        preview = self.client.post("/api/parse", json={"text": text}).json()
        self.assertEqual(preview["method"], "script")
        self.client.post("/api/books/run", json={"book": b["id"], "chapters": "remaining", "steps": ["split"]})
        self.assertEqual(self.wait()["state"], "done")
        lines = self.client.get(f"/api/books/{b['id']}/chapters/1").json()["lines"]
        for result in (lines, preview["lines"]):
            self.assertEqual([(x["label"], x["text"]) for x in result],
                             [("Anna", "Hello."), ("NARRATOR", "天黑了。"), ("阿明", "你来了。")])
        self.server.llm.ensure.assert_not_called()

    def test_a_split_without_the_llm_stops_the_job_with_a_clear_message(self):
        b = self.upload(epub(self.ws)).json()
        self.client.post("/api/books/run", json={"book": b["id"], "chapters": "remaining", "steps": ["split", "generate"]})
        v = self.wait()
        self.assertEqual(v["state"], "failed")
        self.assertIn("LLM is not available", v["error"])

    def test_bad_books_and_edits(self):
        bad = os.path.join(self.ws, "x.xyz")
        with open(bad, "w") as f:
            f.write("x")
        self.assertEqual(self.upload(bad).status_code, 400)
        self.assertEqual(self.client.get("/api/books/0123456789ab").status_code, 404)
        self.assertEqual(self.client.get("/api/books/..%2F..%2Fetc").status_code, 404)
        b = self.upload(epub(self.ws)).json()
        s = self.client.patch(f"/api/books/{b['id']}", json={"title": "改名", "chapters": [{"n": 1, "include": False}]}).json()
        self.assertEqual((s["title"], s["totals"]["chapters"]), ("改名", 1))
        self.assertEqual(self.client.post(f"/api/books/{b['id']}/chapters/1/export").status_code, 409)  # nothing generated yet
        est = self.client.get(f"/api/books/{b['id']}/estimate").json()
        self.assertEqual(est["chapters"], 1)
        self.assertGreater(est["total_s"], 0)
        self.assertTrue(self.client.delete(f"/api/books/{b['id']}").json()["ok"])
        self.assertEqual(self.client.get("/api/books").json()["books"], [])


if __name__ == "__main__":
    unittest.main()
