"""Designed voices (casting/design.py), the casting that asks for them (casting/cast.py's fit rules), the book job that
designs them (books.Runner) and the studio's design job, with stand-ins for Breeze TTS 2, the scorers and the chat model."""
import importlib.util
import os
import re
import sys
import time
import unittest
from unittest import mock

import numpy as np

from kakapo import books
from kakapo.casting import cast as casting
from kakapo.casting import design
from tests.helpers import WorkspaceCase, clip, speech_engine
from tests.test_books import Stand, epub

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
CARDS = {"A": {"profile": {"gender": "男", "age": "青年"}, "sound": {}}, "B": {"profile": {"gender": "男", "age": "中年"}, "sound": {}},
         "C": {"profile": {"gender": "女", "age": "青年"}, "sound": {}}}


def fake_ask(profiles):
    """The chat model: a character's profile from `profiles` (by the name in the prompt), a ranking of the voices offered."""
    def ask(prompt, schema, max_tokens=0):
        if "ranking" in schema["properties"]:
            names = schema["properties"]["ranking"]["items"]["enum"]
            return {"ranking": names[:schema["properties"]["ranking"]["minItems"]], "why": "最合适"}
        who = re.search(r"人物“(.+?)”", prompt).group(1)
        return {"identity": "", "personality": ["稳重"], "speech": "平", **profiles[who]}
    return ask


