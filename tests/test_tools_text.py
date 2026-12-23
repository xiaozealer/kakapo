import unittest
from unittest import mock

from kakapo import script
from kakapo.script import segments
from kakapo.speech_models import char_error_rate, han
from kakapo.tools import probe_refs, render_lines


class ToolsTest(unittest.TestCase):
    def test_pick_ranges(self):
        self.assertEqual(render_lines.parse_pick("22-24,30", 99), [[22, 23, 24], [30]])
        self.assertEqual(render_lines.parse_pick("", 3), [[1, 2, 3]])

    def test_character_error_rate_counts_chinese_characters_only(self):
        self.assertEqual(han("他说：“Hello，世界！”"), "他说世界")
        self.assertEqual(char_error_rate("今天天气很好。", "今天，天气很好"), 0.0)
        self.assertAlmostEqual(char_error_rate("今天天气很好", "今天天汽很好"), 1 / 6)
        self.assertEqual(char_error_rate("好", ""), 1.0)

    def test_probe_plan_takes_clean_typical_clips_and_other_sentences(self):
        clip = lambda cid, q, sim=0.9, dur=7.0: {"id": cid, "dur": dur, "own_sim": sim, "quality": q}
        bank = {"V": [clip("a", 3.0), clip("b", 2.0), clip("c", 4.0, sim=0.1), clip("d", 1.0), clip("e", 2.5, dur=9.9)], "tiny": [clip("t", 2.0)]}
        turns = [{"id": f"s{i}", "voice": "V", "text": "这是一句用来测试的普通长度的句子" + "啊" * i} for i in range(6)] + [{"id": "a", "voice": "V", "text": "候选片段自己的句子不应该被选为测试句"}]
        plan = probe_refs.plan_probes(bank, turns, n_candidates=2, n_probes=3)
        self.assertEqual(list(plan), ["V"])  # one candidate is nothing to choose between
        self.assertEqual([c["id"] for c in plan["V"]["cands"]], ["a", "b"])  # cleanest first; atypical and over-long clips left out
        self.assertEqual(len(plan["V"]["probes"]), 3)
        self.assertNotIn("候选片段自己的句子不应该被选为测试句", plan["V"]["probes"])

    def test_mean_rank_orders_by_all_three_scores(self):
        rows = [{"cer": 0.0, "sim": 0.9, "mos": 3.0}, {"cer": 0.2, "sim": 0.5, "mos": 2.0}, {"cer": 0.1, "sim": 0.7, "mos": 2.5}]
        self.assertEqual(list(probe_refs.mean_rank(rows)), [1.0, 3.0, 2.0])


