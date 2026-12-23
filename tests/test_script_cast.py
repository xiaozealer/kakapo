import json
import os
import unittest
from unittest import mock

from kakapo import script
from tests.helpers import WorkspaceCase


class CastUnknownTest(WorkspaceCase):
    BANK = {"NARRATOR": [], "A": [], "B": []}

    def lines(self):
        return [{"label": "NARRATOR", "voice": "NARRATOR", "text": "老周说："}, {"label": "老周", "voice": "NARRATOR", "text": "走吧。"},
                {"label": "OTHER", "voice": "NARRATOR", "text": "谁？"}]

    def test_saved_choice_is_applied_without_the_llm(self):
        path = self.write_json("studio/custom/cast_map.json", {"老周": {"voice": "B", "reason": "saved"}})
        lines = self.lines()
        info, unknown = script.cast_unknown(lines, self.BANK, os.path.join(self.ws, "cards.json"), path, use_llm=False, log=lambda m: None)
        self.assertEqual((lines[1]["voice"], info["老周"]["voice"], unknown), ("B", "B", []))

    def test_new_character_is_cast_and_remembered(self):
        cards = self.write_json("clone/bank/voice_cards.json", {"A": {}, "B": {}})
        path = os.path.join(self.ws, "studio/custom/cast_map.json")
        lines = self.lines()
        with mock.patch.object(script.casting, "cast", return_value={"老周": {"voice": "A", "reason": "fits", "note": ""}}) as cast:
            info, unknown = script.cast_unknown(lines, self.BANK, cards, path, log=lambda m: None)
        cast.assert_called_once()
        self.assertEqual((lines[1]["voice"], unknown), ("A", []))
        with open(path) as f:
            self.assertEqual(json.load(f)["老周"]["voice"], "A")
        self.assertEqual(lines[2]["voice"], "NARRATOR")  # an unnamed speaker is never cast

    def test_without_llm_or_cards_the_character_stays_unknown(self):
        lines = self.lines()
        info, unknown = script.cast_unknown(lines, self.BANK, os.path.join(self.ws, "nope.json"), os.path.join(self.ws, "map.json"), log=lambda m: None)
        self.assertEqual((info, unknown, lines[1]["voice"]), ({}, ["老周"], "NARRATOR"))

    def test_a_failing_cast_does_not_break_the_split(self):
        cards = self.write_json("clone/bank/voice_cards.json", {"A": {}})
        with mock.patch.object(script.casting, "cast", side_effect=RuntimeError("LLM down")):
            info, unknown = script.cast_unknown(self.lines(), self.BANK, cards, os.path.join(self.ws, "map.json"), log=lambda m: None)
        self.assertEqual((info, unknown), ({}, ["老周"]))

    def test_casting_chooses_only_from_the_given_voices(self):
        cards = self.write_json("clone/bank/voice_cards.json", {"A": {}, "B": {}})
        path = self.write_json("studio/custom/cast_map.json", {"老周": {"voice": "A", "reason": "saved"}})
        lines = self.lines() + [{"label": "A", "voice": "A", "text": "我在。"}]  # A speaks as itself
        with mock.patch.object(script.casting, "cast", return_value={"老周": {"voice": "B", "reason": "fits", "note": ""}}) as cast:
            info, unknown = script.cast_unknown(lines, self.BANK, cards, path, log=lambda m: None, pool=["B"])
        menu, known = cast.call_args[0][1], cast.call_args[0][2]
        self.assertEqual((sorted(menu), known, cast.call_args[1]["only"]), (["B"], {}, ["老周"]))  # the saved A is outside the pool: cast again
        self.assertEqual((lines[1]["voice"], lines[3]["voice"], unknown), ("B", "A", []))  # a character with its own voice keeps it
        with mock.patch.object(script.casting, "cast") as cast:  # the saved B is inside the pool: kept, no LLM call
            script.cast_unknown(self.lines(), self.BANK, cards, path, log=lambda m: None, pool=["A", "B"])
        cast.assert_not_called()

    def test_recast_ignores_the_saved_choices(self):
        cards = self.write_json("clone/bank/voice_cards.json", {"A": {}, "B": {}})
        path = self.write_json("studio/custom/cast_map.json", {"老周": {"voice": "A", "reason": "by hand"}})
        lines = self.lines()
        with mock.patch.object(script.casting, "cast", return_value={"老周": {"voice": "B", "reason": "fits", "note": ""}}) as cast:
            script.cast_unknown(lines, self.BANK, cards, path, log=lambda m: None, recast=True)
        self.assertEqual((cast.call_args[0][2], lines[1]["voice"]), ({}, "B"))
        with open(path) as f:
            self.assertEqual(json.load(f)["老周"]["voice"], "B")

    def test_only_the_named_characters_are_cast_and_the_others_keep_their_voices(self):
        cards = self.write_json("clone/bank/voice_cards.json", {"A": {}, "B": {}})
        path = self.write_json("studio/custom/cast_map.json", {"老周": {"voice": "A", "reason": "another text"}, "小李": {"voice": "A"}})
        lines = self.lines() + [{"label": "小李", "voice": "B", "text": "来了。"}, {"label": "新人", "voice": "NARRATOR", "text": "你好。"}]
        with mock.patch.object(script.casting, "cast", return_value={"新人": {"voice": "A", "reason": "fits", "note": ""}}) as cast:
            info, unknown = script.cast_unknown(lines, self.BANK, cards, path, log=lambda m: None, only=["新人"], have={"小李": "B", "老周": "B", "别处": "A"})
        # the voices already decided stand in for the bank's saved choices, and count as speaking in this text
        self.assertEqual((cast.call_args[0][2], cast.call_args[1]["only"]), ({"小李": {"voice": "B"}, "老周": {"voice": "B"}, "别处": {"voice": "A"}}, ["新人"]))
        self.assertEqual(([l["voice"] for l in lines], sorted(info), unknown), (["NARRATOR", "NARRATOR", "NARRATOR", "B", "A"], ["新人"], []))
        with open(path) as f:  # the new choice is saved next to the others, which stay
            self.assertEqual({c: m["voice"] for c, m in json.load(f).items()}, {"老周": "A", "小李": "A", "新人": "A"})

    def test_a_books_casting_neither_reads_nor_writes_the_banks_saved_choices(self):
        cards = self.write_json("clone/bank/voice_cards.json", {"A": {}, "B": {}})
        self.write_json("studio/custom/cast_map.json", {"老周": {"voice": "A", "reason": "the 老周 of another book"}})
        lines = self.lines()
        with mock.patch.object(script.casting, "cast", return_value={"老周": {"voice": "B", "reason": "fits", "note": ""}}) as cast:
            info, _ = script.cast_unknown(lines, self.BANK, cards, None, log=lambda m: None, only=["老周"], have={})
        cast.assert_called_once()  # asked, although the bank's file has a 老周
        self.assertEqual((lines[1]["voice"], info["老周"]["voice"]), ("B", "B"))
        with open(os.path.join(self.ws, "studio/custom/cast_map.json")) as f:
            self.assertEqual(json.load(f)["老周"]["voice"], "A")


