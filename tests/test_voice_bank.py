import os
import unittest

from kakapo.tts import joining, lexicon
from kakapo.tts.base import VoiceBank
from tests.helpers import WorkspaceCase, clip


class PickRefTest(WorkspaceCase):
    def bank(self, refs):
        self.write_json("clone/bank/bank.json", {"V": refs})
        return VoiceBank()

    def test_unknown_voice_has_no_clip(self):
        self.assertIsNone(self.bank([clip("a")]).pick_ref("nobody"))

    def test_cleanest_clip_among_the_typical_ones(self):
        vb = self.bank([clip("clean_but_atypical", own_sim=0.5, quality=4.0), clip("typical", own_sim=0.9, quality=2.5),
                        clip("typical_noisy", own_sim=0.95, quality=1.2)])
        self.assertEqual(vb.pick_ref("V")["id"], "typical")

    def test_clips_outside_5_to_9_seconds_are_not_preferred(self):
        vb = self.bank([clip("long_clean", dur=9.8, quality=4.0), clip("ok", dur=6.0, quality=2.0), clip("short_clean", dur=4.2, quality=3.9)])
        self.assertEqual(vb.pick_ref("V")["id"], "ok")

    def test_requested_mood_wins_when_the_bank_has_it(self):
        vb = self.bank([clip("n", quality=3.0), clip("angry", emotion="angry", quality=1.5)])
        self.assertEqual(vb.pick_ref("V", "angry")["id"], "angry")
        self.assertEqual(vb.pick_ref("V", "sad")["id"], "n")  # no sad clip: the neutral one

    def test_probe_winner_is_the_standing_clip(self):
        vb = self.bank([clip("clean", quality=4.0, probe={"place": 2}), clip("winner", quality=1.5, probe={"place": 1}), clip("other", quality=3.0)])
        self.assertEqual(vb.pick_ref("V")["id"], "winner")
        self.assertEqual(vb.pick_ref("V", "neutral")["id"], "clean")  # a mood asked by hand uses the quality rule

    def test_without_quality_scores_the_most_typical_clip(self):
        refs = [clip("a", own_sim=0.7), clip("b", own_sim=0.95), clip("c", own_sim=0.8)]
        for r in refs:
            del r["quality"]
        self.assertEqual(self.bank(refs).pick_ref("V")["id"], "b")

    def test_find_ref_and_voices(self):
        vb = self.bank([clip("a"), clip("b")])
        self.assertEqual(vb.voices(), ["V"])
        self.assertEqual(vb.find_ref("b")["id"], "b")
        self.assertIsNone(vb.find_ref("zzz"))


class JoiningLexiconTest(WorkspaceCase):
    def test_gap_is_longer_on_a_voice_change(self):
        pace = {"gap_same": 0.45, "gap_change": 0.7}
        self.assertEqual(joining.line_gaps(["N", "N", "A", "N"], pace), [0.45, 0.7, 0.7])
        self.assertEqual(joining.line_gaps(["N"], pace), [])

    def test_concat_list_has_silence_between_lines(self):
        import numpy as np
        import soundfile as sf

        files = []
        for name in ("one", "two"):
            path = os.path.join(self.ws, f"{name}.wav")
            sf.write(path, np.zeros(2205, dtype=np.int16), 22050)
            files.append(path)
        lst = joining.write_concat_list(files, [0.5], os.path.join(self.ws, "list.txt"), self.ws)
        with open(lst) as f:
            rows = f.read().splitlines()
        self.assertEqual(len(rows), 3)
        gap = rows[1].split("'")[1]
        self.assertAlmostEqual(sf.info(gap).duration, 0.5, places=3)
        self.assertEqual(sf.info(gap).samplerate, 22050)

    def test_names_are_respelled_only_when_a_lexicon_exists(self):
        self.assertEqual(lexicon.spoken("Mary王来了"), "Mary王来了")
        self.write_json("studio/lexicon.json", {"entries": [{"written": "Mary王", "spoken": "玛丽王"}, {"written": "Mary", "spoken": "玛丽"}]})
        self.assertEqual(lexicon.spoken("mary王和Mary来了"), "玛丽王和玛丽来了")  # case-insensitive, longest name first


if __name__ == "__main__":
    unittest.main()
