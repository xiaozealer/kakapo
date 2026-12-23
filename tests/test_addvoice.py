"""Adding a voice from uploaded recordings (pipeline/addvoice.py, VoiceBank's studio voices, casting with their cards).
No models: speech recognition and the scorer are replaced by stand-ins; the music removal's worker by a stand-in for steps.run."""
import importlib.util
import json
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

from kakapo import script
from kakapo.pipeline import addvoice
from kakapo.pipeline.addvoice import plan_clips
from kakapo.tts.base import VoiceBank
from tests.helpers import WorkspaceCase, clip

HAVE_AUDIO_LIBS = all(importlib.util.find_spec(m) for m in ("torch", "torchaudio", "librosa"))
S = lambda a, b, t="句。": {"start": a, "end": b, "text": t}  # noqa: E731


class RecogniseTest(unittest.TestCase):
    def test_qwens_timed_clauses_with_their_words_tidied(self):
        from unittest import mock

        from kakapo.pipeline import addvoice
        heard = [[{"start": 0.5, "end": 1.5, "text": "This authorized the admission of all.", "ts": [[0.5, 0.7]]}],
                 [{"start": 0.2, "end": 1.0, "text": "我们走吧。", "ts": [[0.2, 0.4], [0.4, 0.6]]}]]
        with mock.patch("kakapo.asr.sentences", lambda wavs: heard) as _:
            out = addvoice.recognise(["a.wav", "b.wav"])
        self.assertEqual([[s["text"] for s in f] for f in out], [[addvoice.tidy(heard[0][0]["text"])], [addvoice.tidy("我们走吧。")]])
        self.assertEqual(out[1][0]["ts"], [[0.2, 0.4], [0.4, 0.6]])  # per-character times, for split_at_silences


class EnglishTextTest(unittest.TestCase):
    def test_syllables_count_chinese_characters_and_english_vowel_groups(self):
        from kakapo.speech_models import syllables

        self.assertEqual(syllables("春天的早上。"), 5)
        self.assertEqual(syllables("The giant's garden was lovely, beautiful."), 11)  # the(1) giant's(2) garden(2) was(1) lovely(2) beautiful(3)
        self.assertEqual(syllables("Lily陈来了"), 5)

    def test_english_sentences_get_english_marks_and_spaces(self):
        self.assertEqual(addvoice.tidy("with due discretion， the incident itself may，"), "with due discretion, the incident itself may,")
        self.assertEqual(addvoice.tidy("他来了，"), "他来了，")
        self.assertEqual(addvoice.tidy("with due discretion，the incident"), "with due discretion, the incident")
        clips, _ = plan_clips([S(0.5, 3.0, "he came."), S(3.2, 6.0, "she left."), S(7.0, 10.0, "他来了。"), S(10.1, 13.0, "她走了。")], 13.5)
        self.assertEqual([c["text"] for c in clips], ["he came. she left.", "他来了。她走了。"])