if __name__ == "__main__":
    unittest.main()


class NarrationNameTest(unittest.TestCase):
    def test_dialogue_is_visible_to_the_labeler_without_changing_the_spoken_text(self):
        for name, narration, speech in [("Ali", "Ali waved.", "Ali, wait!"), ("小林", "小林挥手。", "小林，等等！")]:
            segs = [("narr", narration), ("quote", speech)]
            answer = {"1": {"name": "Jane", "speaker": "C2", "mood": "neutral"}}
            with mock.patch.object(script.llm, "ask", return_value=answer) as ask:
                labels = script.label_segments(segs, True, [name, "Jane"])
            self.assertIn(f"[0] {narration}\n[1] “{speech}”", ask.call_args.args[0])
            self.assertEqual(segs[1][1], speech)
            self.assertEqual(labels, [("NARRATOR", "auto"), ("Jane", "neutral")])

    def test_a_speaker_named_narrator_is_the_narration(self):
        from unittest import mock

        from kakapo import script

        answer = {"0": {"name": "narrator", "speaker": "O", "mood": "neutral"}, "1": {"name": "Giant", "speaker": "O", "mood": "angry"}}
        with mock.patch.object(script.llm, "ask", lambda *a, **k: answer):
            labels = script.label_segments([("quote", "Once upon a time."), ("quote", "Go away!")], True, [], "")
        self.assertEqual(labels, [("NARRATOR", "neutral"), ("Giant", "angry")])

    def test_a_speaker_code_written_as_the_name_is_not_a_character(self):
        # seen live (Qwen3.6 35B-A3B on 药): speaker O with name "O", which made a character called "O"
        answer = {"0": {"name": "O", "speaker": "O", "mood": "neutral"}, "1": {"name": "c1", "speaker": "O", "mood": "angry"},
                  "2": {"name": "unknown", "speaker": "O", "mood": "neutral"}, "3": {"name": "康大叔", "speaker": "O", "mood": "happy"}}
        segs = [("quote", "没有。"), ("quote", "包好！"), ("quote", "是谁？"), ("quote", "运气！")]
        with mock.patch.object(script.llm, "ask", lambda *a, **k: answer):
            labels = script.label_segments(segs, True, ["华大妈"], "")
        self.assertEqual(labels, [("OTHER", "neutral"), ("华大妈", "angry"), ("OTHER", "neutral"), ("康大叔", "happy")])
