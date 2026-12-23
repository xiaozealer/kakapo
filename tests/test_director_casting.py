import unittest
from unittest import mock

from kakapo import director
from kakapo.casting import cast as casting
from tests.helpers import clip


def delivered(cid, rate="normal", f0="normal", loud="normal", quality=2.0, emotion="neutral"):
    return clip(cid, quality=quality, emotion=emotion, rate_level=rate, f0_level=f0, loud_level=loud, ctx_before=["旁白：前文。"],
                emotion_scores={e: float(e == emotion) for e in director.MOODS})


class DirectorTest(unittest.TestCase):
    def test_closeness_prefers_matching_delivery_and_mood(self):
        sheet = {"mood": "fearful", "rate": "high", "f0": "normal", "loud": "low"}
        exact = delivered("exact", rate="high", loud="low", emotion="fearful")
        near = delivered("near", rate="normal", loud="low", emotion="fearful")
        opposite = delivered("opposite", rate="low", loud="high")
        scores = [director.closeness(c, sheet) for c in (exact, near, opposite)]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual(scores[0], 4.0)

    def test_usable_drops_the_noisiest_third_of_a_large_voice(self):
        refs = [delivered(f"c{i}", quality=float(i)) for i in range(9)]
        kept = director.usable({"V": refs}, "V")
        self.assertEqual(sorted(r["id"] for r in kept), [f"c{i}" for i in range(3, 9)])
        self.assertEqual(len(director.usable({"V": refs[:4]}, "V")), 4)  # a small voice keeps everything

    def test_a_clip_without_a_pace_is_usable_by_its_pitch(self):
        no_pace = {"id": "en", "f0_level": "high", "loud_level": "normal", "quality": 3.0}
        self.assertEqual([r["id"] for r in director.usable({"V": [no_pace, {"id": "unmeasured"}]}, "V")], ["en"])

    def test_examples_cover_both_ends_of_each_measure(self):
        refs = [delivered("slow", rate="low"), delivered("fast", rate="high"), delivered("deep", f0="low"), delivered("highp", f0="high"),
                delivered("soft", loud="low"), delivered("loudc", loud="high"), delivered("plain")]
        self.assertEqual({r["id"] for r in director.examples({"V": refs}, "V")}, {"slow", "fast", "deep", "highp", "soft", "loudc"})

    def test_direct_writes_a_sheet_and_takes_the_llm_choice(self):
        lines = [{"voice": "NARRATOR", "label": "NARRATOR", "text": "他们跑了起来。"}, {"voice": "V", "label": "V", "text": "快跑！"}]
        bank = {"NARRATOR": [delivered("n1"), delivered("n2", rate="high")], "V": [delivered("v_fast", rate="high", loud="high"), delivered("v_calm"), delivered("v_slow", rate="low")]}
        prompts = []

        def fake_ask(prompt, schema, max_tokens=0):
            prompts.append(prompt)
            if "choice" in schema["properties"]:
                return {"choice": 1, "why": "closest situation"}
            return {n: {"mood": "neutral", "rate": "high", "f0": "normal", "loud": "high", "why": "urgent"} for n in schema["properties"]}

        with mock.patch.object(director.llm, "ask", fake_ask):
            out = director.direct(lines, [[1, 2]], bank, log=lambda m: None)
        self.assertEqual(set(out), {"1", "2"})
        self.assertEqual(out["2"]["sheet"]["rate"], "high")
        self.assertEqual(out["2"]["shortlist"][0], "v_fast")  # the clip delivered closest to the sheet is listed first
        self.assertEqual(out["2"]["delivery_id"], "v_fast")  # ... and choice 1 picks it
        self.assertEqual(out["1"]["delivery_id"], "n2")
        self.assertEqual(len(prompts), 3)  # one sheet call for the passage + one choice per line
        self.assertIn("快跑！", prompts[0])


    def run_mode(self, mode, sheet):
        lines = [{"voice": "V", "label": "V", "text": "太好了！"}]
        bank = {"V": [delivered("v_calm"), delivered("v_fast", rate="high"), delivered("v_slow", rate="low")]}
        asked = []

        def fake_ask(prompt, schema, max_tokens=0):
            asked.append(schema)
            if "choice" in schema["properties"]:
                return {"choice": 1}
            return {n: dict(sheet) for n in schema["properties"]}

        with mock.patch.object(director.llm, "ask", fake_ask):
            return director.direct(lines, [[1]], bank, log=lambda m: None, mode=mode)["1"], asked

    def test_sheets_are_checked_and_phrases_must_make_up_the_line(self):
        t = director.tidy({"mood": "happy", "pitch": 300, "volume": -40, "hold": "forever",
                           "phrases": [{"text": "各就各位，预备，", "pitch": 20, "volume": 3, "pace": 20, "hold": "very long"}, {"text": "跑！", "pitch": 80, "volume": 12}]},
                          "各就各位，预备， 跑！")
        self.assertEqual((t["hold"], t["phrases"][0]["pace"], t["phrases"][0]["hold"], t["phrases"][1]["pace"], t["phrases"][1]["hold"]), ("none", 40, "very long", 100, "none"))
        self.assertEqual((t["pitch"], t["volume"], t["f0"], t["loud"], len(t["phrases"])), (100, -12, "high", "low", 2))  # the levels the clip search uses, from the numbers
        wrong = director.tidy({"phrases": [{"text": "各就各位，", "pitch": 20, "volume": 3}, {"text": "跑！", "pitch": 80, "volume": 12}]}, "各就各位，预备，跑！")
        self.assertEqual(wrong["phrases"], [])  # pieces that do not give the line's text are dropped
        self.assertEqual(director.tidy({"phrases": [{"text": "跑！", "pitch": 80, "volume": 12}]}, "跑！")["phrases"], [])  # one piece is no split
        self.assertEqual((director.tidy(None, "x")["pitch"], director.tidy({"pitch": "loud"}, "x")["pitch"]), (0, 0))
        self.assertIn("pitch +", director.measured({"emotion": "neutral", "f0": 150, "loud": -18, "rate_level": "normal"}, (100, -22)))

    def test_a_sheet_can_mix_two_moods(self):
        sheet = {"mood": "sad", "mood2": "fearful", "mix": "some", "strength": "medium", "rate": "normal", "f0": "normal", "loud": "low", "why": "又怕又难过"}
        out, asked = self.run_mode("clips", sheet)
        self.assertEqual((out["sheet"]["mood"], out["sheet"]["mood2"], out["sheet"]["mix"]), ("sad", "fearful", "some"))
        props = asked[0]["properties"]["1"]["properties"]
        self.assertEqual((props["mood2"]["enum"], props["mix"]["enum"]), (director.MOODS, ["none", "some", "half"]))
        self.assertIn("strength", props)  # the LLM is asked how strong
        self.assertIn("melancholic", director.MOODS)
        moods = lambda **kw: director.moods_of({"mood": "sad", "mood2": "fearful", "mix": "half", **kw})
        self.assertEqual(moods(), ("sad", "fearful", 0.5, 1.0))
        self.assertEqual(moods(mix="none"), ("sad", None, 0.0, 1.0))  # no share: one mood
        self.assertEqual(moods(mood2="sad"), ("sad", None, 0.0, 1.0))  # the same mood twice
        self.assertEqual(moods(mood="neutral", mix="some"), ("fearful", None, 0.0, 0.3))  # neutral with some fear: a tinge of fear
        self.assertEqual((director.mood_words(sheet), director.mood_words(dict(sheet, mix="half")), director.mood_words(dict(sheet, mood="neutral"))),
                         ("悲伤夹杂害怕", "悲伤与害怕各半", "平静中略带害怕"))

    def test_the_clip_mode_takes_the_closest_clip_and_removed_modes_are_refused(self):
        calm = {"mood": "neutral", "strength": "light", "rate": "normal", "f0": "normal", "loud": "normal", "why": "plain"}
        out, asked = self.run_mode("clips", calm)
        self.assertEqual((out["delivery_id"], len(asked)), ("v_calm", 2))  # v_calm matches the sheet; one request for the sheet, one for the choice
        happy = {"mood": "happy", "strength": "medium", "rate": "high", "f0": "normal", "loud": "normal", "why": "glad"}
        out, _ = self.run_mode("clips", happy)  # no happy clip: the closest clip all the same
        self.assertTrue(out["delivery_id"])
        self.assertEqual(director.MODES, ("clips", "words"))  # "words": for VoxCPM2
        for gone in ("settings", "auto", "manner", "manner2", "loud"):
            with self.assertRaises(ValueError):
                director.direct([], [[1]], {}, mode=gone)

    def test_the_story_is_read_once_and_given_to_every_passage(self):
        lines = [{"voice": "NARRATOR", "label": "NARRATOR", "text": "老周回到了村子。"}, {"voice": "V", "label": "老周", "text": "我回来了。"}]
        story = {"summary": "老周离乡多年后回村。", "tone": "怀旧", "characters": [{"name": "老周", "about": "沉默的老船工"}]}
        prompts = []

        def fake_ask(prompt, schema, max_tokens=0):
            prompts.append(prompt)
            if "summary" in schema["properties"]:
                return story
            return {n: {"mood": "neutral", "strength": "light", "rate": "normal", "f0": "normal", "loud": "normal", "why": "plain"} for n in schema["properties"]}

        with mock.patch.object(director.llm, "ask", fake_ask):
            self.assertEqual(director.summarize(lines, log=lambda m: None), story)
            self.assertIn("老周：我回来了。", prompts[0])  # the whole text, with who speaks
            director.direct(lines, [[1, 2]], {}, log=lambda m: None, mode="clips", story=story)
        self.assertIn("老周离乡多年后回村", prompts[-1])
        self.assertIn("沉默的老船工", prompts[-1])

    def test_a_long_text_is_read_in_parts_then_joined(self):
        lines = [{"voice": "NARRATOR", "label": "NARRATOR", "text": "很长的一段叙述。" * 10} for _ in range(5)]
        calls = []

        def fake_ask(prompt, schema, max_tokens=0):
            calls.append(prompt)
            return {"summary": f"第{len(calls)}次", "tone": "平", "characters": []}

        with mock.patch.object(director.llm, "ask", fake_ask), mock.patch.object(director, "STORY_CHUNK", 200):
            st = director.summarize(lines, log=lambda m: None)
        self.assertEqual(len(calls), 3 + 1)  # three parts, then one call that joins them
        self.assertEqual(st["summary"], "第4次")
        with mock.patch.object(director.llm, "ask", side_effect=RuntimeError("down")):
            self.assertIsNone(director.summarize(lines, log=lambda m: None))  # directing goes on without it

    def test_direct_survives_an_llm_that_fails(self):
        lines = [{"voice": "V", "label": "V", "text": "快跑！"}, {"voice": "V", "label": "V", "text": "等等我。"}]
        bank = {"V": [delivered("v_fast", rate="high"), delivered("v_calm"), delivered("v_slow", rate="low")]}

        def no_choice(prompt, schema, max_tokens=0):  # sheets work, the per-line choice never does
            if "choice" in schema["properties"]:
                raise ValueError("cut off")
            return {n: {"mood": "neutral", "rate": "high", "f0": "normal", "loud": "normal", "why": "urgent"} for n in schema["properties"]}

        with mock.patch.object(director.llm, "ask", no_choice):
            out = director.direct(lines, [[1, 2]], bank, log=lambda m: None)
        self.assertEqual([out[n]["delivery_id"] for n in ("1", "2")], ["v_fast", "v_fast"])  # the clip delivered closest to the sheet
        with mock.patch.object(director.llm, "ask", mock.Mock(side_effect=RuntimeError("LLM down"))):
            out = director.direct(lines, [[1, 2]], bank, log=lambda m: None)
        self.assertEqual(out["1"]["sheet"]["rate"], "normal")  # no sheet: the voice's usual delivery
        self.assertIn(out["1"]["delivery_id"], {"v_fast", "v_calm", "v_slow"})


