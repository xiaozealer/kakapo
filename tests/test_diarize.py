"""`kakapo diarize`: sentence labels from speaker turns, linking speakers across recordings, renaming, a speaker cap
(the Nemotron plugin's cap_speakers, read from its folder). No models."""
import importlib.util
import unittest
from pathlib import Path

import numpy as np

from kakapo.diarizer import EXTRA
from kakapo.pipeline.diarize import assign_sentences, link_speakers, parse_names

_spec = importlib.util.spec_from_file_location("nemotron_model_caps", Path(__file__).resolve().parents[1] / "src" / "kakapo"
                                               / "plugins" / "nvidia.nemotron3-diarization" / "nemotron_model.py")
_nm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_nm)
cap_speakers = _nm.cap_speakers

HAVE_SCIPY = importlib.util.find_spec("scipy") is not None


class AssignSentences(unittest.TestCase):
    turns = [(0.0, 5.0, "0"), (4.8, 9.0, "1"), (6.0, 7.0, "0")]

    def test_the_speaker_covering_most_of_the_sentence(self):
        self.assertEqual(assign_sentences([{"start": 1.0, "end": 4.0}], self.turns), ["0"])

    def test_two_people_at_once_is_overlap(self):
        # 6.0-7.0: speaker 1 throughout, speaker 0 for all of it as well
        self.assertEqual(assign_sentences([{"start": 6.0, "end": 7.0}], self.turns), ["OVERLAP"])

    def test_the_overlap_share_sets_where_overlap_starts(self):
        # 4.0-6.0: speaker 0 covers 1.0 s, speaker 1 covers 1.2 s -> both over 20% -> overlap; at 40% allowed it is speaker 1
        sent = [{"start": 4.0, "end": 6.0}]
        self.assertEqual(assign_sentences(sent, self.turns), ["OVERLAP"])
        self.assertEqual(assign_sentences(sent, self.turns, overlap=0.6), ["1"])

    def test_silence_is_other(self):
        self.assertEqual(assign_sentences([{"start": 10.0, "end": 12.0}], self.turns), ["OTHER"])

    def test_nested_unsorted_turns_keep_coverage_and_tie_order(self):
        turns = [(5, 6, "brief"), (0, 10, "long"), (2, 3, "early"), (10, 12, "next")]
        sents = [{"start": a, "end": b} for a, b in [(10, 12), (5, 6), (8, 9), (2, 3)]]
        self.assertEqual(assign_sentences(sents, turns, overlap=1), ["next", "brief", "long", "long"])


@unittest.skipUnless(HAVE_SCIPY, "needs scipy")
class LinkSpeakers(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(0)
        self.people = rng.standard_normal((3, 64))
        # 6 local speakers: person 0 in three recordings, person 1 in two, person 2 in one
        self.who = [0, 1, 0, 2, 1, 0]
        self.cents = np.array([self.people[p] + 0.15 * rng.standard_normal(64) for p in self.who])
        self.secs = np.array([100, 50, 80, 10, 40, 60], dtype=float)

    def test_same_person_linked_and_numbered_by_speech(self):
        g = link_speakers(self.cents, self.secs, threshold=0.5)
        self.assertEqual(len(set(g)), 3)
        self.assertEqual({g[i] for i, p in enumerate(self.who) if p == 0}, {0})  # most speech -> S01
        self.assertEqual(len({g[i] for i, p in enumerate(self.who) if p == 1}), 1)

    def test_total_speakers_forces_the_count(self):
        self.assertEqual(len(set(link_speakers(self.cents, self.secs, total=2))), 2)

    def test_one_or_none(self):
        self.assertEqual(list(link_speakers(self.cents[:1], self.secs[:1])), [0])
        self.assertEqual(len(link_speakers(np.zeros((0, 64)), np.zeros(0))), 0)


class CapSpeakers(unittest.TestCase):
    turns = [(0.0, 5.0, "0"), (5.0, 6.0, "2"), (6.0, 9.0, "1"), (9.0, 12.0, "0")]

    def test_no_count_keeps_every_speaker(self):
        self.assertEqual(cap_speakers(self.turns, None), self.turns)
        self.assertEqual(cap_speakers(self.turns, 0), self.turns)

    def test_least_speech_beyond_the_count_becomes_other_and_stays_speech(self):
        self.assertEqual(cap_speakers(self.turns, 2), [(0.0, 5.0, "0"), (5.0, 6.0, EXTRA), (6.0, 9.0, "1"), (9.0, 12.0, "0")])
        self.assertEqual(assign_sentences([{"start": 5.0, "end": 6.0}], cap_speakers(self.turns, 2)), ["OTHER"])


class Names(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_names("S01=老王, S02=小李"), {"S01": "老王", "S02": "小李"})
        self.assertEqual(parse_names(""), {})
        with self.assertRaises(SystemExit):
            parse_names("S01")


if __name__ == "__main__":
    unittest.main()
