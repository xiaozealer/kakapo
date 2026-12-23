"""The bindings of enhance, transcribe, translate, convert_voice, music and sfx, speak over several clips, and steps that
build on earlier steps (CONTRACTS.md sections 8 and 9.1), with the stand-in plugins of tests/plugins run through real
worker processes."""
import os

import numpy as np
import soundfile as sf

from kakapo.project.artifacts import ArtifactStore
from kakapo.project.store import ProjectStore
from kakapo.runtime.executor import Executor, PlanError
from tests.helpers import WorkspaceCase
from tests.test_pool import install_plugins, make_pool, make_registry

RATE = 16000


def write_wav(path, secs=1.0, channels=2, rate=RATE, seed=0):
    """16-bit noise: no two pieces of it are alike, so cuts of it are different artifacts (a pure tone repeats)."""
    x = (0.3 * np.random.default_rng(seed).uniform(-1, 1, (int(secs * rate), channels))).astype(np.float32)
    sf.write(path, x, rate, subtype="PCM_16")
    return path


class PlanCase(WorkspaceCase):
    SECS = 4.5  # transcribed as segments of 2, 2 and 0.5 seconds

    def setUp(self):
        super().setUp()
        install_plugins(self.ws)
        self.reg = make_registry(self.ws)
        self.pool = make_pool(self.ws, make_room=False)
        self.artifacts = ArtifactStore(self.ws)
        self.store = ProjectStore(self.ws, self.artifacts)
        self.ex = Executor(self.ws, self.reg, self.pool, self.artifacts, self.store, budget=lambda: 16.0)
        self.p = self.store.create("Talk")
        self.source_key = self.artifacts.put(write_wav(os.path.join(self.ws, "talk.wav"), secs=self.SECS), name="talk.wav")
        _, t = self.store.add_track(self.p.id, "Talk", "dialogue")
        self.track = t.id
        _, c = self.store.add_clip(self.p.id, t.id, [self.source_key], name="talk", start_s=3.0)
        self.clip = c.id

    def tearDown(self):
        self.pool.stop_all()
        super().tearDown()

    def run_plan(self, plan):
        jid = self.ex.start(self.p.id, plan)
        st = self.ex.wait(jid, 60)
        self.assertIn(st["state"], ("done", "failed", "cancelled"), st)
        return st

    def project(self):
        return self.store.load(self.p.id)

    def runs(self, plugin_id):
        return self.pool.stats(self.reg.get(plugin_id))["runs"]

    def samples(self, key):
        x, _ = sf.read(str(self.artifacts.path(key)), dtype="int16", always_2d=True)
        return x