class CastingTest(unittest.TestCase):
    CARDS = {"NARRATOR": {"profile": {"summary": "narration"}, "sound": {}, "reserved": True},
             **{v: {"profile": {"gender": "男", "age": "中年", "identity": v, "personality": ["稳"], "speech": "平"},
                    "sound": {"pitch_vs_narration": 1.0, "rate_vs_narration": 1.0, "clips": 9}} for v in ("A", "B", "C")}}

    def run_cast(self, lines, ranking, known=None, recast=False):
        asked = []

        def fake_ask(prompt, schema, max_tokens=0):
            asked.append(schema)
            if "ranking" in schema["properties"]:
                return {"ranking": ranking, "why": "fits"}
            return {"gender": "男", "age": "中年", "identity": "船工", "personality": ["沉稳"], "speech": "平和", "summary": "老船工"}

        with mock.patch.object(casting.llm, "ask", fake_ask):
            return casting.cast(lines, self.CARDS, known, recast, log=lambda m: None), asked

    def test_new_character_gets_the_first_free_voice(self):
        lines = [{"label": "NARRATOR", "voice": "NARRATOR", "text": "老周说："}, {"label": "老周", "voice": "NARRATOR", "text": "走吧。"},
                 {"label": "A", "voice": "A", "text": "好。"}]
        res, asked = self.run_cast(lines, ["A", "B", "C"])
        self.assertEqual(res["老周"]["voice"], "B")  # A speaks in this text, so the next choice is used
        self.assertIn("A", res["老周"]["note"])
        self.assertNotIn("NARRATOR", asked[1]["properties"]["ranking"]["items"]["enum"])  # the narration voice is never offered

    def test_only_the_named_characters_are_cast(self):
        lines = [{"label": "老周", "voice": "NARRATOR", "text": "走吧。"}, {"label": "Z", "voice": "Z", "text": "好。"}]  # Z: a bank voice outside the menu
        with mock.patch.object(casting.llm, "ask", lambda p, schema, max_tokens=0: {"ranking": ["B", "C"], "why": "fits"} if "ranking" in schema["properties"]
                               else {"gender": "男", "age": "中年", "identity": "", "personality": [], "speech": "", "summary": ""}):
            res = casting.cast(lines, {"B": self.CARDS["B"], "C": self.CARDS["C"]}, log=lambda m: None, only=["老周"])
        self.assertEqual(list(res), ["老周"])

    def test_two_new_characters_do_not_share_a_voice(self):
        lines = [{"label": "甲", "voice": "NARRATOR", "text": "一。"}, {"label": "甲", "voice": "NARRATOR", "text": "二。"}, {"label": "乙", "voice": "NARRATOR", "text": "三。"}]
        res, _ = self.run_cast(lines, ["C", "B", "A"])
        self.assertEqual((res["甲"]["voice"], res["乙"]["voice"]), ("C", "B"))  # the character with more lines chooses first

    def test_a_saved_choice_is_kept_unless_recast(self):
        lines = [{"label": "老周", "voice": "NARRATOR", "text": "走吧。"}]
        res, asked = self.run_cast(lines, ["A", "B", "C"], known={"老周": {"voice": "C"}})
        self.assertEqual((res, asked), ({}, []))
        res, _ = self.run_cast(lines, ["A", "B", "C"], known={"老周": {"voice": "C"}}, recast=True)
        self.assertEqual(res["老周"]["voice"], "A")

    def test_characters_with_a_bank_voice_are_not_cast(self):
        res, asked = self.run_cast([{"label": "A", "voice": "A", "text": "好。"}], ["B", "C", "A"])
        self.assertEqual((res, asked), ({}, []))