class PlanClipsTest(unittest.TestCase):
    def test_neighbouring_sentences_are_joined_up_to_9_seconds(self):
        clips, dropped = plan_clips([S(0.5, 3.0, "一。"), S(3.3, 6.0, "二。"), S(6.2, 9.8, "三。"), S(10.0, 12.0, "四。")], 13.0)
        self.assertEqual([c["text"] for c in clips], ["一。二。", "三。四。"])
        self.assertEqual(dropped, {"short": 0, "long": 0, "other_speaker": 0})

    def test_a_long_pause_ends_a_clip(self):
        clips, _ = plan_clips([S(0.05, 4.0), S(4.1, 8.0), S(9.5, 13.0)], 13.1)
        self.assertEqual([(c["start"], c["end"]) for c in clips], [(0.05, 8.0), (9.5, 13.0)])

    def test_a_long_sentence_is_cut_at_the_silences_inside_it(self):
        sr = 16000
        t = np.arange(16 * sr) / sr
        y = 0.3 * np.sin(2 * np.pi * 200 * t) * ~(((t > 5.0) & (t < 5.8)) | ((t > 11.0) & (t < 11.8)))  # three phrases, two pauses
        s = {"start": 0.2, "end": 15.8, "text": "放首歌开灯关窗。", "ts": [(0.3, 1.0), (1.0, 2.0), (2.0, 4.9), (6.0, 7.0), (7.0, 10.9), (12.0, 13.0), (13.0, 15.7)]}
        parts = addvoice.split_at_silences([s], y, sr)
        self.assertEqual([p["text"] for p in parts], ["放首歌", "开灯", "关窗。"])
        self.assertTrue(5.0 < parts[0]["end"] < 5.8 and 11.0 < parts[1]["end"] < 11.8, parts)
        short = {"start": 0.2, "end": 4.0, "text": "放首歌。", "ts": []}
        self.assertEqual(addvoice.split_at_silences([short], y, sr), [short])  # within the limit: as it was

    def test_cuts_move_into_the_nearest_pause(self):
        sr = 16000
        t = np.arange(12 * sr) / sr
        y = 0.3 * np.sin(2 * np.pi * 200 * t) * ~((t > 4.0) & (t < 4.3))  # speech-like tone with one pause at 4.0-4.3 s
        clips = addvoice.snap_to_pauses([{"start": 0.2, "end": 4.4, "text": "a"}, {"start": 4.4, "end": 8.0, "text": "b"},
                                         {"start": 8.0, "end": 11.8, "text": "c"}], y, sr)
        self.assertEqual((clips[0]["start"], clips[2]["end"]), (0.0, 12.0))  # near the file's ends: the ends
        self.assertTrue(4.0 < clips[0]["end"] < 4.3, clips)  # the timestamp ran past the pause: pulled back into it
        self.assertEqual(clips[0]["end"], clips[1]["start"])  # neighbours still meet
        self.assertAlmostEqual(clips[1]["end"], 8.0, delta=0.3)  # no pause nearby: stays within reach

    def test_long_sentences_and_short_leftovers_are_dropped(self):
        clips, dropped = plan_clips([S(0.0, 12.0), S(13.0, 14.0), S(16.0, 21.0)], 22.0)
        self.assertEqual(len(clips), 1)
        self.assertEqual(dropped, {"short": 1, "long": 1, "other_speaker": 0})

    def test_spans_keep_one_speaker_and_a_clip_never_crosses_another_speaker(self):
        sents = [S(0.0, 2.5, "甲一。"), S(2.6, 4.0, "乙。"), S(4.1, 7.0, "甲二。"), S(7.1, 9.0, "甲三。")]
        clips, dropped = plan_clips(sents, 9.5, spans=[[0.0, 2.55], [4.05, 9.5]])
        self.assertEqual([c["text"] for c in clips], ["甲二。甲三。"])  # 甲一 alone is under 3 s, and is not joined across 乙
        self.assertEqual(dropped, {"short": 1, "long": 0, "other_speaker": 1})

    def test_a_short_file_without_recognised_speech_is_one_clip(self):
        clips, _ = plan_clips([], 6.0)
        self.assertEqual(clips, [{"start": 0.0, "end": 6.0, "text": ""}])
        self.assertEqual(plan_clips([], 30.0)[0], [])


class ChooseTest(unittest.TestCase):
    """Which stretches of a long upload are cleaned (addvoice.choose)."""

    def cands(self, n, over=None):
        cs = [{"quality": 2.0 + 0.01 * i, "own_sim": 0.9, "rate_level": "normal", "f0_level": "normal"} for i in range(n)]
        for i, fields in (over or {}).items():
            cs[i].update(fields)
        return cs

    def test_few_stretches_are_all_kept(self):
        self.assertEqual(addvoice.choose(self.cands(5), 8), [0, 1, 2, 3, 4])

    def test_the_best_recorded_are_kept_in_the_order_of_the_recording(self):
        cs = self.cands(20, {3: {"quality": 4.0}, 11: {"quality": 3.9}})
        self.assertEqual(addvoice.choose(cs, 4), [3, 11, 18, 19])

    def test_every_pace_and_pitch_cell_keeps_its_best(self):
        cs = self.cands(20, {0: {"rate_level": "low"}, 1: {"rate_level": "low"}, 2: {"f0_level": "high"}})
        kept = addvoice.choose(cs, 4)  # in turns from the three cells: 1 (slow), 2 (high), then the two best of the rest
        self.assertEqual(kept, [1, 2, 18, 19])

    def test_the_least_typical_fifth_is_not_chosen_from(self):
        cs = self.cands(20, {19: {"own_sim": 0.5}, 18: {"own_sim": 0.6}, 17: {"own_sim": 0.7}, 16: {"own_sim": 0.75}})
        self.assertEqual(addvoice.choose(cs, 4), [12, 13, 14, 15])  # 16-19 score best but sound least like the voice (applause, another speaker)
        self.assertEqual(addvoice.choose(cs, 18), list(range(2, 20)))  # unless too few would be left: then the best of all


class StudioVoicesTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1", f0=120.0, rate=5.0, loud=-22.0)], "阿明": [clip("m1")]})

    def refs(self, n, **extra):
        return [clip(f"custom_{k}", **extra) for k in range(n)]

    def test_clips_are_added_and_seen_by_another_bank_object(self):
        a, b = VoiceBank(), VoiceBank()
        a.add_custom_clips("老周", self.refs(2))
        b.add_custom_voice("小李", self._wav("one.wav", 5.0), "一句话。")
        b.load_bank()  # both writers re-read the file: neither voice is lost
        self.assertEqual(sorted(b.custom_voices), ["小李", "老周"])
        self.assertTrue(all(r["custom"] for r in b.bank["老周"]))
        a.add_custom_clips("老周", [clip("custom_1", text="new")])
        self.assertEqual([r["text"] for r in a.bank["老周"]], ["text of custom_0", "new"])  # same id: replaced

    def test_clips_added_to_a_voice_of_the_audiobook_join_its_own(self):
        b = VoiceBank()
        own = [r["id"] for r in b.bank["阿明"]]
        b.add_custom_clips("阿明", self.refs(1))
        self.assertEqual([r["id"] for r in VoiceBank().bank["阿明"]], own + ["custom_0"])

    def test_pick_ref_uses_the_measured_fields_of_uploaded_clips(self):
        vb = VoiceBank()
        vb.add_custom_clips("老周", [clip("custom_a", own_sim=0.95, quality=2.0), clip("custom_b", own_sim=0.93, quality=3.5),
                                     clip("custom_c", own_sim=0.80, quality=4.0)])
        self.assertEqual(vb.pick_ref("老周")["id"], "custom_b")  # cleanest among the typical ones

    def test_remove_deletes_the_voice_its_card_and_its_files_only(self):
        vb = VoiceBank()
        mine = os.path.join(vb.voice_dir("老周"), "custom_a.wav")
        os.makedirs(os.path.dirname(mine))
        sf.write(mine, np.zeros(1000), 16000)
        outside = self._wav("keep.wav", 1.0)
        vb.add_custom_clips("老周", [clip("custom_a", audio=mine), clip("custom_b", audio=outside)], card={"profile": {}, "sound": {}})
        self.assertTrue(vb.remove_custom_voice("老周"))
        self.assertNotIn("老周", vb.bank)
        self.assertFalse(os.path.exists(mine) or os.path.exists(os.path.dirname(mine)))
        self.assertTrue(os.path.exists(outside))  # not made by the studio: left alone
        self.assertEqual(json.loads(Path(vb.custom_cards).read_text()), {})
        self.assertFalse(vb.remove_custom_voice("阿明"))

    def test_casting_sees_the_cards_of_uploaded_voices(self):
        vb = VoiceBank()
        vb.add_custom_clips("老周", self.refs(1), card={"profile": {"gender": "男"}, "sound": {"clips": 1}})
        self.write_json("clone/bank/voice_cards.json", {"阿明": {"profile": {"gender": "男"}, "sound": {}}, "gone": {"profile": {}, "sound": {}}})
        lines = [{"label": "老王", "voice": "NARRATOR", "text": "“走吧。”"}]
        seen = {}

        def fake_cast(lines_, cards, known, log=None, only=None):
            seen.update(cards)
            return {"老王": {"voice": "老周", "reason": "r", "note": ""}}

        with mock.patch.object(script.casting, "cast", fake_cast):
            info, unknown = script.cast_unknown(lines, vb.bank, [os.path.join(self.ws, "clone/bank/voice_cards.json"), vb.custom_cards],
                                                os.path.join(vb.custom, "cast_map.json"))
        self.assertEqual(sorted(seen), ["老周", "阿明"])  # a card without a bank voice is not offered
        self.assertEqual((info["老王"]["voice"], lines[0]["voice"], unknown), ("老周", "老周", []))

    def test_recordings_are_brought_to_one_loudness(self):
        tone = lambda amp, secs=2.0: (amp * np.sin(np.arange(int(secs * 32000)) * 0.05)).astype(np.float32)
        quiet = np.concatenate([tone(0.01), np.zeros(32000, dtype=np.float32), tone(0.02)])  # a quiet recording with a pause
        files = {"quiet.wav": quiet, "loud.wav": tone(0.9), "normal.wav": tone(0.1414), "silent.wav": np.zeros(32000, dtype=np.float32)}
        paths = []
        for name, y in files.items():
            paths.append(os.path.join(self.ws, name))
            sf.write(paths[-1], y, 32000, subtype="FLOAT")
        gains = addvoice.level(paths)
        speech = lambda y: 20 * np.log10(np.sqrt(np.mean(np.square(y[np.abs(y) > 1e-6]))))
        after = [sf.read(p, dtype="float32")[0] for p in paths]
        self.assertAlmostEqual(speech(after[0]), -20.0, delta=0.5)  # raised by about 19 dB; the pause does not count
        self.assertAlmostEqual(gains[0], 19.0, delta=1.0)
        self.assertAlmostEqual(after[0][64000 + 32000:].max() / after[0][:64000].max(), 2.0, delta=0.05)  # its soft and loud parts keep their relation
        self.assertAlmostEqual(speech(after[1]), -20.0, delta=0.5)  # a loud one comes down
        self.assertEqual(gains[2:], [0.0, 0.0])  # already there; and silence is left alone
        self.assertTrue(np.array_equal(after[2], files["normal.wav"]))
        spiky = tone(0.005)
        spiky[100] = 0.5  # one loud click: the gain stops where the click would clip
        sf.write(paths[0], spiky, 32000, subtype="FLOAT")
        addvoice.level(paths[:1])
        self.assertLessEqual(np.abs(sf.read(paths[0], dtype="float32")[0]).max(), 10 ** (-1 / 20) + 1e-4)

    def test_music_removal_keeps_its_result_whatever_the_inputs_format(self):
        import soundfile as sf

        from kakapo.services import steps

        calls, told = [], []

        def run(step, items, options=None, plugin_=None, **kw):  # the music-removal step's worker: a quiet voice per item
            calls.append([it["key"] for it in items])
            for it in items:
                sf.write(it["out"]["speech"], [[0.0, 0.0]] * 4410, 44100, subtype="PCM_24")
            return [{"ok": True, "key": it["key"]} for it in items]

        work = os.path.join(self.ws, "work")
        os.makedirs(work)
        inputs = []
        for name in ("take.wav", "talk.mp3"):  # a .wav input used to be deleted together with its cleaned copy
            inputs.append(os.path.join(self.ws, name))
            sf.write(inputs[-1], [0.0] * 1600, 16000, format="WAV")
        with mock.patch.object(steps, "run", run):
            out = addvoice.decode(inputs, work, clean=True, progress=lambda k, n: told.append((k, n)))
        self.assertEqual((calls, [os.path.basename(o) for o in out]), ([["in_0"], ["in_1"]], ["src_0.wav", "src_1.wav"]))
        self.assertTrue(all(os.path.isfile(o) for o in out))
        self.assertEqual(sorted(os.listdir(work)), ["clean", "src_0.wav", "src_1.wav"])  # the copies are gone, the results stay
        self.assertEqual(told, [(1, 2), (2, 2)])  # the studio is told after every file

    def test_a_failed_music_removal_says_why(self):
        from kakapo.runtime import protocol
        from kakapo.services import steps

        a = os.path.join(self.ws, "a.wav")
        sf.write(a, [0.0] * 1600, 16000)
        with mock.patch.object(steps, "run", side_effect=protocol.Failed("out of memory")), \
                self.assertRaisesRegex(RuntimeError, "(?s)music removal failed: .*out of memory"):
            addvoice.remove_music([a], os.path.join(self.ws, "clean"))

    def test_voice_card_describes_the_sound_next_to_the_narration(self):
        refs = [clip("a", f0=180.0, rate=4.0, loud=-19.0), clip("b", f0=180.0, rate=6.0, loud=-21.0)]
        card = addvoice.voice_card(refs, VoiceBank().bank, "女", "青年", "  年轻的医生 ")
        self.assertEqual(card["sound"], {"moods": {"neutral": 2}, "clips": 2, "pitch_vs_narration": 1.5, "rate_vs_narration": 1.0,
                                         "loudness_vs_narration_db": 2.0})
        self.assertEqual((card["profile"]["gender"], card["profile"]["age"], card["profile"]["summary"]), ("女", "青年", "年轻的医生"))
        from kakapo.casting.cast import sound

        self.assertEqual(sound({"clips": 3}), "参考片段3条")

    def _wav(self, name, secs, sr=16000):
        path = os.path.join(self.ws, name)
        sf.write(path, 0.1 * np.sin(np.arange(int(secs * sr)) * 0.05), sr)
        return path