class EnglishTextTest(unittest.TestCase):
    TEXT = """The ferry was late again. Mr. Alder checked his watch, then the grey water.

"It left the far side at 9.30," said the girl at the kiosk. "You'll be waiting a while yet!"

He sighed. The so-called "express" service had never once been on time. "Is there a cafe nearby?" he asked.
"Two streets up," she said. "Tell them Dora sent you."
"""

    def test_text_with_spaces_keeps_them_and_is_cut_at_its_own_sentence_ends(self):
        segs, quotes = segments(self.TEXT)
        self.assertTrue(quotes)
        self.assertEqual(segs, [
            ("narr", "The ferry was late again. Mr. Alder checked his watch, then the grey water."),  # "Mr." does not end a sentence
            ("quote", "It left the far side at 9.30,"),
            ("narr", "said the girl at the kiosk."),
            ("quote", "You'll be waiting a while yet!"),
            ("narr", "He sighed. The so-called ‘express’ service had never once been on time."),  # a quoted term is not dialogue
            ("quote", "Is there a cafe nearby?"),
            ("narr", "he asked."),
            ("quote", "Two streets up,"),  # the next speaker's words are not joined to the last one's
            ("narr", "she said."),
            ("quote", "Tell them Dora sent you."),
        ])
        long = " ".join(f"Sentence number {n} is here." for n in range(1, 21))
        pieces = [s for _, s in segments(long)[0]]
        self.assertEqual(" ".join(pieces), long)
        self.assertTrue(len(pieces) > 1 and all(len(p) <= 260 and p.endswith(".") for p in pieces))
        self.assertEqual((script.spaced("Hello there"), script.spaced("你好 Alice"), script.spaced("我们走吧"), script.spaced("12 34")), (True, False, False, False))

    def test_chinese_text_is_split_as_before_but_never_across_two_speeches(self):
        self.assertEqual(segments("天黑了。“走吧，”他说，“再晚就来不及了！”所谓的“石门”就在前面。")[0],
                         [("narr", "天黑了。"), ("quote", "走吧，"), ("narr", "他说，"), ("quote", "再晚就来不及了！"), ("narr", "所谓的‘石门’就在前面。")])
        self.assertEqual(segments("“你来了？”“来了。”他点点头。天很冷。")[0], [("quote", "你来了？"), ("quote", "来了。"), ("narr", "他点点头。天很冷。")])

    def test_the_llm_is_asked_in_english_and_names_keep_their_spaces(self):
        seen = {}

        def ask(prompt, schema, max_tokens=0, **kw):
            seen["prompt"] = prompt
            return {k: {"name": {"1": "Dora  Finch", "3": "I"}.get(k, "Mr Alder"), "speaker": "O", "mood": "happy"} for k in schema["properties"]}

        segs, quotes = segments(self.TEXT)
        with mock.patch.object(script.llm, "ask", ask):
            labels = script.label_segments(segs, quotes, ["Dora"], alias={"I": "someone else"})
        self.assertIn("Codes: N=narrator", seen["prompt"])
        self.assertIn("C1=Dora, O=anyone not listed", seen["prompt"])
        self.assertNotIn("旁白", seen["prompt"])
        self.assertEqual([labels[i] for i in (0, 1, 3, 5)], [("NARRATOR", "auto"), ("Dora Finch", "happy"), ("I", "happy"), ("Mr Alder", "happy")])
        with mock.patch.object(script.llm, "ask", ask):
            script.label_segments(*segments("“走吧。”他说。"), ["阿明"])
        self.assertIn("代码：N=旁白", seen["prompt"])  # Chinese text is asked about in Chinese, as before


class SplitPromptTest(unittest.TestCase):
    """What the split tells the LLM beside the passage itself."""

    def asked(self, text, cast, **kw):
        seen = []

        def ask(prompt, schema, max_tokens=0, **_):
            seen.append(prompt)
            return {k: {"name": "阿明", "speaker": "O", "mood": "neutral"} for k in schema["properties"]}

        with mock.patch.object(script.llm, "ask", ask):
            script.split_text(text, ["NARRATOR"], known=cast, log=lambda m: None, **kw)
        return seen

    def test_the_first_person_rule_only_for_a_text_told_in_the_first_person(self):
        third = self.asked("老周推开门。“我回来了。”他说。屋里没有人答应。“我说我回来了！”", ["我", "老周"])[0]
        self.assertNotIn("第一人称", third)  # "我" is only said inside the quotes: the story is told in the third person
        self.assertIn("C1=老周，O=名单外的角色", third)  # and no character called "我" is offered
        first = self.asked("我推开门。“我回来了。”我说。屋里没有人答应我。“我说我回来了！”", ["我", "老周"])[0]
        self.assertIn("第一人称叙述时，“我”在引号内说的话不是旁白", first)
        self.assertIn("C1=我，C2=老周", first)

    def test_a_chapter_is_shown_the_end_of_the_one_before(self):
        text = "“几点？”小画家问。" * 60  # more than one passage
        seen = self.asked(text, [], before="陈小冬看着钟表说：“你看现在几点了？”")
        self.assertIn("【前文】陈小冬看着钟表说：你看现在几点了？\n【正文】", seen[0])  # the first passage: the text before the chapter
        self.assertNotIn("陈小冬", seen[1])  # later passages: the chapter's own text before them, as before
        self.assertNotIn("【前文】", self.asked(text, [])[0])