class FitRulesTest(unittest.TestCase):
    def test_gender_and_age_bands(self):
        self.assertTrue(casting.age_fits("青年", "中年"))
        self.assertTrue(casting.age_fits("老年", "中年"))
        self.assertFalse(casting.age_fits("青年", "老年"))  # two bands apart
        self.assertFalse(casting.age_fits("儿童", "青年"))  # a child only fits a child, both ways
        self.assertFalse(casting.age_fits("青年", "儿童"))
        self.assertTrue(casting.age_fits("儿童", "儿童"))
        self.assertTrue(casting.age_fits("不明", "儿童") and casting.age_fits("老年", None))
        self.assertTrue(casting.gender_fits("男", "不明") and not casting.gender_fits("男", "女"))

    def cast(self, lines, profiles, **kw):
        with mock.patch.object(casting.llm, "ask", fake_ask(profiles)):
            return casting.cast(lines, CARDS, log=lambda m: None, **kw)

    def test_nothing_fits_a_main_character_is_designed_a_minor_one_gets_the_extra(self):
        lines = [{"label": "老王", "voice": "N", "text": f"第{k}句。"} for k in range(3)] + [{"label": "小妹", "voice": "N", "text": "哥哥！"}]
        profiles = {"老王": {"gender": "男", "age": "老年"}, "小妹": {"gender": "女", "age": "儿童"}}
        res = self.cast(lines, profiles, rules=True, design=True)
        self.assertEqual(res["老王"]["voice"], "B")  # 中年 is next to 老年: it fits, and it is free
        self.assertEqual((res["小妹"]["voice"], res["小妹"]["design"], res["小妹"]["note"]), (None, "extra", "no female child voice"))
        # B is another main character's voice in the book: nothing fits 老王 any more
        res = self.cast(lines, profiles, rules=True, design=True, reserved={"B"})
        self.assertEqual((res["老王"]["voice"], res["老王"]["design"], res["老王"]["note"]), (None, "main", "no free male old voice"))
        # a voice that fits but speaks in this text is not free for a main character either
        lines2 = lines + [{"label": "B", "voice": "B", "text": "嗯。"}]
        self.assertEqual(self.cast(lines2, profiles, rules=True, design=True, only=["老王", "小妹"])["老王"]["design"], "main")
        # counts from the whole book make a character with one line here a main one
        res = self.cast(lines, profiles, rules=True, design=True, counts={"小妹": 12})
        self.assertEqual(res["小妹"]["design"], "main")

    def test_without_design_every_voice_is_ranked_and_the_note_says_what_did_not_fit(self):
        lines = [{"label": "小妹", "voice": "N", "text": "哥哥！"}]
        res = self.cast(lines, {"小妹": {"gender": "女", "age": "儿童"}}, rules=True, design=False)
        self.assertIn(res["小妹"]["voice"], CARDS)
        self.assertIn("Breeze TTS 2", res["小妹"]["note"])
        # without the rules (a book cast from the bank's voices), as before
        self.assertNotIn("design", self.cast(lines, {"小妹": {"gender": "女", "age": "儿童"}})["小妹"])

    def test_a_job_that_designs_only_bigger_parts_gives_the_others_the_closest_voice(self):
        """design_lines (the iPhone's jobs): a character with fewer lines in the book is designed nothing, not even the
        shared extra; they get a voice that fits even when it is not free, else the best of every voice."""
        lines = [{"label": "老王", "voice": "N", "text": f"第{k}句。"} for k in range(3)] + [{"label": "小妹", "voice": "N", "text": "哥哥！"}]
        profiles = {"老王": {"gender": "男", "age": "老年"}, "小妹": {"gender": "女", "age": "儿童"}}
        res = self.cast(lines, profiles, rules=True, design=True, reserved={"B"}, design_lines=20, counts={"老王": 17, "小妹": 1})
        self.assertEqual((res["老王"]["voice"], res["老王"].get("design")), ("B", None))  # another main character's, as it is the one that fits
        self.assertIn("fewer than 20 lines", res["老王"]["note"])
        self.assertIn(res["小妹"]["voice"], CARDS)  # no child voice: the best of every voice, and no extra designed
        self.assertNotIn("design", res["小妹"])
        # a bigger part is still designed its own
        res = self.cast(lines, profiles, rules=True, design=True, reserved={"B"}, design_lines=20, counts={"老王": 69, "小妹": 1})
        self.assertEqual(res["老王"]["design"], "main")
        # and with the book's casting "design" (every main character designed), a small part is not
        res = self.cast(lines, profiles, rules=True, design="always", design_lines=20, counts={"老王": 17, "小妹": 1})
        self.assertEqual(res["老王"]["voice"], "B")

    def test_design_always_designs_every_main_character(self):
        lines = [{"label": "老王", "voice": "N", "text": f"第{k}句。"} for k in range(3)]
        res = self.cast(lines, {"老王": {"gender": "男", "age": "中年"}}, rules=True, design="always")
        self.assertEqual(res["老王"]["design"], "main")

    def test_the_whole_book_is_the_evidence_of_a_profile(self):
        asked = []

        def ask(prompt, schema, max_tokens=0):
            asked.append(prompt)
            return fake_ask({"老王": {"gender": "男", "age": "中年"}})(prompt, schema, max_tokens)

        with mock.patch.object(casting.llm, "ask", ask):
            casting.cast([{"label": "老王", "voice": "N", "text": "走吧。"}], CARDS, log=lambda m: None, rules=True, design=True,
                         evidence={"老王": (["第一章的话。", "第九章的话。"], ["老王是个船工。"])})
        self.assertIn("第九章的话", asked[0])
        self.assertIn("老王是个船工", asked[0])