class FakeScorer:
    """The scorer's interface: CAM++ embedding of a file, UTMOS of 16 kHz audio."""

    def __init__(self, asr=False):
        self.asr = None

    def emb(self, path):
        v = np.array([1.0, len(path) % 3, 0.5])
        return v / np.linalg.norm(v)

    def utmos(self, y):
        return 3.25

    def emotions(self, path):
        return {"angry": 0.0, "disgusted": 0.0, "fearful": 0.0, "happy": 0.0, "neutral": 0.9, "sad": 0.1, "surprised": 0.0}


class RelabelTest(WorkspaceCase):
    def test_a_recorded_voice_gets_its_moods_and_keeps_its_clips(self):
        bank = VoiceBank()
        refs = [clip(f"custom_{k}", audio=f"custom/clips/custom_{k}.wav") for k in range(3)]
        for r in refs:
            os.makedirs(os.path.dirname(os.path.join(bank.root, r["audio"])), exist_ok=True)
            sf.write(os.path.join(bank.root, r["audio"]), np.zeros(1600), 16000)
        bank.add_custom_clips("老周", refs)
        self.assertEqual(addvoice.relabel("老周", bank, FakeScorer()), {"neutral": 3})
        saved = VoiceBank().custom_voices["老周"]
        self.assertEqual([r["id"] for r in saved], ["custom_0", "custom_1", "custom_2"])
        self.assertTrue(all(r["emotion_scores"]["neutral"] == 0.9 for r in saved))

    def test_a_voice_without_recorded_clips_is_refused(self):
        with self.assertRaises(ValueError):
            addvoice.relabel("nobody", VoiceBank(), FakeScorer())