class SplitTextTest(unittest.TestCase):
    def test_fully_resumed_prose_never_needs_to_load_the_model(self):
        load = mock.Mock(side_effect=AssertionError("no passage to label"))
        lines, method = script.split_text("The bakery was closed.", ["Voice"], ensure_llm=load,
                                          partial=[["NARRATOR", "sad"]], strict=True)
        self.assertEqual((method, lines[0]["mood"]), ("llm", "sad"))
        load.assert_not_called()

    def test_quotes_become_dialogue_lines(self):
        segs, has_quotes = segments("他走进来，说：“今天真冷。”她笑了：“是啊！你怎么才来？”")
        self.assertTrue(has_quotes)
        self.assertEqual([k for k, _ in segs], ["narr", "quote", "narr", "quote"])
        self.assertEqual(segs[1][1], "今天真冷。")

    def test_short_quoted_terms_stay_inside_the_narration(self):
        segs, has_quotes = segments("这种现象叫做“石门”，很少见。")
        self.assertFalse(has_quotes)
        self.assertEqual(segs, [("narr", "这种现象叫做‘石门’，很少见。")])

    def test_text_without_quotes_is_split_into_sentences(self):
        segs, has_quotes = segments("第一句" + "很长" * 22 + "。第二句也" + "很长" * 15 + "。")
        self.assertFalse(has_quotes)
        self.assertEqual(len(segs), 2)

    def test_split_with_llm_maps_codes_names_and_aliases(self):
        def fake_ask(prompt, schema, max_tokens=0):
            self.assertIn("C1=阿明", prompt)
            self.assertNotIn("第一人称", prompt)  # told in the third person: nothing about a narrator who speaks (SplitPromptTest)
            return {"1": {"speaker": "C1", "name": "阿明", "mood": "happy"}, "3": {"speaker": "O", "name": "老 周", "mood": "neutral"}}

        with mock.patch.object(script.llm, "ask", fake_ask):
            lines, method = script.split_text("他说：“今天真冷啊，你怎么才来？”门外有人答：“路上耽搁了一会儿。”", {"NARRATOR": [], "阿明": []},
                                              alias={"老周": "周师傅"}, log=lambda m: None)
        self.assertEqual(method, "llm")
        self.assertEqual([(l["label"], l["voice"], l["mood"]) for l in lines],
                         [("NARRATOR", "NARRATOR", "auto"), ("阿明", "阿明", "happy"), ("NARRATOR", "NARRATOR", "auto"), ("周师傅", "NARRATOR", "neutral")])

    def test_first_person_speaker_is_not_mapped_through_the_source_books_aliases(self):
        fake = lambda prompt, schema, max_tokens=0: {"1": {"speaker": "O", "name": "我", "mood": "neutral"}}
        with mock.patch.object(script.llm, "ask", fake):
            lines, _ = script.split_text("我对他说：“你到底有没有把握做成这件事情？”", {"NARRATOR": [], "阿明": []}, alias={"我": "阿明"}, log=lambda m: None)
        self.assertEqual((lines[1]["label"], lines[1]["voice"]), ("我", "NARRATOR"))  # a character of this text, to be cast

    def test_split_falls_back_to_rules_when_the_llm_fails(self):
        with mock.patch.object(script.llm, "ask", mock.Mock(side_effect=RuntimeError("down"))):
            lines, method = script.split_text("他说：“今天真冷啊，你怎么才来？”", {"NARRATOR": []}, log=lambda m: None)
        self.assertEqual((method, [l["label"] for l in lines]), ("rules", ["NARRATOR", "OTHER"]))
        self.assertEqual(script.split_text("  ", {"NARRATOR": []}), ([], "none"))


if __name__ == "__main__":
    unittest.main()