class EnhanceAndVoiceTest(PlanCase):
    def test_enhance_adds_a_chosen_take_of_the_same_length(self):
        st = self.run_plan([{"op": "enhance/1", "clip": self.clip}])
        self.assertEqual(st["state"], "done", st)
        self.assertEqual(st["steps"][0]["plugin"]["id"], "test.enhance")
        c = self.project().clip(self.clip)
        self.assertEqual(len(c.takes), 2)
        self.assertEqual(c.chosen, 1)
        rec = self.artifacts.record(c.take)
        self.assertEqual((rec["op"], rec["inputs"]), ("enhance/1", [self.source_key]))
        self.assertEqual(self.samples(c.take).shape, self.samples(self.source_key).shape)
        self.assertEqual(self.store.times(self.project())[self.clip], (3.0, self.SECS))

    def test_change_voice_to_a_trimmed_clip_and_report_the_lowering(self):
        _, other = self.store.add_clip(self.p.id, self.track, [self.source_key], name="other", start_s=20.0)
        self.store.change_clip(self.p.id, other.id, trim={"start_s": 1.0, "end_s": 2.5})
        st = self.run_plan([{"op": "convert_voice/1", "clip": self.clip, "args": {"voice": {"refs": [other.id]}, "pitch_shift": 2}}])
        self.assertEqual(st["state"], "done", st)
        c = self.project().clip(self.clip)
        rec = self.artifacts.record(c.take)
        self.assertEqual(rec["op"], "convert_voice/1")
        self.assertEqual(rec["lowering"]["applied"], ["voice"])
        self.assertEqual(rec["lowering"]["dropped"], ["pitch_shift"])
        voice = rec["inputs"][1]
        cut = self.artifacts.record(voice)
        self.assertEqual((cut["origin"], cut["op"], cut["inputs"]), ("made", "cut", [self.source_key]))
        self.assertAlmostEqual(cut["dur"], 1.5, places=3)
        self.assertEqual(self.samples(c.take).shape, self.samples(self.source_key).shape)
        # The test worker outputs 70% of the source. The shared stage restores the original level.
        source = self.samples(self.source_key).astype(float)
        result = self.samples(c.take).astype(float)
        self.assertAlmostEqual(np.std(result) / np.std(source), 1., places=3)

    def test_conversion_does_not_bake_in_mix_levels_or_change_originals(self):
        _, other = self.store.add_clip(self.p.id, self.track, [self.source_key], name="reference")
        self.store.change_clip(self.p.id, self.clip, gain_db=-9)
        self.store.change_clip(self.p.id, other.id, gain_db=-12)
        self.store.change_track(self.p.id, self.track, gain_db=-6)
        original = self.samples(self.source_key)
        step = {"op": "convert_voice/1", "clip": self.clip, "args": {"voice": {"refs": [other.id]}}}
        status = self.run_plan([step])
        self.assertEqual(status["state"], "done", status)
        clip = self.project().clip(self.clip)
        self.assertEqual(clip.gain_db, -9)
        self.assertAlmostEqual(np.std(self.samples(clip.take)) / np.std(original), 1., places=3)
        np.testing.assert_array_equal(self.samples(self.source_key), original)
        self.store.change_clip(self.p.id, self.clip, chosen=0, gain_db=2)
        self.store.change_track(self.p.id, self.track, gain_db=0)
        self.assertTrue(self.run_plan([step])["steps"][0]["cache_hit"])

    def test_change_voice_needs_a_voice(self):
        with self.assertRaises(PlanError) as cm:
            self.ex.start(self.p.id, [{"op": "convert_voice/1", "clip": self.clip, "args": {}}])
        self.assertIn("Choose the voice", cm.exception.message)


class TranscribeTest(PlanCase):
    def test_a_transcript_is_kept_on_the_clip(self):
        st = self.run_plan([{"op": "transcribe/1", "clip": self.clip, "args": {"speakers": True}}])
        self.assertEqual(st["state"], "done", st)
        self.assertEqual(st["steps"][0]["clips"], [self.clip])
        c = self.project().clip(self.clip)
        tr = c.checks["transcript"]
        self.assertEqual(tr["lang"], "en")
        self.assertEqual(tr["by"], "test.transcribe")
        self.assertEqual(tr["take"], self.source_key)
        self.assertEqual([(s["start"], s["end"], s["text"], s["speaker"]) for s in tr["segments"]],
                         [(0.0, 2.0, "part 1", "A"), (2.0, 4.0, "part 2", "B"), (4.0, 4.5, "part 3", "A")])
        self.assertEqual(tr["segments"][0]["words"][1], {"start": 1.0, "end": 2.0, "text": "1"})
        self.assertEqual(c.takes, [self.source_key])  # no audio is made
        rec = self.artifacts.record(tr["artifact"])
        self.assertEqual((rec["ext"], rec["op"], rec["inputs"]), ("result", "transcribe/1", [self.source_key]))

    def test_the_same_transcription_again_runs_nothing(self):
        self.run_plan([{"op": "transcribe/1", "clip": self.clip}])
        runs = self.runs("test.transcribe")
        self.store.change_clip(self.p.id, self.clip, checks={})
        st = self.run_plan([{"op": "transcribe/1", "clip": self.clip}])
        self.assertTrue(st["steps"][0]["cache_hit"])
        self.assertEqual(self.runs("test.transcribe"), runs)
        self.assertEqual(len(self.project().clip(self.clip).checks["transcript"]["segments"]), 3)
        # after a restart too: no worker is started
        self.pool.stop_all()
        self.pool = make_pool(self.ws, make_room=False)
        self.ex = Executor(self.ws, self.reg, self.pool, self.artifacts, self.store, budget=lambda: 16.0)
        st = self.run_plan([{"op": "transcribe/1", "clip": self.clip}])
        self.assertTrue(st["steps"][0]["cache_hit"])
        self.assertEqual(self.pool.clients, {})
        # another language asked for is another request
        st = self.run_plan([{"op": "transcribe/1", "clip": self.clip, "args": {"lang": "zh"}}])
        self.assertFalse(st["steps"][0]["cache_hit"])
        self.assertEqual(self.project().clip(self.clip).checks["transcript"]["lang"], "zh")