class LevelVoicesTest(WorkspaceCase):
    """Recorded voices brought to one loudness: one gain per voice, so voices match and a voice's clips keep their differences."""

    def write(self, bank, voice, amps, folder=None):
        tone = lambda amp: np.concatenate([(amp * np.sin(np.arange(32000) * 0.05)), np.zeros(16000)]).astype(np.float32)
        refs = []
        for k, a in enumerate(amps):
            f = os.path.join(folder or os.path.join(bank.custom, "clips"), f"{voice}_{k}.wav")
            os.makedirs(os.path.dirname(f), exist_ok=True)
            sf.write(f, tone(a), 32000, subtype="FLOAT")
            refs.append(clip(f"{voice}_{k}", audio=os.path.relpath(f, bank.root), loud=round(20 * np.log10(a / np.sqrt(2)), 1)))
        bank.add_custom_clips(voice, refs)
        return refs

    def test_each_voice_gets_one_gain(self):
        bank = VoiceBank()
        self.write(bank, "老周", [0.01, 0.02, 0.04])  # a quiet voice with soft and loud clips
        self.write(bank, "阿明", [0.5, 0.5])  # a loud one
        self.write(bank, "旁白", [0.01], folder=os.path.join(bank.root, "elsewhere"))  # an audiobook file: not the studio's to change
        os.makedirs(bank.cache, exist_ok=True)
        open(os.path.join(bank.cache, "dr_abc.wav"), "w").close()
        bank.remember("dr_abc", VoiceBank().custom_voices["老周"][0]["audio"])
        gains = addvoice.level_voices(bank)
        self.assertNotIn("旁白", gains)
        self.assertAlmostEqual(gains["老周"], -20 - 20 * np.log10(0.02 / np.sqrt(2)), delta=0.2)  # its middle clip to -20 dB
        saved = VoiceBank().custom_voices
        level = lambda r: addvoice.speech_db(*sf.read(os.path.join(bank.root, r["audio"]), dtype="float32"))
        self.assertAlmostEqual(level(saved["老周"][1]), -20.0, delta=0.3)
        self.assertAlmostEqual(level(saved["阿明"][0]), -20.0, delta=0.3)
        self.assertAlmostEqual(level(saved["老周"][2]) - level(saved["老周"][0]), 20 * np.log10(4), delta=0.2)  # soft stays soft
        self.assertAlmostEqual(saved["老周"][0]["loud"] - saved["老周"][0]["level_db"], -43.0, delta=0.1)  # the measured loudness moves too
        self.assertFalse(os.path.exists(os.path.join(bank.cache, "dr_abc.wav")))  # a line made from the old clip is made again
        self.assertAlmostEqual(level(saved["旁白"][0]), 20 * np.log10(0.01 / np.sqrt(2)), delta=0.3)
        self.assertEqual(addvoice.level_voices(VoiceBank()), {"老周": 0.0, "阿明": 0.0})  # a second time changes nothing


