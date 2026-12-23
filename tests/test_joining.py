import os
import shutil
import tempfile
import unittest
from unittest import mock

import numpy as np
import soundfile as sf

from kakapo.tts import joining


class LevelGainsTest(unittest.TestCase):
    def gains(self, levels, asked=None):
        files = [f"line{i}.wav" for i in range(len(levels))]
        with mock.patch.object(joining, "lufs", side_effect=lambda f: levels[files.index(f)]):
            return joining.level_gains(files, asked)

    def test_lines_within_two_db_of_the_chapter_keep_their_level(self):
        self.assertEqual(self.gains([-20.0, -21.5, -18.5, -20.0]), [0.0, 0.0, 0.0, 0.0])

    def test_lines_further_off_are_brought_to_two_db(self):
        # median -20: a quiet line at -24.6 comes up to -22, a loud one at -15 down to -18
        self.assertEqual(self.gains([-20.0, -24.6, -15.0, -20.0, -19.0]), [0.0, 2.6, -3.0, 0.0, 0.0])

    def test_what_was_asked_is_kept(self):
        # the second line was turned down 6 dB on purpose (Loudness slider or volume target): not brought back up
        self.assertEqual(self.gains([-20.0, -26.0, -20.0], asked=[0.0, -6.0, 0.0]), [0.0, 0.0, 0.0])

    def test_unmeasurable_lines_are_left_alone(self):
        self.assertEqual(self.gains([None, -20.0, -30.0, -20.0]), [0.0, 0.0, 8.0, 0.0])
        self.assertEqual(self.gains([None, -20.0]), [0.0, 0.0])


class GainedTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def test_identical_filenames_and_timestamps_in_different_directories(self):
        outputs = []
        for folder, level in (("first", 0.1), ("second", -0.1)):
            os.mkdir(os.path.join(self.dir, folder))
            path = os.path.join(self.dir, folder, "a.wav")
            sf.write(path, np.full(160, level), 16000)
            os.utime(path, (1700000000, 1700000000))
            out = joining.gained(path, 3, self.dir)
            outputs.append(out)
            self.assertAlmostEqual(sf.read(out)[0][0], level * 10 ** (3 / 20), places=3)
        self.assertNotEqual(*outputs)

    def test_negative_stereo_peak_reduces_both_channels_together(self):
        from kakapo.tts.audio import limit

        out = limit(np.array([[-2.0, 0.5]]), 16000, ceiling=0.8)
        np.testing.assert_allclose(out, [[-0.8, 0.2]])

    def test_a_raised_line_does_not_clip(self):
        sr = 22050
        y = 0.8 * np.sin(2 * np.pi * 220 * np.arange(sr) / sr).astype(np.float32)
        p = os.path.join(self.dir, "a.wav")
        sf.write(p, y, sr, subtype="PCM_16")
        self.assertEqual(joining.gained(p, 0.0, self.dir), p)
        out = joining.gained(p, 6.0, self.dir)
        z, _ = sf.read(out)
        self.assertLessEqual(np.abs(z).max(), 10 ** (-1 / 20) + 1e-3)
        self.assertGreater(np.sqrt(np.mean(z ** 2)), np.sqrt(np.mean(y ** 2)))  # louder, under the ceiling


if __name__ == "__main__":
    unittest.main()