class TranslateAndSpeakTest(PlanCase):
    def setUp(self):
        super().setUp()
        self.store.change_clip(self.p.id, self.clip, trim={"start_s": 0.5, "end_s": None})
        self.run_plan([{"op": "transcribe/1", "clip": self.clip}])

    def test_dub_uses_source_and_language_after_rename_and_skips_unrelated_names(self):
        _, unrelated = self.store.add_track(self.p.id, "Talk (zh)")
        step = {"op": "translate/1", "clip": self.clip, "args": {"to": "zh"}}
        first = self.run_plan([step])["steps"][0]["clips"]
        track = self.project().clip(first[0]).track
        self.assertNotEqual(track, unrelated.id)
        self.assertEqual(self.project().track(track).name, "Talk (zh) (2)")
        self.store.change_track(self.p.id, track, name="My dub")
        self.assertEqual(self.run_plan([step])["steps"][0]["clips"], first)
        self.assertEqual(self.project().track(track).name, "My dub")

    def test_translate_lays_pending_speech_clips_at_the_segments_times(self):
        st = self.run_plan([{"op": "translate/1", "clip": self.clip, "args": {"to": "zh", "context": "a talk"}}])
        self.assertEqual(st["state"], "done", st)
        p = self.project()
        dub = [p.clips[c] for c in st["steps"][0]["clips"]]
        self.assertEqual(len(dub), 3)
        track = p.track(dub[0].track)
        self.assertEqual((track.name, track.kind, track.layout), ("Talk (zh)", "dialogue", "anchored"))
        times = self.store.times(p)
        # the clip starts at 3.0 and plays from 0.5 into its take: a segment at t into the take is heard at 2.5 + t
        self.assertEqual([times[c.id][0] for c in dub], [2.5, 4.5, 6.5])
        for c, (sid, fit) in zip(dub, (("s1", 2.0), ("s2", 2.0), ("s3", 0.5))):
            self.assertEqual((c.kind, c.status, c.takes), ("speech", "pending", []))
            self.assertEqual(c.payload["text"], f"[zh] part {sid[1]}")
            self.assertEqual(c.payload["lang"], "zh")
            self.assertEqual(c.payload["source"], {"clip": self.clip, "segment": sid})
            self.assertEqual(c.payload["fit_s"], fit)
        # each voice is a cut of the source over its segment; the short last one borrows the nearest longer one
        refs = [c.payload["voice"]["refs"][0] for c in dub]
        self.assertEqual(refs[2], refs[1])
        for key, (lo, hi) in zip(refs, ((0.0, 2.0), (2.0, 4.0))):
            rec = self.artifacts.record(key)
            self.assertEqual((rec["op"], rec["inputs"], rec["args"]), ("cut", [self.source_key], {"start_s": lo, "end_s": hi}))
            self.assertEqual(rec["licence"], self.artifacts.record(self.source_key)["licence"])
        # translated again: the same clips, updated, not new ones
        st = self.run_plan([{"op": "translate/1", "clip": self.clip, "args": {"to": "zh", "context": "a talk"}}])
        self.assertTrue(st["steps"][0]["cache_hit"])
        self.assertEqual(st["steps"][0]["clips"], [c.id for c in dub])
        self.assertEqual(len(self.project().track(track.id).clips), 3)

    def test_speak_every_new_clip_and_record_overruns(self):
        st = self.run_plan([{"op": "translate/1", "clip": self.clip, "args": {"to": "en"}},
                            {"op": "speak/1", "args": {"clips": {"step": 0}}}])
        self.assertEqual(st["state"], "done", st)
        self.assertEqual(st["steps"][1]["items"], 3)
        self.assertEqual(st["steps"][1]["clips"], st["steps"][0]["clips"])
        p = self.project()
        for cid in st["steps"][0]["clips"]:
            c = p.clips[cid]
            self.assertEqual((c.status, len(c.takes)), ("ok", 1))
            rec = self.artifacts.record(c.take)
            self.assertEqual((rec["op"], rec["args"]["lang"]), ("speak/1", "en"))
            self.assertAlmostEqual(rec["dur"], 0.2 + 0.05 * len(c.payload["text"]), places=2)
            self.assertEqual(self.artifacts.record(c.payload["voice"]["refs"][0])["op"], "cut")
        # "[en] part 3" is 0.2 + 0.05 * 11 = 0.75 s long, a quarter second more than its 0.5 s segment
        last = p.clips[st["steps"][0]["clips"][-1]]
        self.assertAlmostEqual(last.checks["overrun_s"], 0.25, places=2)
        self.assertNotIn("overrun_s", p.clips[st["steps"][0]["clips"][0]].checks)

    def test_translate_needs_a_transcript_and_a_language(self):
        _, bare = self.store.add_clip(self.p.id, self.track, [self.source_key], name="bare", start_s=30.0)
        for args, clip, words in (({"to": "zh"}, bare.id, "transcribe it first"), ({}, self.clip, "language to translate into")):
            with self.assertRaises(PlanError) as cm:
                self.ex.start(self.p.id, [{"op": "translate/1", "clip": clip, "args": args}])
            self.assertIn(words, cm.exception.message)