class LabelMoodsTest(unittest.TestCase):
    """A recorded voice's moods: the mood model's scores for every clip, and moods relative to the voice once it has enough."""

    class Scorer:
        def __init__(self, sad=()):
            self.sad, self.asked = set(sad), []

        def emotions(self, path):
            self.asked.append(os.path.basename(path))
            sad = os.path.basename(path) in self.sad
            # a voice whose usual delivery the model hears as "angry", as it heard the audiobook's narrator
            return {"angry": 0.2 if sad else 0.7, "disgusted": 0.0, "fearful": 0.0, "happy": 0.0, "neutral": 0.25,
                    "sad": 0.75 if sad else 0.05, "surprised": 0.0}

    def refs(self, n):
        return [{"id": f"c{k}", "audio": f"c{k}.wav"} for k in range(n)]

    def test_enough_clips_get_moods_relative_to_the_voice(self):
        refs = addvoice.label_moods(self.refs(25), "/ws", self.Scorer(sad={"c3.wav"}))
        self.assertEqual([r["id"] for r in refs if r["emotion"] != "neutral"], ["c3"])
        self.assertEqual(refs[3]["emotion"], "sad")
        self.assertEqual((refs[0]["emotion_abs"], refs[0]["emotion"]), ("angry", "neutral"))  # its usual delivery is not a mood

    def test_few_clips_keep_their_scores_and_stay_neutral(self):
        refs = addvoice.label_moods(self.refs(5), "/ws", self.Scorer(sad={"c3.wav"}))
        self.assertEqual({r["emotion"] for r in refs}, {"neutral"})
        self.assertEqual(refs[3]["emotion_abs"], "sad")  # kept for when the voice has enough clips

    def test_scores_of_the_earlier_model_are_made_again(self):
        old = [{"id": "c0", "audio": "c0.wav", "emotion_scores": {"angry": 0.9}, "emotion_abs": "angry"},  # emotion2vec+, before 2026-12-02
               {"id": "c1", "audio": "c1.wav", "emotion_scores": {"neutral": 0.9}, "emotion_model": "meralion-ser-v1"}]
        scorer = self.Scorer()
        refs = addvoice.label_moods(old, "/ws", scorer)
        self.assertEqual(scorer.asked, ["c0.wav"])
        self.assertEqual([r["emotion_model"] for r in refs], ["meralion-ser-v1"] * 2)

    def test_clips_are_scored_once(self):
        scorer = self.Scorer()
        refs = addvoice.label_moods(self.refs(3), "/ws", scorer)
        refs = addvoice.label_moods(refs + self.refs(4)[3:], "/ws", scorer)
        self.assertEqual(scorer.asked, ["c0.wav", "c1.wav", "c2.wav", "c3.wav"])


