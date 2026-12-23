"""The per-voice cap on bank candidates (pipeline/voices.py: levels, spread_pick, cap_bank)."""
import unittest

from kakapo.pipeline import voices


def turn(k, voice, text, dur, f0, bank=True):
    return {"id": f"{voice}{k}", "voice": voice, "text": text, "dur": dur, "f0": f0, "bank": bank}


class BankCapTest(unittest.TestCase):
    def test_levels_are_terciles_and_few_values_are_all_normal(self):
        self.assertEqual(voices.levels([1, 2, 3, 4, 5, 6, None]), ["low", "low", "normal", "normal", "high", "high", None])
        self.assertEqual(voices.levels([1, 9, None]), ["normal", "normal", None])

    def test_spread_pick_takes_the_best_of_every_cell_before_the_second_best_of_any(self):
        items = [("a", 9), ("a", 8), ("a", 7), ("b", 1), ("c", 2)]
        got = voices.spread_pick(items, 3, cell=lambda x: x[0], score=lambda x: x[1])
        self.assertEqual(sorted(got), [("a", 9), ("b", 1), ("c", 2)])
        self.assertEqual(len(voices.spread_pick(items, 10, cell=lambda x: x[0], score=lambda x: x[1])), 5)

    def test_a_voice_over_the_cap_keeps_its_cleanest_turns_across_pace_and_pitch_and_others_are_untouched(self):
        slow, fast = "慢" * 10, "快" * 40  # 4 s turns: 2.5 and 10 characters per second
        big = [turn(k, "大", slow if k % 2 else fast, 4.0, 100.0 + 10 * (k % 3)) for k in range(12)]
        small = [turn(k, "小", slow, 4.0, 120.0) for k in range(3)]
        other = [turn(0, "大", slow, 20.0, 110.0, bank=False)]
        out = big + small + other
        quality = {t["id"]: float(k) for k, t in enumerate(big)}  # later turns are cleaner
        scored = []

        def score(turns):
            scored.extend(t["id"] for t in turns)
            return [quality[t["id"]] for t in turns]

        voices.cap_bank(out, 6, score=score, log=lambda m: None)
        kept = [t for t in big if t["bank"]]
        self.assertEqual(len(kept), 6)
        self.assertEqual(sorted(scored), sorted(t["id"] for t in big))  # only the voice over the cap is scored
        self.assertTrue(all(t["bank"] for t in small))
        self.assertFalse(other[0]["bank"])
        self.assertIn("大11", {t["id"] for t in kept})  # the cleanest turn stays
        self.assertEqual({len(t["text"]) for t in kept}, {10, 40})  # both paces are still there
        self.assertEqual({t["f0"] for t in kept}, {100.0, 110.0, 120.0})  # and every pitch level


if __name__ == "__main__":
    unittest.main()