class DescriptionTest(unittest.TestCase):
    def test_a_description_says_only_the_voice(self):
        p = {"gender": "男", "age": "老年"}
        v = {"pitch": "偏低", "timbre": ["沙哑", "浑厚", "不在表里"], "pace": "慢"}
        self.assertEqual(design.sentence(p, v, "zh"), "一位老年男性的声音，音调偏低，嗓音沙哑、浑厚，语速慢。")
        self.assertEqual(design.sentence(p, v, "en"), "An elderly man's voice: low-pitched, raspy, rich and resonant, slow pace.")
        self.assertEqual(design.template({"gender": "女", "age": "儿童"}, "en"), "A young girl's voice.")
        self.assertEqual(design.template({}, "zh"), "一个成年人的声音。")
        with mock.patch.object(design, "sentence", side_effect=RuntimeError):  # (never reached: the chat model fails first)
            pass
        failing = mock.Mock(side_effect=RuntimeError("no chat model"))
        self.assertEqual(design.describe("老王", p, [], "zh", ask=failing), "一位老年男性的声音。")

    def test_a_failed_check_adds_fixed_words(self):
        import os

        from kakapo.tts import degree
        # The words Breeze TTS 2's manifest declares as pulling its voice up or down.
        breeze = degree.declared(os.path.join(os.path.dirname(design.__file__), "..", "plugins", "breezeblue.breeze-tts2"), "design_voice/1")
        revise = lambda d, problems, lang, k: design.revise(d, problems, lang, k, breeze)  # noqa: E731
        d = "A man's voice."
        self.assertEqual(revise(d, ["pitch high"], "en", 0), "A man's voice. Very low-pitched and deep.")
        self.assertEqual(revise(d, ["like 林小安"], "en", 0), "A man's voice. A husky, slightly raspy timbre.")
        self.assertEqual(revise(d, ["like 林小安"], "en", 1), "A man's voice. A bright, clear timbre.")
        twice = revise(revise(d, ["words"], "en", 0), ["words"], "en", 1)
        self.assertEqual(twice.count("clearly"), 1)  # the same words are not added twice
        # a pitch word is changed, not contradicted, and words that make Breeze shout go
        d = "一位老年男性的声音，音调偏低，嗓音粗犷、洪亮、苍老，语速快。"
        once = revise(d, ["pitch high"], "zh", 0)
        self.assertEqual(once, "一位老年男性的声音，音调很低，嗓音粗犷、苍老，语速中等。")
        twice = revise(once, ["pitch high"], "zh", 1)
        self.assertEqual(twice, once + " 嗓音低沉。")
        self.assertEqual(revise(twice, ["pitch high"], "zh", 1), twice)  # nothing left to change
        self.assertEqual(revise("一位青年女性的声音，音调很低，嗓音低沉、柔和。", ["pitch low"], "zh", 0), "一位青年女性的声音，音调偏高，嗓音柔和。")
        self.assertEqual(revise("An old man's voice: high-pitched, booming, raspy, quick pace.", ["pitch high"], "en", 0),
                         "An old man's voice: very low-pitched, raspy, unhurried pace.")
        # A design model that names no such words keeps them: only the pitch word changes.
        self.assertEqual(design.revise("一位老年男性的声音，音调偏低，嗓音洪亮，语速快。", ["pitch high"], "zh", 0),
                         "一位老年男性的声音，音调很低，嗓音洪亮，语速快。")
        self.assertEqual(design.pitch_problem(230, "男", "中年"), "high")
        self.assertEqual(design.pitch_problem(120, "女", "青年"), "low")
        self.assertEqual(design.pitch_problem(200, "男", "儿童"), "low")
        self.assertIsNone(design.pitch_problem(150, "不明", "中年"))

    def test_clip_texts_are_the_characters_own_when_they_take_5_to_9_seconds(self):
        own = [{"text": "这句话的长度刚好能说上六七秒钟，用来做参考片段正合适。", "mood": "auto"},
               {"text": "太短了。", "mood": "neutral"}, {"text": "你凭什么拿走我的东西，这些本来都是我辛辛苦苦攒下来的！", "mood": "angry"}]
        texts = design.neutral_texts(own, "zh")
        self.assertEqual((len(texts), texts[0]), (design.NEUTRAL_CLIPS, own[0]["text"]))  # then built-in sentences
        self.assertEqual(design.mood_texts(own, "angry", "zh")[0], own[2]["text"])
        self.assertEqual(design.moods_of(own), ["angry", "happy", "sad", "fearful", "disgusted", "surprised"])  # all six, its own first
        self.assertEqual(design.moods_of([{"text": "x", "mood": "melancholic"}])[0], "sad")
        self.assertEqual(design.moods_of([]), design.MOODS)
        self.assertEqual(design.spread(list(range(10)), 3), [0, 4, 9])
        self.assertEqual((design.lang_of(["Hello there."]), design.lang_of(["你好。"])), ("en", "zh"))

    def test_the_page_words_build_the_designers_sentence(self):  # the studio's form builds it as dsSentence does from these
        w = design.page_words()
        gs, ages = {"male": "男", "female": "女", "": "不明"}, {"child": "儿童", "young": "青年", "middle": "中年", "old": "老年", "": "不明"}
        voice = {"pitch": "偏低", "timbre": ["沙哑", "苍老"], "pace": "慢"}
        for g in gs:
            for a in ages:
                prof, z = {"gender": gs[g], "age": ages[a]}, w["zh"]
                zh = z["sep"].join([z["voice"].replace("{who}", w["who"]["zh"][f"{g}|{a}"]), z["pitch"].replace("{w}", voice["pitch"]),
                                    z["timbre"].replace("{w}", z["and"].join(voice["timbre"])), z["pace"].replace("{w}", voice["pace"])]) + z["end"]
                self.assertEqual(zh, design.sentence(prof, voice, "zh"))
                self.assertTrue(design.sentence(prof, voice, "en").startswith(w["who"]["en"][f"{g}|{a}"] + "'s voice: "))
                if g:
                    self.assertTrue(re.search(z["gender"][g], zh))
                if a:
                    self.assertTrue(re.search(z["age"][a], zh), (a, zh))