@unittest.skipUnless(shutil.which("ffmpeg") and HAVE_AUDIO_LIBS, "needs ffmpeg, torch, torchaudio and librosa")
class BuildVoiceTest(WorkspaceCase):
    """build_voice from file to saved clips: real decoding, cutting and measuring; stand-ins for recognition and the scorer."""

    def setUp(self):
        super().setUp()
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1", f0=200.0, rate=5.0, loud=-20.0)]})
        self.src = os.path.join(self.ws, "rec.m4a")
        t = np.arange(20 * 44100) / 44100
        y = 0.2 * np.sin(2 * np.pi * 150 * t) * (np.sin(2 * np.pi * 0.25 * t) > -0.9)  # a 150 Hz tone with short gaps
        wav = os.path.join(self.ws, "rec.wav")
        sf.write(wav, np.stack([y, y], 1), 44100)
        os.system(f"ffmpeg -hide_banner -loglevel error -y -i {wav} {self.src}")
        self.sents = [[S(0.5, 3.5, "第一句话。"), S(3.7, 7.0, "第二句话。"), S(7.4, 15.5, "很长的第三句话，没有停顿。"), S(17.5, 18.5, "短。")]]

    def build(self, name="老周", **kw):
        with mock.patch.object(addvoice, "recognise", lambda wavs: self.sents * len(wavs)), \
                mock.patch("kakapo.speech_models.Scorer", FakeScorer):
            return addvoice.build_voice(name, [self.src], **kw)

    def test_clips_are_cut_measured_and_saved(self):
        r = self.build(gender="男", age="老年", about="退休的老船长")
        self.assertEqual((r["clips"], r["total"], r["dropped"], r["card"]), (2, 2, {"short": 1, "long": 0, "other_speaker": 0}, True))
        vb = VoiceBank()
        refs = vb.bank["老周"]
        self.assertEqual([r["text"] for r in refs], ["第一句话。第二句话。", "很长的第三句话，没有停顿。"])
        for ref in refs:
            info = sf.info(os.path.join(vb.root, ref["audio"]))
            self.assertEqual((info.samplerate, info.channels), (32000, 1))
            self.assertAlmostEqual(info.duration, ref["dur"], delta=0.01)
            self.assertFalse(os.path.isabs(ref["audio"]))  # kept relative to the workspace
            self.assertTrue(os.path.join(vb.root, ref["audio"]).startswith(vb.voice_dir("老周")))
            self.assertEqual((ref["quality"], ref["rate_level"], ref["emotion"], ref["emotion_abs"]), (3.25, "normal", "neutral", "neutral"))
            self.assertAlmostEqual(ref["f0"], 150, delta=8)
        self.assertEqual(json.loads(Path(vb.custom_cards).read_text())["老周"]["profile"]["identity"], "退休的老船长")
        self.assertFalse([d for d in os.listdir(vb.custom) if d.startswith("addvoice_")])  # the work folder is gone
        again = self.build()  # the same recording again: same clips, nothing doubled, the card kept
        self.assertEqual((again["clips"], again["total"], again["card"]), (2, 2, False))
        self.assertIn("老周", json.loads(Path(vb.custom_cards).read_text()))

    def test_clean_goes_through_the_music_removal_step(self):
        gain = self.build()["gain_db"]
        plain = [r["loud"] for r in VoiceBank().bank["老周"]]
        with self.music_removed():
            cleaned = self.build(clean=True)  # same recording: the clips are replaced by the cleaned ones
        self.assertIsNone(cleaned["chosen"])  # a short upload is cleaned whole
        clean = [r["loud"] for r in VoiceBank().bank["老周"]]
        self.assertEqual(len(clean), len(plain))
        self.assertAlmostEqual(cleaned["gain_db"][0] - gain[0], 6.0, delta=0.3)  # the stand-in halves the signal, and levelling makes up for it
        for a, b in zip(plain, clean):
            self.assertAlmostEqual(b, a, delta=0.3)  # so both ways end at the same loudness

    def music_removed(self):
        """remove_music stood in for (tests/test_separate_step.py has the real one, through the step): each file decoded
        by ffmpeg to 32 kHz mono, as the plain decode does, and halved, so a test can tell the output came through here."""
        def remove_music(inputs, out_dir, progress=None):
            os.makedirs(out_dir, exist_ok=True)
            done = []
            for k, f in enumerate(inputs):
                out = os.path.join(out_dir, os.path.splitext(os.path.basename(f))[0] + ".wav")
                addvoice.ffmpeg("-i", f, "-ac", "1", "-ar", "32000", out)
                y, sr = sf.read(out)
                sf.write(out, 0.5 * y, sr)
                done.append(out)
                if progress:
                    progress(k + 1, len(inputs))
            return done

        return mock.patch.object(addvoice, "remove_music", remove_music)

    def test_of_a_long_upload_only_the_best_recorded_stretches_are_cleaned(self):
        # six stretches of 7 s, 3 s apart, in three pairs of pace and pitch (slow and low, usual, fast and high); the
        # louder of a pair is the one the stand-in scores better
        sr, amps, hz, chars = 44100, [0.02, 0.2, 0.05, 0.3, 0.1, 0.25], [110, 110, 150, 150, 200, 200], [8, 8, 16, 16, 24, 24]
        t = np.arange(60 * sr) / sr
        on = [(t >= 10 * k + 1) & (t < 10 * k + 8) for k in range(6)]
        y = np.select(on, [a * np.sin(2 * np.pi * f * t) for a, f in zip(amps, hz)], 0.0)
        wav = os.path.join(self.ws, "long.wav")
        sf.write(wav, y, sr)
        self.src = os.path.join(self.ws, "long.m4a")
        os.system(f"ffmpeg -hide_banner -loglevel error -y -i {wav} {self.src}")
        self.sents = [[S(10 * k + 1.0, 10 * k + 8.0, "话" * n + "。") for k, n in enumerate(chars)]]
        told = []

        class ByLevel(FakeScorer):
            def utmos(self, y):
                return round(1 + 10 * float(np.sqrt(np.mean(np.square(y)))), 3)

        with self.music_removed(), mock.patch.object(addvoice, "emit", lambda **m: told.append(m)), \
                mock.patch.object(addvoice, "recognise", lambda wavs: self.sents), mock.patch("kakapo.speech_models.Scorer", ByLevel):
            r = addvoice.build_voice("老周", [self.src], clean=True, clean_clips=3)  # 60 s is more than 3 clips amount to (30 s)
        chosen = r["chosen"]
        self.assertEqual((r["clips"], r["total"], chosen["clips"], chosen["of"], chosen["of_mins"]), (3, 3, 3, 6, 1.0))
        self.assertAlmostEqual(chosen["mins"], 0.35, delta=0.06)  # three clips of 7 s
        vb = VoiceBank()
        refs = vb.bank["老周"]
        self.assertEqual([round(ref["start"] / 10) for ref in refs], [1, 3, 5])  # the better one of every pair, in the order of the recording
        self.assertEqual([(ref["rate_level"], ref["f0_level"]) for ref in refs], [("normal", "normal")] * 3)  # (three clips: too few for levels of their own)
        self.assertEqual(len(os.listdir(vb.voice_dir("老周"))), 3)  # the other three never reach the voice
        for ref in refs:
            self.assertAlmostEqual(ref["dur"], 7.0, delta=0.4)
            self.assertAlmostEqual(sf.info(os.path.join(vb.root, ref["audio"])).duration, ref["dur"], delta=0.01)
            self.assertAlmostEqual(ref["loud"], -20.0, delta=3.5)  # one gain for the file, from its cleaned clips
            self.assertIn("raw_quality", ref)
        loud = [ref["loud"] for ref in refs]
        self.assertTrue(loud[0] < loud[2] < loud[1], loud)  # the recording's own loud and soft passages keep their relation
        stages = [m["stage"] for m in told if "stage" in m]
        self.assertEqual([s for i, s in enumerate(stages) if s not in stages[:i]], ["decode", "recognise", "cut", "choose", "remove music", "measure"])
        self.assertIn("clip 3 of 3", [m.get("msg") for m in told])  # progress during the long step
        self.assertEqual([m["frac"] for m in told if "frac" in m], sorted(m["frac"] for m in told if "frac" in m))
        self.assertEqual(set(told[-1]["stages"]), {"decode", "level", "recognise", "cut", "choose", "remove music", "measure"})
        self.assertFalse([d for d in os.listdir(vb.custom) if d.startswith("addvoice_")])
        with self.music_removed(), mock.patch.object(addvoice, "recognise", lambda wavs: self.sents), mock.patch("kakapo.speech_models.Scorer", ByLevel):
            whole = addvoice.build_voice("老李", [self.src], clean=True, clean_clips=0)  # 0: the whole recording is cleaned, every clip kept
        self.assertEqual((whole["clips"], whole["chosen"]), (6, None))

    def test_nothing_usable_is_an_error_and_leaves_no_voice(self):
        self.sents = [[S(0.5, 2.0), S(5.0, 6.5)]]
        with self.assertRaises(ValueError):
            self.build()
        self.assertNotIn("老周", VoiceBank().bank)

    def test_clips_can_be_added_to_the_narrator_of_the_audiobook(self):
        own = len(VoiceBank().bank["NARRATOR"])
        r = self.build(name="NARRATOR", gender="男")
        self.assertEqual((r["clips"], r["card"], len(VoiceBank().bank["NARRATOR"])), (2, False, own + 2))  # its own card is kept


if __name__ == "__main__":
    unittest.main()


class PortablePathTest(unittest.TestCase):
    def test_clip_paths_are_kept_relative_and_found_again_after_a_move(self):
        import tempfile

        from kakapo.tts.base import portable

        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "studio/custom/voices/Ada"))
            open(os.path.join(root, "studio/custom/voices/Ada/c1.wav"), "w").close()
            self.assertEqual(portable(os.path.join(root, "studio/custom/voices/Ada/c1.wav"), root), "studio/custom/voices/Ada/c1.wav")
            self.assertEqual(portable("/old/workspace/studio/custom/voices/Ada/c1.wav", root), "studio/custom/voices/Ada/c1.wav")
            self.assertEqual(portable("/old/workspace/studio/custom/voices/Ben/c2.wav", root), "/old/workspace/studio/custom/voices/Ben/c2.wav")
            self.assertEqual(portable("studio/x.wav", root), "studio/x.wav")