if __name__ == "__main__":
    unittest.main()


class StopDirectingTest(unittest.TestCase):
    def test_stopping_keeps_what_was_decided_and_asks_the_llm_no_more(self):
        def clip_of(cid):
            return {"id": cid, "text": f"clip {cid}", "dur": 6.0, "quality": 3.0, "emotion": "neutral", "rate": 4.0, "f0": 150.0, "loud": -20.0,
                    "rate_level": "normal", "f0_level": "normal", "loud_level": "normal", "ctx_before": [], "ctx_after": []}

        bank = {"V": [clip_of("a"), clip_of("b")]}
        L = [{"voice": "V", "label": "V", "text": f"line {n}"} for n in range(1, 5)]
        asked = {"sheets": 0, "choices": 0}

        def ask(prompt, schema, max_tokens=0, **kw):
            if "choice" in schema["properties"]:
                asked["choices"] += 1
                return {"choice": 2}
            asked["sheets"] += 1
            return {k: dict(director.PLAIN) for k in schema["properties"]}

        with mock.patch.object(director.llm, "ask", ask):
            out = director.direct(L, [[1, 2, 3, 4]], bank, parallel=1, log=lambda m: None, should_stop=lambda: asked["choices"] >= 2)
            chosen = [n for n, x in out.items() if x.get("delivery_id")]
            self.assertEqual((chosen, [out[n]["delivery_id"] for n in chosen]), (["1", "2"], ["b", "b"]))  # the rest have a sheet but no clip
            self.assertEqual(asked, {"sheets": 1, "choices": 2})  # nothing was asked after the stop
            self.assertEqual(director.direct(L, [[1, 2]], bank, parallel=1, log=lambda m: None, should_stop=lambda: True), {})  # stopped before it began
            self.assertEqual(asked, {"sheets": 1, "choices": 2})