class MusicAndEffectsTest(PlanCase):
    def test_music_and_an_effect_land_on_new_tracks_at_their_times(self):
        st = self.run_plan([{"op": "music/1", "args": {"prompt": "slow piano", "lyrics": "la la", "dur_s": 1.5, "start_s": 2.0}},
                            {"op": "sfx/1", "args": {"prompt": "a door closes", "dur_s": 0.5, "start_s": 4.0}}])
        self.assertEqual(st["state"], "done", st)
        p = self.project()
        music, effect = p.clips[st["steps"][0]["clips"][0]], p.clips[st["steps"][1]["clips"][0]]
        self.assertEqual((music.kind, p.track(music.track).kind, p.track(music.track).name), ("music", "music", "Music"))
        self.assertEqual(music.payload, {"prompt": "slow piano", "lyrics": "la la"})
        self.assertEqual((effect.kind, p.track(effect.track).kind, p.track(effect.track).name), ("effect", "effects", "Effects"))
        self.assertEqual(effect.payload, {"prompt": "a door closes"})
        times = self.store.times(p)
        self.assertEqual(times[music.id], (2.0, 1.5))
        self.assertEqual(times[effect.id], (4.0, 0.5))
        rec = self.artifacts.record(music.take)
        self.assertEqual(rec["lowering"]["dropped"], ["lyrics"])
        self.assertEqual(rec["lowering"]["applied"], ["prompt", "dur_s"])

    def test_a_named_track_is_used_and_a_clip_gets_a_new_take(self):
        st = self.run_plan([{"op": "sfx/1", "args": {"prompt": "rain", "dur_s": 1.0, "track": "Weather"}},
                            {"op": "sfx/1", "args": {"prompt": "thunder", "dur_s": 0.5, "track": "Weather"}}])
        p = self.project()
        a, b = (p.clips[s["clips"][0]] for s in st["steps"])
        self.assertEqual(a.track, b.track)
        self.assertEqual(self.store.times(p)[b.id][0], 1.0)  # after the track's last clip
        st = self.run_plan([{"op": "sfx/1", "clip": a.id, "args": {"dur_s": 2.0, "seed": 3}}])
        c = self.project().clip(a.id)
        self.assertEqual(len(c.takes), 2)
        self.assertAlmostEqual(self.artifacts.record(c.take)["dur"], 2.0, places=3)
        self.assertEqual(self.artifacts.record(c.take)["args"]["prompt"], "rain")

    def test_a_model_that_reads_only_english_is_not_given_a_chinese_description(self):
        from kakapo.ops.bindings import BINDINGS, written_in

        self.assertEqual([written_in(x) for x in ("a door slams", "门砰地关上", "ドアが閉まる", "문이 닫힌다")], ["en", "zh", "ja", "ko"])
        sfx, music = BINDINGS["sfx/1"], BINDINGS["music/1"]
        self.assertEqual(sfx.needs({"op": "sfx/1", "args": {"prompt": "门砰地关上", "dur_s": 1}}), ["lang:zh", "length:1"])
        self.assertEqual(music.needs({"op": "music/1", "args": {"prompt": "slow piano", "lyrics": "月亮代表我的心", "dur_s": 1}}),
                         ["lang:en", "lang:zh", "length:1"])
        from pathlib import Path

        toml = Path(self.reg.get("test.sfx").folder) / "plugin.toml"
        toml.write_text(toml.read_text().replace('contract = "sfx/1"\n', 'contract = "sfx/1"\nlanguages = ["en"]\n'))
        self.reg = make_registry(self.ws)
        self.ex = Executor(self.ws, self.reg, self.pool, self.artifacts, self.store, budget=lambda: 16.0)
        step = {"op": "sfx/1", "args": {"prompt": "门砰地关上", "dur_s": 1}}
        plugin, _, missing = self.ex.choice(step, self.project())
        self.assertIsNone(plugin)
        self.assertEqual(missing["en"], "No model here works in Chinese; the ones here take English.")
        self.assertEqual(missing["zh"], "这里没有模型支持中文；这里的模型支持英语。")
        self.assertEqual(self.ex.choice({"op": "sfx/1", "args": {"prompt": "a door slams", "dur_s": 1}}, self.project())[0].id, "test.sfx")

    def test_a_step_longer_than_a_model_makes_goes_to_one_that_can(self):
        """No fixed length for every model: each declares the most it makes at once ([op] max_s)."""
        from pathlib import Path

        toml = Path(self.reg.get("test.sfx").folder) / "plugin.toml"
        toml.write_text(toml.read_text().replace('contract = "sfx/1"\n', 'contract = "sfx/1"\nmax_s = 30\n'))
        self.reg = make_registry(self.ws)
        self.ex = Executor(self.ws, self.reg, self.pool, self.artifacts, self.store, budget=lambda: 16.0)
        self.assertEqual(self.ex.choice({"op": "sfx/1", "args": {"prompt": "rain", "dur_s": 30}}, self.project())[0].id, "test.sfx")
        plugin, _, missing = self.ex.choice({"op": "sfx/1", "args": {"prompt": "rain", "dur_s": 45}}, self.project())
        self.assertIsNone(plugin)
        self.assertEqual(missing["en"], "No model here makes 45 seconds at once; the longest here is 30 seconds.")
        # A step may still ask for more than ten minutes: a model that declares no maximum is not held to one.
        from kakapo.ops.bindings import BINDINGS

        BINDINGS["sfx/1"].static({"op": "sfx/1", "args": {"prompt": "rain", "dur_s": 900}})

    def test_lengths_are_checked(self):
        for args, words in (({"prompt": "x"}, "how long"), ({"prompt": "x", "dur_s": 0}, "more than zero"),
                            ({"dur_s": 3}, "Describe the music")):
            with self.assertRaises(PlanError) as cm:
                self.ex.start(self.p.id, [{"op": "music/1", "args": args}])
            self.assertIn(words, cm.exception.message)