class FeelingTest(unittest.TestCase):
    def test_the_feeling_a_direction_starts_with(self):
        from kakapo.director import feeling_of
        cases = {"愤怒，声音很大": "angry", "略带悲伤，声音轻": "sad", "惊恐，声音发抖": "fearful", "惊讶，提高音调": "surprised",
                 "冷笑着，不屑": "disgusted", "带着笑意，轻松": "happy", "slightly irritated, firm": "angry", "sad, soft voice": "sad",
                 "语速稍慢，音量小": None, "无奈，语气平缓": None, "": None, None: None}
        self.assertEqual({w: feeling_of(w) for w in cases}, cases)


class FakeBreeze:
    """Breeze TTS 2's worker: every take is made, and heard as written."""

    def __init__(self):
        self.takes = []

    def take(self, text, out, instruct=None, ref=None, ref_text=None, hear=True, description=None, lang=None):
        # the one instruction the model is given: a new voice's description, then how the take is said
        instruct = (description or "") + (instruct or "") if description is not None else instruct
        self.takes.append({"text": text, "out": os.path.basename(out), "instruct": instruct, "ref": ref})
        open(out, "wb").close()
        return {"ok": True, "dur": 6.0, "heard": text}


class FakeScorer:
    """CAM++: the anchor one direction, clones near it, a first angry take far from it; MERaLiON: a take's mood is in its name."""

    def __init__(self, far=("angry_0.wav",)):
        self.far = far

    def mos(self, path):
        return 2.0

    def emb(self, path):
        name = os.path.basename(path)
        cos = 1.0 if name.startswith("anchor") else 0.5 if name in self.far else 0.85
        return np.array([cos, np.sqrt(1 - cos ** 2), 0.0])

    def emotions(self, path):
        name = os.path.basename(path)
        mood = next((m for m in design.MOODS if name.startswith(m)), "neutral")
        return {m: (0.6 if m == mood else 0.3 if m == "neutral" else 0.02) for m in ["neutral", *design.MOODS]} if mood != "neutral" else \
            {m: (0.8 if m == "neutral" else 0.03) for m in ["neutral", *design.MOODS]}