class BracketsTest(unittest.TestCase):
    """An aside in brackets stays in one line: no line starts with the bracket another line opened."""

    def test_an_aside_in_a_speech_is_narration(self):
        text = "这时一个村民大喊“挖着那行子了！（地方土语：行，读hang音，行子＝东西or事情or人）”此时的村民都跑了。"
        self.assertEqual(segments(text)[0], [("narr", "这时一个村民大喊"), ("quote", "挖着那行子了！"),
                                             ("narr", "（地方土语：行，读hang音，行子＝东西or事情or人）"), ("narr", "此时的村民都跑了。")])

    def test_a_note_in_the_middle_of_a_speech(self):
        self.assertEqual(script.speech_parts("我吐它（真阳涎）都不管用，还布啥阵啊！"),
                         [("quote", "我吐它"), ("narr", "（真阳涎）"), ("quote", "都不管用，还布啥阵啊！")])
        self.assertEqual(script.speech_parts("我这屋（粤语，哪个），你就尽管拿去好了。"),
                         [("quote", "我这屋"), ("narr", "（粤语，哪个）"), ("quote", "你就尽管拿去好了。")])
        self.assertEqual(script.speech_parts("（笑）好啊。"), [("narr", "（笑）"), ("quote", "好啊。")])
        self.assertEqual(script.speech_parts("说法叫‘七陔（当云陔、连山陔）’，其实陆地上也有。"),
                         [("quote", "说法叫‘七陔’"), ("narr", "（当云陔、连山陔）"), ("quote", "其实陆地上也有。")])
        self.assertEqual(script.speech_parts("He said (quietly) that it was fine."),
                         [("quote", "He said "), ("narr", "(quietly)"), ("quote", "that it was fine.")])
        self.assertEqual(script.speech_parts("没有括号的话。"), [("quote", "没有括号的话。")])

    def test_an_aside_with_a_sentence_end_inside_stays_whole(self):
        text = "开场还有五分钟！（那时钟慢了三分钟，离开场只剩两分钟。）\n剧场里早就坐满了人。陈小冬赶紧进场。"
        segs = [x for _, x in segments(text)[0]]
        self.assertIn("（那时钟慢了三分钟，离开场只剩两分钟。）", "".join(segs))
        self.assertTrue(all(s.count("（") == s.count("）") for s in segs), segs)
        self.assertFalse(any(s[0] in "）)" for s in segs), segs)

    def test_the_marks_after_a_sentence_end_stay_with_it(self):
        self.assertEqual(script.sentences("他叫林小冬（是个文化人。）。后来走了。", False), ["他叫林小冬（是个文化人。）。", "后来走了。"])

    def test_quote_marks_in_an_aside_are_not_a_speech(self):
        segs, quotes = segments("把他晾在了当间（他的三个儿子分别叫“林小春、林小冬、林小夏”）。后来他走了。")
        self.assertFalse(quotes)
        self.assertIn("“林小春、林小冬、林小夏”）。", segs[0][1])

    def test_a_long_aside_is_cut_with_its_brackets_closed_and_reopened(self):
        aside = "这是很长的一段说明，" * 6 + "说完了。" + "后面还有更长的一段说明，" * 6 + "也说完了。"
        pieces = script.sentences("他点上了卷烟（" + aside + "），激动得说了出来。", False)
        self.assertEqual(len(pieces), 2)
        self.assertTrue(pieces[0].endswith("说完了。）") and pieces[1].startswith("（后面还有"), pieces)
        self.assertTrue(all(p.count("（") == p.count("）") for p in pieces), pieces)

    def test_a_stray_bracket_does_not_hold_the_rest_together(self):
        self.assertEqual(script.sentences("他说（这句没有收尾。下一句。再一句。", False), ["他说（这句没有收尾。", "下一句。", "再一句。"])

    def test_text_with_spaces_is_not_cut_inside_parentheses(self):
        s = "He stopped (it was late. Too late, really.) and then he left. She stayed."
        self.assertEqual(script.sentences(s, True), ["He stopped (it was late. Too late, really.) and then he left.", "She stayed."])