class ReferenceTest(PlanCase):
    def test_a_step_uses_the_stem_an_earlier_step_made(self):
        st = self.run_plan([{"op": "separate/1", "clip": self.clip},
                            {"op": "enhance/1", "clip": {"step": 0, "pick": "speech"}},
                            {"op": "enhance/1", "clip": {"step": 0, "pick": 1}}])
        self.assertEqual(st["state"], "done", st)
        p = self.project()
        speech, music = (p.clips[c] for c in st["steps"][0]["clips"])
        self.assertEqual(speech.payload["stem"], "speech")
        self.assertEqual(st["steps"][1]["clips"], [speech.id])
        self.assertEqual(st["steps"][2]["clips"], [music.id])
        self.assertEqual(len(speech.takes), 2)
        self.assertEqual(self.artifacts.record(speech.take)["inputs"], [speech.takes[0]])

    def test_a_failed_step_fails_the_steps_built_on_it_and_no_others(self):
        os.environ["TEST_SPLIT_FAIL"] = "1"
        try:
            st = self.run_plan([{"op": "separate/1", "clip": self.clip},
                                {"op": "enhance/1", "clip": {"step": 0, "pick": "speech"}},
                                {"op": "transcribe/1", "clip": {"step": 1}},
                                {"op": "sfx/1", "args": {"prompt": "a bell", "dur_s": 0.5}}])
        finally:
            os.environ.pop("TEST_SPLIT_FAIL")
        self.assertEqual(st["state"], "failed")
        self.assertEqual([s["state"] for s in st["steps"]], ["failed", "failed", "failed", "done"])
        self.assertEqual(st["steps"][1]["error"], "Step 1 failed, so this step has nothing to work on.")
        self.assertEqual(st["steps"][2]["error"], "Step 2 failed, so this step has nothing to work on.")

    def test_references_that_cannot_be_resolved(self):
        st = self.run_plan([{"op": "separate/1", "clip": self.clip},
                            {"op": "enhance/1", "clip": {"step": 0, "pick": "other"}},
                            {"op": "enhance/1", "clip": {"step": 0, "pick": 5}},
                            {"op": "enhance/1", "clip": {"step": 0}}])
        self.assertEqual([s["state"] for s in st["steps"]], ["done", "failed", "failed", "failed"])
        self.assertEqual(st["steps"][1]["error"], "Step 1 made no other for this step to work on.")
        self.assertEqual(st["steps"][2]["error"], "Step 1 made 2 clip(s), so there is no clip number 6 to use.")
        self.assertEqual(st["steps"][3]["error"], "Step 1 made 2 clips; pick the one this step should use.")

    def test_references_refused_before_the_plan_starts(self):
        for plan, words in (([{"op": "enhance/1", "clip": {"step": 0}}], "only build on a step before it"),
                            ([{"op": "sfx/1", "args": {"prompt": "x", "dur_s": 1}}, {"op": "enhance/1", "clip": {"step": 1}}], "not on step 2"),
                            ([{"op": "sfx/1", "args": {"prompt": "x", "dur_s": 1}}, {"op": "enhance/1", "clip": {"step": "0"}}], "optional"),
                            ([{"op": "sfx/1", "args": {"prompt": "x", "dur_s": 1}}, {"op": "enhance/1", "clip": {"step": 0, "pick": -1}}], "a pick is"),
                            ([{"op": "separate/1", "clip": self.clip}, {"op": "translate/1", "clip": {"step": 0, "pick": "speech"}, "args": {}}],
                             "language to translate into")):
            with self.assertRaises(PlanError) as cm:
                self.ex.start(self.p.id, plan)
            self.assertIn(words, cm.exception.message)

    def test_a_transcribed_recording_brings_its_words_as_a_voice(self):
        """A model that needs the words of a voice's clip (Drama 3) gets them from the transcript, when the clip was
        not spoken from text."""
        from kakapo.ops.bindings import clip_words

        st = self.run_plan([{"op": "transcribe/1", "clip": self.clip}])
        self.assertEqual(st["state"], "done", st)
        c = self.project().clips[self.clip]
        heard = [s["text"] for s in c.checks["transcript"]["segments"]]
        self.assertTrue(heard and all(heard))
        self.assertEqual(clip_words(c), " ".join(heard))
        c.checks["transcript"]["lang"] = "zh"
        self.assertEqual(clip_words(c), "".join(heard))
        c.trim["end_s"] = c.checks["transcript"]["segments"][0]["end"]  # trimmed to its first sentence
        self.assertEqual(clip_words(c), heard[0])
        c.checks["transcript"]["take"] = "0" * 64  # the words of another take
        self.assertEqual(clip_words(c), "")
        c.payload = {"text": "typed words"}
        self.assertEqual(clip_words(c), "typed words")
        st = self.run_plan([{"op": "speak/1", "args": {"text": "hello", "lang": "en", "voice": {"refs": [self.clip]}}}])
        self.assertEqual(st["state"], "done", st)
        made = self.project().clips[st["steps"][0]["clips"][0]]
        self.assertEqual(self.artifacts.record(made.take)["args"]["voice"]["refs"][0]["text"], " ".join(heard))

    def test_a_reference_in_a_voice(self):
        st = self.run_plan([{"op": "separate/1", "clip": self.clip},
                            {"op": "speak/1", "args": {"text": "hello", "lang": "en", "voice": {"refs": [{"step": 0, "pick": "speech"}]}}}])
        self.assertEqual(st["state"], "done", st)
        p = self.project()
        speech = p.clips[st["steps"][0]["clips"][0]]
        made = p.clips[st["steps"][1]["clips"][0]]
        self.assertEqual(self.artifacts.record(made.take)["inputs"], [speech.take])