class DesignVoiceTest(WorkspaceCase):
    def spec(self, **kw):
        return {"character": "老王", "description": "一位中年男性的声音。", "profile": {"gender": "男", "age": "中年"}, "lines": [], "lang": "zh", "moods": ["angry", "happy"], **kw}

    def test_a_failed_pitch_check_revises_the_description_with_the_same_seed(self):
        b = FakeBreeze()
        with mock.patch.object(design, "pitch", side_effect=[230.0, 150.0]):
            made = design.design_voice(self.spec(), b, FakeScorer(), {"林小安": np.array([0.3, 0.95, 0.0])}, self.ws)
        anchors = [t for t in b.takes if t["out"].startswith("anchor")]
        self.assertEqual(len(anchors), 2)
        self.assertIn(design.LOWER["zh"], anchors[1]["instruct"])  # revised, not re-rolled
        self.assertEqual((made["flag"], made["description"]), ([], "一位中年男性的声音。 " + design.LOWER["zh"]))
        self.assertEqual(made["anchor"]["path"], os.path.join(self.ws, "anchor_1.wav"))
        kinds = [c["kind"] for c in made["clips"]]
        self.assertEqual(kinds.count("clone"), design.NEUTRAL_CLIPS)
        self.assertTrue(all(t["ref"] == made["anchor"]["path"] for t in b.takes if not t["out"].startswith("anchor")))
        # the first angry take drifted from the voice: made again milder; the others kept as they were
        self.assertEqual(made["moods"], {"angry": 3, "happy": 3})
        self.assertIn("angry_0_mild.wav", [t["out"] for t in b.takes])
        self.assertTrue(next(t for t in b.takes if t["out"] == "angry_0_mild.wav")["instruct"].startswith(design.MILDER["zh"]))

    def test_a_voice_that_keeps_failing_is_flagged_with_its_best_take(self):
        with mock.patch.object(design, "pitch", return_value=260.0):
            made = design.design_voice(self.spec(moods=[]), FakeBreeze(), FakeScorer(), {}, self.ws)
        self.assertEqual(made["flag"], ["pitch high"])
        self.assertEqual(made["anchor"]["path"], os.path.join(self.ws, "anchor_0.wav"))  # none better: the first

    def test_an_anchor_is_not_made_again_from_the_same_description(self):
        b = FakeBreeze()
        with mock.patch.object(design, "pitch", return_value=260.0):
            made = design.design_voice(self.spec(description="一位中年男性的声音，音调很低，嗓音低沉。", moods=[]), b, FakeScorer(), {}, self.ws)
        self.assertEqual(len([t for t in b.takes if t["out"].startswith("anchor")]), 1)  # the same seed would make the same take
        self.assertEqual(made["flag"], ["pitch high"])

    def test_moods_are_heard_against_the_voices_own_calm_clips(self):
        class Angry(FakeScorer):  # a voice MERaLiON hears as angry even when calm
            def emotions(self, path):
                name = os.path.basename(path)
                s = {"neutral": 0.01, **{m: 0.02 for m in design.MOODS}, "angry": 0.9}
                if name.startswith("sad"):
                    s.update(angry=0.5, sad=0.4)  # still angry on top, but sad rose most
                if name.startswith("happy"):
                    s.update(angry=0.85, sad=0.1)  # nothing rose enough
                return s
        b = FakeBreeze()
        with mock.patch.object(design, "pitch", return_value=150.0):
            made = design.design_voice(self.spec(moods=["angry", "sad", "happy"]), b, Angry(), {}, self.ws)
        self.assertEqual(made["moods"], {"sad": 3})
        self.assertFalse([t for t in b.takes if t["out"].startswith("angry")])  # angry cannot rise over 0.9: not made

    def test_too_like_another_voice_is_a_failed_check(self):
        with mock.patch.object(design, "pitch", return_value=150.0):
            made = design.design_voice(self.spec(moods=[]), FakeBreeze(), FakeScorer(), {"林小安": np.array([0.9, 0.43, 0.0])}, self.ws)
        self.assertEqual(made["flag"], ["like 林小安"])

    def test_a_name_taken_by_another_voice_gets_the_books_title(self):
        bank = mock.Mock(bank={"老王": [], "小李": []})
        cards = {"小李": {"designed": {"character": "小李", "book": "b1"}}}
        self.assertEqual(design.voice_name(bank, cards, "老王", "长河", "b1"), "老王 · 长河")
        self.assertEqual(design.voice_name(bank, cards, "小李", "长河", "b1"), "小李")  # designed for them before: the same voice
        self.assertEqual(design.extra_name("女", "儿童", "zh"), "群演·女孩")


