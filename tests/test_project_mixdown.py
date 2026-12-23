"""Mixdown checked by numbers on generated tones: placement, gain, mute, solo, trim, mono and stereo, two sample rates,
the limiter, export, and waveform peaks."""
import os
import shutil
import unittest
from unittest import mock

import numpy as np
import soundfile as sf

from kakapo.project import mixdown
from kakapo.project.store import ProjectStore
from tests.helpers import WorkspaceCase

SR = 44100


def write(path, x, sr):
    x = np.asarray(x, np.float32)
    sf.write(path, x if x.ndim == 2 else x[:, None], sr, subtype="FLOAT")
    return path


def sine(secs, sr, freq=440.0, amp=0.25):
    t = np.arange(int(round(secs * sr))) / sr
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def rms(x):
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))


def peak_freq(x, sr):
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    return float(np.argmax(spec) * sr / len(x))


class MixdownTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.ps = ProjectStore(self.ws)
        self.art = self.ps.artifacts
        self.n = 0

    def put(self, x, sr=SR):
        self.n += 1
        return self.art.put(write(os.path.join(self.ws, f"src{self.n}.wav"), x, sr))

    def project(self, channels=1, sr=SR):
        p = self.ps.create("Mix", sample_rate=sr, channels=channels)
        return p.id

    def mix(self, pid, **kw):
        return mixdown.mix(self.ps.load(pid), self.art, **kw)

    def test_placement_is_sample_exact(self):
        pid = self.project()
        _, t = self.ps.add_track(pid, "T")
        k = self.put(np.ones(SR // 2, np.float32) * 0.5)
        self.ps.add_clip(pid, t.id, [k], start_s=0.25)
        m = self.mix(pid)
        self.assertEqual(m.audio.shape, (int(0.75 * SR), 1))
        at = int(0.25 * SR)
        self.assertTrue(np.all(m.audio[:at] == 0))
        self.assertTrue(np.allclose(m.audio[at:], 0.5))
        self.assertEqual(m.audio.dtype, np.float32)

    def test_pan_is_reversible_and_keeps_mono_voice_power_and_source_intact(self):
        from kakapo.project.model import Clip, ProjectError

        pid = self.project(channels=2)
        _, track = self.ps.add_track(pid, "Host")
        voice = sine(0.5, SR)
        key = self.put(voice)
        _, clip = self.ps.add_clip(pid, track.id, [key])
        center = self.mix(pid).audio
        self.assertNotIn("pan", clip.to_dict())
        np.testing.assert_array_equal(center, np.stack([voice, voice], axis=1))
        for pan in (-1.0, -0.24, 0.76, 1):
            self.ps.change_clip(pid, clip.id, pan=pan)
            audio = self.mix(pid).audio
            self.assertAlmostEqual(rms(center), rms(audio), places=6)
            np.testing.assert_allclose(audio[:, 0], voice * np.sqrt(1 - pan), atol=1e-7)
            np.testing.assert_allclose(audio[:, 1], voice * np.sqrt(1 + pan), atol=1e-7)
            np.testing.assert_array_equal(self.mix(pid, channels=1).audio[:, 0], voice)
        _, clip = self.ps.change_clip(pid, clip.id, pan=0)
        self.assertEqual(clip.takes, [key])
        np.testing.assert_array_equal(center, self.mix(pid).audio)
        for invalid in (True, "left", float("nan"), -1.1, 2, 1e300):
            with self.assertRaises(ProjectError):
                Clip.from_dict({**clip.to_dict(), "pan": invalid})
        project = self.ps.load(pid)
        project.track(track.id).extra["locked"] = "This track is locked."
        self.ps.save(project)
        with self.assertRaises(ProjectError):
            self.ps.change_clip(pid, clip.id, pan=-1)
        np.testing.assert_array_equal(center, self.mix(pid).audio)

    def test_stereo_balance_does_not_crossfeed(self):
        pid = self.project(channels=2)
        _, track = self.ps.add_track(pid, "Ambience")
        pair = np.column_stack([sine(0.1, SR), sine(0.1, SR, 250)])
        _, clip = self.ps.add_clip(pid, track.id, [self.put(pair)])
        self.ps.change_clip(pid, clip.id, pan=0.75, gain_db=-6.0)
        expected = pair * 10 ** (-6 / 20) * np.sqrt([0.25, 1.75])
        np.testing.assert_allclose(self.mix(pid).audio, expected, atol=1e-7)

    def test_a_mix_longer_than_24_hours_is_refused_before_it_is_made(self):
        from kakapo.project.model import ProjectError

        pid = self.project()
        _, t = self.ps.add_track(pid, "T")
        k = self.put(np.ones(SR // 2, np.float32) * 0.5)
        _, c = self.ps.add_clip(pid, t.id, [k], start_s=0.0)
        p = self.ps.load(pid)
        p.clips[c.id].placement = {"start_s": 1e9}  # as a hand-edited project.json could have it
        with mock.patch.object(mixdown.np, "zeros", side_effect=AssertionError("allocated")):
            with self.assertRaises(ProjectError) as cm:
                mixdown.mix(p, self.art)
        self.assertIn("longer than 24 hours", str(cm.exception))
        p.clips[c.id].placement = {"start_s": float("inf")}
        with self.assertRaises(ProjectError):
            mixdown.mix(p, self.art)

    def test_clip_and_track_gain_add_in_db(self):
        pid = self.project()
        _, t = self.ps.add_track(pid, "T")
        x = sine(1.0, SR)
        _, c = self.ps.add_clip(pid, t.id, [self.put(x)], start_s=0)
        self.ps.level_clip(pid, c.id, -6.0)
        self.ps.change_track(pid, t.id, gain_db=-4.0)
        m = self.mix(pid)
        np.testing.assert_allclose(m.audio[:, 0], x * 10 ** (-10 / 20), atol=1e-6)

    def test_mute_and_solo(self):
        pid = self.project()
        _, a = self.ps.add_track(pid, "A")
        _, b = self.ps.add_track(pid, "B")
        _, c = self.ps.add_track(pid, "C")
        xa, xb, xc = sine(1, SR, 300, 0.1), sine(1, SR, 500, 0.1), sine(1, SR, 700, 0.1)
        for t, x in ((a, xa), (b, xb), (c, xc)):
            self.ps.add_clip(pid, t.id, [self.put(x)], start_s=0)
        np.testing.assert_allclose(self.mix(pid).audio[:, 0], xa + xb + xc, atol=1e-6)
        self.ps.change_track(pid, b.id, mute=True)
        np.testing.assert_allclose(self.mix(pid).audio[:, 0], xa + xc, atol=1e-6)
        self.ps.change_track(pid, c.id, solo=True)
        np.testing.assert_allclose(self.mix(pid).audio[:, 0], xc, atol=1e-6)
        self.ps.change_track(pid, b.id, solo=True)  # solo clears mute, other solos remain
        np.testing.assert_allclose(self.mix(pid).audio[:, 0], xb + xc, atol=1e-6)
        self.ps.change_track(pid, b.id, mute=True)
        np.testing.assert_allclose(self.mix(pid).audio[:, 0], xc, atol=1e-6)
        self.ps.change_track(pid, c.id, solo=False)
        np.testing.assert_allclose(self.mix(pid).audio[:, 0], xa + xc, atol=1e-6)

    def test_trim_cuts_into_the_chosen_take(self):
        pid = self.project()
        _, t = self.ps.add_track(pid, "T")
        ramp = np.linspace(0, 0.5, SR, endpoint=False, dtype=np.float32)
        other = np.full(SR, 0.1, np.float32)
        _, c = self.ps.add_clip(pid, t.id, [self.put(other)], start_s=1.0)
        self.ps.add_take(pid, c.id, self.put(ramp))  # chosen
        self.ps.trim_clip(pid, c.id, 0.25, 0.75)
        m = self.mix(pid)
        self.assertEqual(len(m.audio), int(1.5 * SR))
        np.testing.assert_allclose(m.audio[SR:, 0], ramp[SR // 4:3 * SR // 4], atol=1e-7)
        self.ps.choose_take(pid, c.id, 0)
        np.testing.assert_allclose(self.mix(pid).audio[SR:, 0], 0.1, atol=1e-7)

    def test_a_fade_out_brings_the_end_of_a_trimmed_clip_to_silence(self):
        pid = self.project()
        _, t = self.ps.add_track(pid, "Music")
        flat = np.full(2 * SR, 0.4, np.float32)
        _, c = self.ps.add_clip(pid, t.id, [self.put(flat)])
        self.ps.change_clip(pid, c.id, trim={"start_s": 0.0, "end_s": 1.5, "fade_out_s": 0.5})
        x = self.mix(pid).audio[:, 0]
        self.assertEqual(len(x), int(1.5 * SR))
        np.testing.assert_allclose(x[:SR], 0.4, atol=1e-7)  # untouched before the fade
        fade = x[SR:]
        self.assertTrue(np.all(np.diff(fade) <= 1e-7), "it only falls")
        self.assertAlmostEqual(float(fade[len(fade) // 2]), 0.2, places=3)  # halfway: half as loud
        self.assertLess(abs(float(fade[-1])), 1e-3)  # and silent at the end
        self.ps.change_clip(pid, c.id, trim={"end_s": 1.5})  # a trim that leaves the fade out keeps it
        np.testing.assert_allclose(self.mix(pid).audio[:, 0], x, atol=1e-7)
        self.ps.change_clip(pid, c.id, trim={"fade_out_s": 0})
        np.testing.assert_allclose(self.mix(pid).audio[:, 0], 0.4, atol=1e-7)
        self.assertNotIn("fade_out_s", self.ps.load(pid).clip(c.id).trim)  # none: not written

    def test_mono_to_stereo_and_stereo_to_mono(self):
        x = sine(0.5, SR)
        st = np.stack([x, -0.5 * x], axis=1)
        pid = self.project(channels=2)
        _, t = self.ps.add_track(pid, "T")
        self.ps.add_clip(pid, t.id, [self.put(x)], start_s=0)
        m = self.mix(pid)
        self.assertEqual(m.audio.shape[1], 2)
        np.testing.assert_allclose(m.audio[:, 0], x, atol=1e-7)
        np.testing.assert_allclose(m.audio[:, 1], x, atol=1e-7)
        pid2 = self.project(channels=1)
        _, t2 = self.ps.add_track(pid2, "T")
        self.ps.add_clip(pid2, t2.id, [self.put(st)], start_s=0)
        m2 = self.mix(pid2)
        self.assertEqual(m2.audio.shape[1], 1)
        np.testing.assert_allclose(m2.audio[:, 0], 0.25 * x, atol=1e-7)
        np.testing.assert_allclose(self.mix(pid2, channels=2).audio[:, 1], -0.5 * x, atol=1e-7)  # stereo stays stereo

    def test_two_sample_rates_with_both_resamplers(self):
        pid = self.project()
        _, t1 = self.ps.add_track(pid, "low")
        _, t2 = self.ps.add_track(pid, "high")
        self.ps.add_clip(pid, t1.id, [self.put(sine(1.0, 22050, 440), 22050)], start_s=0)
        self.ps.add_clip(pid, t2.id, [self.put(sine(1.0, 48000, 1000), 48000)], start_s=2.0)
        p = self.ps.load(pid)
        for method in ([mixdown.RESAMPLER] + (["linear"] if mixdown.RESAMPLER != "linear" else [])):
            m = mixdown.mix(p, self.art, resampler=method)
            self.assertEqual(m.resampler, method)
            self.assertEqual(m.sample_rate, SR)
            self.assertAlmostEqual(len(m.audio) / SR, 3.0, delta=2 / SR)
            a, b = m.audio[2000:SR - 2000, 0], m.audio[2 * SR + 2000:3 * SR - 2000, 0]
            self.assertAlmostEqual(peak_freq(a, SR), 440, delta=2)
            self.assertAlmostEqual(peak_freq(b, SR), 1000, delta=2)
            self.assertAlmostEqual(rms(a), 0.25 / np.sqrt(2), delta=0.003)
            self.assertAlmostEqual(rms(b), 0.25 / np.sqrt(2), delta=0.003)
            self.assertTrue(np.all(m.audio[SR + 100:2 * SR - 100] == 0))
        # the stored take is not resampled
        self.assertEqual(self.art.record(p.clips["c1"].take)["sample_rate"], 22050)

    def test_flow_track_mixes_in_order_with_gaps(self):
        pid = self.project()
        _, t = self.ps.add_track(pid, "F", "dialogue", "flow")
        self.ps.add_clip(pid, t.id, [self.put(np.full(SR // 2, 0.2, np.float32))], gap_s=0.5)
        self.ps.add_clip(pid, t.id, [self.put(np.full(SR // 4, 0.4, np.float32))], gap_s=0.25)
        m = self.mix(pid).audio[:, 0]
        self.assertEqual(len(m), int(1.5 * SR))
        self.assertTrue(np.all(m[:SR // 2] == 0))
        self.assertTrue(np.allclose(m[SR // 2:SR], 0.2))
        self.assertTrue(np.all(m[SR:int(1.25 * SR)] == 0))
        self.assertTrue(np.allclose(m[int(1.25 * SR):], 0.4))

    def test_limiter_keeps_the_sum_from_clipping(self):
        pid = self.project()
        for i in range(3):
            _, t = self.ps.add_track(pid, f"T{i}")
            self.ps.add_clip(pid, t.id, [self.put(sine(1.0, SR, 220, 0.6))], start_s=0)
        m = self.mix(pid)
        self.assertGreater(m.peak_before_limit, 1.5)
        self.assertLessEqual(float(np.abs(m.audio).max()), mixdown.CEILING + 1e-6)
        self.assertGreater(float(np.abs(m.audio).max()), 0.8)
        quiet = sine(0.5, SR, 220, 0.3)[:, None]
        self.assertIs(mixdown.limit(quiet, SR), quiet)

    def test_running_min(self):
        rng = np.random.default_rng(0)
        g = rng.random(1000)
        got = mixdown._running_min(g, 7)
        want = np.array([g[max(0, i - 7):i + 8].min() for i in range(len(g))])
        np.testing.assert_array_equal(got, want)

    def test_export_wav_and_mp3(self):
        pid = self.project(channels=2)
        _, t = self.ps.add_track(pid, "T")
        self.ps.add_clip(pid, t.id, [self.put(sine(1.0, SR))], start_s=0.5)
        p = self.ps.load(pid)
        out = os.path.join(self.ws, "out.wav")
        r = mixdown.export(p, self.art, out, "wav")
        self.assertAlmostEqual(r["duration_s"], 1.5)
        info = sf.info(out)
        self.assertEqual((info.samplerate, info.channels, info.subtype), (SR, 2, "PCM_24"))
        mono = mixdown.export(p, self.art, os.path.join(self.ws, "mono.wav"), "wav", channels=1)
        self.assertEqual((mono["channels"], sf.info(mono["path"]).channels), (1, 1))
        if shutil.which("ffmpeg"):
            r = mixdown.export(p, self.art, os.path.join(self.ws, "out.mp3"), "mp3")
            self.assertGreater(os.path.getsize(r["path"]), 1000)

    def test_peaks_and_their_cache(self):
        x = np.concatenate([np.full(SR, 0.5, np.float32), np.full(SR, -0.25, np.float32)])
        k = self.put(x)
        path = self.art.path(k)
        out = mixdown.peaks(path, 4)
        self.assertEqual(out["peaks"], [[0.5, 0.5], [0.5, 0.5], [-0.25, -0.25], [-0.25, -0.25]])
        self.assertAlmostEqual(out["dur"], 2.0)
        cached = path.with_name(f"{k}.peaks-4.json")
        self.assertTrue(cached.is_file())
        self.assertEqual(mixdown.peaks(path, 4), out)
        st = np.stack([sine(1.0, SR, 5, 0.5), -sine(1.0, SR, 5, 0.25)], axis=1)
        many = mixdown.peaks(self.art.path(self.put(st)), 800)["peaks"]
        self.assertEqual(len(many), 800)
        self.assertAlmostEqual(max(b for _, b in many), 0.5, places=3)
        self.assertAlmostEqual(min(a for a, _ in many), -0.5, places=3)
        self.art.collect(0)  # the cached peaks go with their artifact
        self.assertFalse(cached.exists())


if __name__ == "__main__":
    unittest.main()
