"""The chat-model steps can ask several requests at once (llm.together with more than one worker), and give the same
result as asking one by one: split into lines, casting, the director."""
import threading
import time
import unittest
from unittest import mock

from kakapo import director, llm, script
from kakapo.casting import cast as casting


class Flight:
    """Counts how many calls are in flight at once."""

    def __init__(self, secs=0.05):
        self.lock, self.now, self.most, self.secs, self.calls = threading.Lock(), 0, 0, secs, []

    def __call__(self, x):
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)
            self.calls.append(x)
        time.sleep(self.secs)
        with self.lock:
            self.now -= 1
        return x


class TogetherTest(unittest.TestCase):
    def test_results_come_in_order_with_as_many_in_flight_as_there_are_slots(self):
        f = Flight()
        with mock.patch.object(llm, "slots", lambda default=2: 3):
            self.assertEqual(list(llm.together(lambda x: f(x) * 2, range(7))), [0, 2, 4, 6, 8, 10, 12])
        self.assertEqual(f.most, 3)
        f = Flight()
        self.assertEqual(list(llm.together(f, "abc")), ["a", "b", "c"])  # one slot (the tests' default): one by one
        self.assertEqual((f.most, f.calls), (1, ["a", "b", "c"]))
        self.assertEqual(list(llm.together(f, [])), [])
        self.assertEqual(list(llm.together(Flight(), range(5), workers=2)), [0, 1, 2, 3, 4])

    def test_a_failure_is_raised_in_its_place_and_nothing_more_is_sent(self):
        sent = []

        def fn(x):
            sent.append(x)
            time.sleep(0.05)
            if x == 1:
                raise RuntimeError("no answer")
            return x

        got = []
        with self.assertRaisesRegex(RuntimeError, "no answer"):
            for x in llm.together(fn, range(20), workers=2):
                got.append(x)
        self.assertEqual(got, [0])  # what came before it was kept
        self.assertLess(len(sent), 8)  # the rest was dropped, not asked

    def test_a_caller_that_stops_reading_drops_the_rest(self):
        f = Flight()
        for x in llm.together(f, range(20), workers=2):
            if x == 1:
                break
        time.sleep(0.2)
        self.assertLess(len(f.calls), 8)


class StepsTest(unittest.TestCase):
    """With several requests at once a step gives what it gives one by one."""

    def test_split_keeps_the_passages_in_order(self):
        text = "".join(f"他说：“第{i}句。”" for i in range(110))  # 220 segments: five passages of 50
        seen = []

        def label(segs, has_quotes, cast, ctx="", alias=None, first_person=None):
            time.sleep(0.03 if "第0句" in segs[1][1] else 0)  # the first passage answers last
            seen.append(segs[1][1])
            return [("NARRATOR", "auto") if k == "narr" else (s, "auto") for k, s in segs]

        def split(n):
            saved = []
            with mock.patch.object(script, "label_segments", label), mock.patch.object(llm, "slots", lambda default=2: n):
                lines, method = script.split_text(text, ["N"], narrator="N", strict=True, on_chunk=lambda done, total: saved.append(len(done)))
            return [l["label"] for l in lines], method, saved

        one, four = split(1), split(4)
        self.assertEqual(one, four)
        self.assertEqual(four[2], [50, 100, 150, 200, 220])  # saved after each passage, in order
        self.assertNotEqual(seen[-5], "“第0句。”")  # with four slots the first passage was not the first to answer

    def test_casting_gives_the_same_voices(self):
        cards = {"NARRATOR": {"profile": {"summary": "narration"}, "sound": {}, "reserved": True},
                 **{v: {"profile": {"gender": "男", "age": "中年", "identity": v, "personality": ["稳"], "speech": "平"},
                        "sound": {"pitch_vs_narration": 1.0, "rate_vs_narration": 1.0, "clips": 9}} for v in ("A", "B", "C")}}
        lines = [{"label": c, "voice": "NARRATOR", "text": f"{c}说了一句话。"} for c in ("甲", "甲", "甲", "乙", "乙", "丙")]

        def ask(prompt, schema, max_tokens=0):
            time.sleep(0.03 if "甲" in prompt else 0)  # the first character's answers come last
            if "ranking" in schema["properties"]:
                return {"ranking": ["C", "B", "A"], "why": "fits"}
            return {"gender": "男", "age": "中年", "identity": "船工", "personality": ["沉稳"], "speech": "平和", "summary": "老船工"}

        def cast(n):
            with mock.patch.object(casting.llm, "ask", ask), mock.patch.object(llm, "slots", lambda default=2: n):
                return {c: m["voice"] for c, m in casting.cast(lines, cards, log=lambda m: None).items()}

        self.assertEqual(cast(1), {"甲": "C", "乙": "B", "丙": "A"})  # the character with the most lines chooses first
        self.assertEqual(cast(3), cast(1))

    def test_the_director_asks_as_many_passages_at_once_as_there_are_slots(self):
        L = [{"label": "NARRATOR", "voice": "NARRATOR", "text": f"第{i}句话说完了。"} for i in range(40)]  # five passages of eight lines
        flight = Flight()

        def ask(prompt, schema, max_tokens=0):
            flight(0)
            return {"situation": "平静", **{k: {"words": "平静地说", "sound": "none"} for k in schema["properties"] if k.isdigit()}}

        with mock.patch.object(director.llm, "ask", ask), mock.patch.object(llm, "slots", lambda default=2: 4):
            out = director.direct(L, [list(range(1, 41))], bank={}, mode="words", log=lambda m: None)
        self.assertEqual((len(out), flight.most), (40, 4))


if __name__ == "__main__":
    unittest.main()