class VoiceMoodsTest(WorkspaceCase):
    """Mood clips for a recorded voice: Breeze in direction mode from its standing clip, for the moods it lacks."""

    def wav(self, name, amp=0.1):
        import soundfile as sf

        os.makedirs(os.path.join(self.ws, "rec"), exist_ok=True)
        sf.write(os.path.join(self.ws, "rec", name + ".wav"), amp * np.sin(np.arange(6 * 16000) * 0.05), 16000)
        return f"rec/{name}.wav"

    @unittest.skipUnless(all(importlib.util.find_spec(m) for m in ("torch", "torchaudio", "librosa")), "measures the made clips: needs torch, torchaudio and librosa")
    def test_a_recorded_voice_gets_clips_of_the_moods_it_lacks_and_they_are_used(self):
        from kakapo.pipeline.addvoice import label_moods
        from kakapo.tts.base import VoiceBank

        calm = {"neutral": 0.8, **{m: 0.03 for m in design.MOODS}}
        refs = [clip(f"n{i}", audio=self.wav(f"n{i}", 0.02), quality=3.0 - i * 0.1, loud=-37.0, emotion_scores=calm) for i in range(3)] \
            + [clip(f"a{i}", audio=self.wav(f"a{i}", 0.02), emotion="angry", loud=-37.0) for i in range(2)]
        self.write_json("clone/bank/bank.json", {"W": refs})

        class Takes(FakeBreeze):  # real audio: the clips are measured and levelled
            def take(self, text, out, **kw):
                r = super().take(text, out, **kw)
                import soundfile as sf

                sf.write(out, 0.1 * np.sin(np.arange(6 * 16000) * 0.05), 16000)
                return r

        class Scorer(FakeScorer):
            def emb(self, path):  # the first happy take is someone else
                return np.array([-0.5, 0.866, 0.0]) if os.path.basename(path) == "happy_0.wav" else super().emb(path)

            def utmos(self, y):
                return 2.5

        b, bank = Takes(), VoiceBank()
        res = design.voice_moods("W", ["angry", "happy", "sad"], bank, b, Scorer())
        self.assertEqual((res["moods"], res["kept_own"]), ({"happy": 3, "sad": 3}, {"angry": 2}))  # its own angry clips are kept
        self.assertEqual({t["ref"] for t in b.takes}, {os.path.join(self.ws, "rec/n0.wav")})  # from its standing clip
        self.assertIn("happy_0_mild.wav", [t["out"] for t in b.takes])  # not the voice: made once more, milder
        bank = VoiceBank()
        made = [r for r in bank.bank["W"] if design.made_clip(r)]
        self.assertEqual(len(made), 6)
        self.assertTrue(all(abs(r["loud"] - -37.0) < 1.0 for r in made))  # at the voice's own loudness
        self.assertEqual(bank.mood_ref("W", "happy")["id"][:5], "made_")
        self.assertIn(bank.mood_ref("W", "angry")["id"], ("a0", "a1"))
        self.assertEqual(bank.pick_ref("W")["id"], "n0")  # calm lines: its own clip, as before

        again = design.voice_moods("W", ["happy"], bank, Takes(), Scorer())  # made again: the old ones go
        self.assertEqual(again["moods"], {"happy": 3})
        self.assertEqual(len([r for r in VoiceBank().bank["W"] if design.made_clip(r)]), 3)

        both = label_moods([dict(r) for r in VoiceBank().bank["W"]], self.ws, Scorer())  # clips added later: made ones keep their mood
        self.assertEqual(sorted(r["emotion"] for r in both if design.made_clip(r)), ["happy"] * 3)


class RunnerDesignTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.shelf = books.Shelf(self.ws)
        self.bid = self.shelf.add(epub(self.ws), "b.epub")["id"]
        self.s, self.calls, self.voices = Stand(self.ws), [], ["N", "阿明"]

        def split(text, known, partial, on_chunk, before=""):
            self.calls.append(("split", "累" in text))
            return self.s.split(text, known, partial, on_chunk)

        def cast(lines, names, have, book=None, **kw):
            self.calls.append(("cast", tuple(names), *kw.items()))
            return {"老王": {"design": "main", "profile": {"gender": "男", "age": "老年"}, "note": "no free male old voice"}}

        def design_(bid, requests, progress, should_stop):
            self.calls.append(("design", tuple(requests)))
            progress(1, "designing 老王")
            self.voices.append("老王")
            return {"老王": "老王"}

        self.runner = books.Runner(self.shelf, split, self.s.speak, self.s.request, voices=lambda: list(self.voices), narrator=lambda: "N",
                                   cast=cast, design=design_, casting=lambda b: b.get("casting") or "fit", log=lambda m: None)
        self.addCleanup(lambda: (self.runner.pause(), self.wait()))

    def wait(self):
        for _ in range(500):
            v = self.runner.view()
            if v["state"] != "running" and not v["queue"]:
                return v
            time.sleep(0.01)
        self.fail("the job did not finish")

    def test_every_chapter_is_split_then_cast_then_one_design_for_all(self):
        self.runner.start(self.bid, [1, 2], ["split", "cast", "generate"])
        self.assertEqual(self.wait()["state"], "done")
        self.assertEqual(self.calls, [("split", False), ("split", True), ("cast", ("老王",)), ("design", ("老王",))])

    def test_a_job_with_design_lines_gives_them_to_the_cast_step(self):
        self.runner.start(self.bid, [1, 2], ["split", "cast", "generate"], design_lines=20)
        self.assertEqual(self.wait()["state"], "done")
        self.assertIn(("cast", ("老王",), ("design_lines", 20)), self.calls)
        for n in (1, 2):  # the designed voice reads 老王 in both chapters
            self.assertEqual({x["voice"] for x in self.shelf.view(self.bid, n)[0] if x["label"] == "老王"}, {"老王"})
        self.assertEqual(self.shelf.get(self.bid)["characters"], {"老王": "老王"})
        self.assertEqual(len(self.s.spoken), 6)

    def test_a_book_cast_from_the_banks_voices_is_done_chapter_by_chapter(self):
        self.shelf.update(self.bid, casting="recorded")
        self.runner.start(self.bid, [1, 2], ["split", "cast"])
        self.wait()
        self.assertEqual([c[0] for c in self.calls[:3]], ["split", "cast", "design"])  # chapter 1 whole, then chapter 2
        with self.assertRaises(ValueError):
            self.shelf.update(self.bid, casting="everything")


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class StudioDesignTest(WorkspaceCase):
    """The studio's design job (tests/fake_design.py stands in for `kakapo design --spec`) and a book's casting."""

    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo import models
        from kakapo.studio import server

        self.env = mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "mlx"})
        self.env.start()
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": [clip("m1")]})
        self.engine = speech_engine(self, start=True)
        self.ready = mock.patch.multiple(models, env_ready=lambda env: True, env_state=lambda m: (True, True), weights_ready=lambda m: True)
        self.ready.start()
        self.no_llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        self.no_llm.start()
        self.room = mock.patch.object(server.memory, "make_room", return_value=[])
        self.room.start()
        here = os.path.dirname(os.path.abspath(__file__))
        self.client = TestClient(server.create_app(self.engine, designer=[sys.executable, os.path.join(here, "fake_design.py")]))
        with open(epub(self.ws), "rb") as f:
            self.bid = self.client.post("/api/books", files={"file": ("b.epub", f, "application/octet-stream")}).json()["id"]

    def tearDown(self):
        self.client.close()
        for p in (self.room, self.no_llm, self.ready, self.env):
            p.stop()
        self.engine.close()
        super().tearDown()

    def wait(self, job):
        for _ in range(500):
            st = self.client.get(f"/api/voices/upload/{job}").json()
            if st["state"] != "running":
                return st
            time.sleep(0.02)
        self.fail("the design did not finish")

    def test_a_voice_designed_for_a_character_becomes_theirs_in_the_book(self):
        r = self.client.post("/api/voices/design", json={"book": self.bid, "character": "老王", "description": "一位老年男性的声音，音调偏低。", "gender": "male", "age": "old"})
        self.assertEqual(r.status_code, 200, r.text)
        st = self.wait(r.json()["job"])
        self.assertEqual((st["state"], st["voice"]), ("done", "老王"))
        self.assertEqual(([x["kind"] for x in st["takes"]], st["takes"][0]["voice"], st["plan"]), (["anchor"], "老王", {"老王": {"calm": 6}}))
        self.assertNotIn("now", st)  # the take being made, gone once it is done
        info = self.client.get("/api/info").json()
        v = {x["name"]: x for x in info["voices"]}
        self.assertEqual((v["老王"]["designed"]["book"], v["老王"]["designed"]["description"], info["can_design"]), (self.bid, "一位老年男性的声音，音调偏低。", True))
        self.assertEqual(self.client.get(f"/api/books/{self.bid}").json()["characters"], {"老王": "老王"})
        # designed again: the same voice, made anew
        st = self.wait(self.client.post("/api/voices/design", json={"book": self.bid, "character": "老王", "description": "一位老年男性的声音，沙哑。"}).json()["job"])
        self.assertEqual(st["voice"], "老王")
        self.assertEqual({x["name"]: x for x in self.client.get("/api/info").json()["voices"]}["老王"]["designed"]["description"], "一位老年男性的声音，沙哑。")
        # a voice designed for this book is not offered to other texts' casting
        from kakapo import script

        cards = {}
        with mock.patch.object(script.casting, "cast", side_effect=lambda lines, c, *a, **k: cards.update(c) or {}):
            script.cast_unknown([{"label": "某人", "voice": "N", "text": "x"}], self.engine.bank, self.engine.card_files(), None, book="other")
        self.assertNotIn("老王", cards)

    def test_a_recorded_voice_gets_mood_clips(self):
        r = self.client.post("/api/voices/moods", json={"voice": "阿明"})
        self.assertEqual(r.status_code, 200, r.text)
        st = self.wait(r.json()["job"])
        self.assertEqual((st["state"], st["made"]), ("done", {"happy": 1}), st)
        v = next(x for x in self.client.get("/api/info").json()["voices"] if x["name"] == "阿明")
        self.assertEqual(v["made_moods"], {"happy": 1})
        self.assertTrue(next(c for c in self.client.get("/api/refs", params={"voice": "阿明"}).json() if c["id"] == "made_happy")["made"])
        self.assertEqual(self.client.post("/api/voices/moods", json={"voice": "nobody"}).status_code, 404)
        designed = self.wait(self.client.post("/api/voices/design", json={"name": "新声音", "description": "一位青年男性的声音。"}).json()["job"])
        self.assertEqual(designed["state"], "done")
        self.assertEqual(self.client.post("/api/voices/moods", json={"voice": "新声音"}).status_code, 200)  # a designed voice: the moods it missed

    def test_bad_designs_are_refused_or_reported(self):
        self.assertEqual(self.client.post("/api/voices/design", json={"name": "阿明", "description": "一位青年男性的声音。"}).status_code, 400)  # recorded
        self.assertEqual(self.client.post("/api/voices/design", json={"name": "新声音", "description": "x"}).status_code, 400)  # too short
        self.assertEqual(self.client.post("/api/voices/design", json={"book": self.bid, "description": "一位青年男性的声音。"}).status_code, 400)
        st = self.wait(self.client.post("/api/voices/design", json={"name": "新声音", "description": "fail on purpose"}).json()["job"])
        self.assertEqual(st["state"], "failed")
        with mock.patch("kakapo.models.weights_ready", lambda m: False):  # its weights not downloaded: not ready
            self.assertEqual(self.client.post("/api/voices/design", json={"name": "新声音", "description": "一位青年男性的声音。"}).status_code, 400)

    def test_a_book_job_designs_a_character_and_the_shared_extra_together(self):
        """A book job's design with a character to design and, after it, one given the shared extra (the extra's spec is
        named, the character's is not): both get their voice."""
        from fastapi.testclient import TestClient

        from kakapo.casting import design
        from kakapo.studio import server

        runner, made = server.books.Runner, {}
        here = os.path.dirname(os.path.abspath(__file__))
        with mock.patch.object(server.books, "Runner", side_effect=lambda *a, **k: made.update(k) or runner(*a, **k)):
            client = TestClient(server.create_app(self.engine, designer=[sys.executable, os.path.join(here, "fake_design.py")]))
        with client:
            got = made["design"](self.bid, {"老王": {"profile": {"gender": "男", "age": "老年"}},
                                            "小个子": {"design": "extra", "profile": {"gender": "男", "age": "儿童"}}},
                                 lambda done, msg: None, lambda: False)
        self.assertEqual(got, {"老王": "老王", "小个子": design.extra_name("男", "儿童", "zh")})

    def test_a_books_casting_is_kept_and_checked(self):
        self.assertEqual(self.client.get(f"/api/books/{self.bid}").json()["casting"], "fit")  # Breeze can design here
        self.assertEqual(self.client.patch(f"/api/books/{self.bid}", json={"casting": "design"}).json()["casting"], "design")
        self.assertEqual(self.client.patch(f"/api/books/{self.bid}", json={"casting": "all"}).status_code, 400)
