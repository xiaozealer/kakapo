"""Building a bank from an audiobook and finding the speakers of a recording: the orchestration, without any model."""
import json
import os
import shutil
import unittest

from kakapo import config
from kakapo.pipeline import buildbank, speakers
from kakapo.tts import banks, lexicon
from kakapo.tts.base import VoiceBank
from tests.helpers import WorkspaceCase

HAVE_FFMPEG = shutil.which("ffmpeg") is not None


class OwnSpansTest(unittest.TestCase):
    def test_only_speech_without_anyone_else_counts(self):
        turns = [(0.0, 4.0, "a"), (3.0, 6.0, "b"), (6.5, 9.0, "a"), (9.3, 10.0, "a"), (20.0, 20.3, "b")]
        got = speakers.own_spans(turns, margin=0.15, bridge=1.0, min_len=0.5)
        # a: its first turn ends where b starts (minus the margin); its two later turns are one stretch across its own pause
        self.assertEqual(got["a"], [[0.0, 2.85], [6.5, 10.0]])
        self.assertEqual(got["b"], [[4.15, 6.0]])  # the 0.3 s turn is too short to keep
        self.assertEqual(speakers.own_spans([(0.0, 5.0, "a"), (1.0, 2.0, "b")], margin=0.0, min_len=0.5)["a"], [[0.0, 1.0], [2.0, 5.0]])
        self.assertEqual(speakers.own_spans([]), {})

    def test_the_sample_is_the_longest_stretch_cut_to_length(self):
        self.assertEqual(speakers.sample_span([[0.0, 2.0], [10.0, 30.0], [40.0, 41.0]], max_s=8.0), [10.0, 18.0])
        self.assertEqual(speakers.sample_span([[5.0, 7.5]]), [5.0, 7.5])

    @unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
    def test_recordings_are_joined_and_speakers_listed_by_speech(self):
        import tempfile

        import numpy as np
        import soundfile as sf

        with tempfile.TemporaryDirectory() as tmp:
            files = []
            for k, secs in enumerate((20, 15)):
                files.append(os.path.join(tmp, f"part{k}.wav"))
                sf.write(files[-1], 0.1 * np.sin(np.arange(secs * 16000) * 0.05), 16000)
            heard = []

            def diarizer(wav, n):
                heard.append((sf.info(wav).samplerate, round(sf.info(wav).duration), n))
                return [(0.0, 12.0, "x"), (12.5, 20.0, "y"), (21.0, 36.0, "x"), (30.0, 33.0, "z")]

            out = os.path.join(tmp, "out")
            r = speakers.find(files, out, speakers=3, min_s=5.0, diarizer=diarizer)
            self.assertEqual(heard, [(16000, 36, 3)])  # one recording: 20 s + 1 s of silence + 15 s
            self.assertEqual(([s["id"] for s in r["speakers"]], [s["seconds"] for s in r["speakers"]], r["heard"]), (["S01", "S02"], [23.7, 7.5], 3))
            self.assertEqual((sf.info(r["audio"]).samplerate, round(sf.info(r["audio"]).duration)), (44100, 36))
            self.assertEqual(round(sf.info(r["speakers"][0]["sample"]).duration), 8)  # a sample of at most 8 s
            self.assertFalse(os.path.exists(os.path.join(out, "conversation_16k.wav")))
            with open(os.path.join(out, "speakers.json")) as f:
                self.assertEqual([s["spans"] for s in json.load(f)["speakers"]], [[[0.0, 12.0], [21.0, 29.85], [33.15, 36.0]], [[12.5, 20.0]]])
            with self.assertRaises(ValueError):
                speakers.find([os.path.join(tmp, "missing.wav")], out)
            # a speaker beyond a given count (labelled OTHER by the diarizer) is kept clear of but never listed
            r = speakers.find(files, out, min_s=5.0, diarizer=lambda wav, n: [(0.0, 12.0, "x"), (12.5, 20.0, "OTHER"), (21.0, 36.0, "x")])
            self.assertEqual(([s["id"] for s in r["speakers"]], r["speakers"][0]["spans"][0]), (["S01"], [0.0, 12.0]))


class BuildBankTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        os.environ.pop("KAKAPO_BANK", None)
        self.files = []
        for name in ("第10集.mp3", "第2集.mp3"):
            self.files.append(os.path.join(self.ws, name))
            with open(self.files[-1], "wb") as f:
                f.write(name.encode())
        self.ran = []

    def runner(self, fail=()):
        """Stands in for the steps: remembers each command; the bank step writes the bank the real one would."""
        def run(cmd, env, on_line):
            step, ws = cmd[3], env["KAKAPO_WORKSPACE"]
            self.ran.append(step)
            self.assertEqual(cmd[1:3], ["-m", "kakapo.cli"])
            self.assertNotIn("KAKAPO_BANK", env)
            # the plugins' environments (the recogniser's, the music remover's) are this workspace's, not the scratch one's
            self.assertEqual(env["KAKAPO_VOXCPM_PYTHON"], config.voxcpm_python())
            self.assertEqual(env["KAKAPO_SEPARATE_PYTHON"], config.separate_python())
            on_line(f"{step} working")
            if step in fail:
                on_line(f"{step} broke")
                return 1
            if step == "ingest":
                self.ingested = [os.path.basename(f) for f in cmd[6:]], [os.path.basename(os.path.realpath(f)) for f in cmd[6:]]
            if step == "bank":
                clip = os.path.join(ws, "work/sel/clean/c1.wav")
                os.makedirs(os.path.dirname(clip), exist_ok=True)
                with open(clip, "wb") as f:
                    f.write(b"RIFFclip")
                for rel, obj in (("clone/bank/bank.json", {"NARRATOR": [{"id": "c1", "audio": clip, "text": "一句。", "dur": 6.0}], "空": []}),
                                 ("clone/bank/voice_cards.json", {"NARRATOR": {"profile": {}, "sound": {}, "reserved": True}, "空": {}}),
                                 ("studio/lexicon.json", {"entries": [{"written": "Alice", "spoken": "爱丽丝"}]}),
                                 ("outputs/asr_tags_merge.json", {"alias_to_canonical": {"小明": "王小明"}})):
                    os.makedirs(os.path.dirname(os.path.join(ws, rel)), exist_ok=True)
                    with open(os.path.join(ws, rel), "w") as f:
                        json.dump(obj, f, ensure_ascii=False)
            return 0
        return run

    def test_every_step_runs_in_a_scratch_workspace_and_the_result_is_a_bank(self):
        unloaded = []
        r = buildbank.build("新书", self.files, runner=self.runner(), unload_llm=lambda: unloaded.append(1), log=lambda m: None)
        self.assertEqual(self.ran, ["ingest", "tag", "voices", "separate", "bank", "moods", "quality", "delivery", "lexicon", "cards"])
        self.assertEqual(self.ingested, (["001.mp3", "002.mp3"], ["第2集.mp3", "第10集.mp3"]))  # numbered in the order a person would read them
        self.assertEqual((r["bank"], r["voices"], r["clips"], r["warnings"], unloaded), ("新书", 1, 1, [], [1]))  # the LLM is freed after the cast step
        self.assertFalse(os.path.exists(buildbank.scratch(self.ws, "新书")))
        self.assertFalse(os.path.exists(os.path.join(self.ws, "clone")))  # the workspace's own audiobook files are not touched
        vb = VoiceBank(bank="新书")
        self.assertEqual((list(vb.bank), vb.narrator(), vb.aliases(), vb.meta["audiobook"]), (["NARRATOR"], "NARRATOR", {"小明": "王小明"}, False))
        self.assertTrue(vb.bank["NARRATOR"][0]["audio"].startswith("studio/banks/新书/voices/NARRATOR/"))
        self.assertEqual(lexicon.spoken("Alice来了", vb.lexicon_path), "爱丽丝来了")
        self.assertEqual(lexicon.spoken("Alice来了", VoiceBank(bank="default").lexicon_path), "Alice来了")  # another bank's names do not apply
        with self.assertRaises(ValueError):
            buildbank.build("新书", self.files, runner=self.runner())  # the name is taken

    def test_a_failed_build_continues_where_it_stopped(self):
        with self.assertRaisesRegex(RuntimeError, "removing background music: separate stopped with exit code 1: .*separate broke"):
            buildbank.build("书", self.files, runner=self.runner(fail={"separate"}), unload_llm=lambda: None, log=lambda m: None)
        self.assertEqual((self.ran, banks.names(self.ws)), (["ingest", "tag", "voices", "separate"], ["default"]))
        self.ran.clear()
        with self.assertRaises(ValueError):  # other recordings under the same name would mix two books
            buildbank.build("书", self.files[:1], runner=self.runner())
        r = buildbank.build("书", [], runner=self.runner(fail={"lexicon", "cards"}), unload_llm=lambda: None, log=lambda m: None)
        self.assertEqual(self.ran, ["separate", "bank", "moods", "quality", "delivery", "lexicon", "cards"])  # finished steps are not repeated
        self.assertEqual((r["voices"], len(r["warnings"]), r["warnings"][0].startswith("how names are said: lexicon stopped")), (1, 2, True))

    def test_a_step_that_said_why_it_stopped_fails_with_its_sentence(self):
        """A step's own "error: ..." line (a job no plugin can make here) is the failure's text, so the page can
        translate the sentence inside it; not the last lines around it."""
        said = "Recognising speech needs Qwen3-ASR, which is not set up here: set it up under Models."

        def run(cmd, env, on_line):
            on_line("starting")
            on_line("error: " + said)
            on_line("a line after it")
            return 1
        with self.assertRaises(RuntimeError) as cm:
            buildbank.build("书", self.files, runner=run, unload_llm=lambda: None, log=lambda m: None)
        self.assertEqual(str(cm.exception), "speech recognition: ingest stopped with exit code 1: " + said)
        with self.assertRaises(ValueError):
            buildbank.build("别的书", [], runner=self.runner())  # nothing to continue
        with self.assertRaises(ValueError):
            buildbank.build("a/b", self.files, runner=self.runner())
        with self.assertRaises(ValueError):
            buildbank.build("c", [os.path.join(self.ws, "missing.mp3")], runner=self.runner())

    def test_recordings_without_a_usable_voice_make_no_bank(self):
        def run(cmd, env, on_line):
            if cmd[3] == "bank":
                os.makedirs(os.path.join(env["KAKAPO_WORKSPACE"], "clone/bank"))
                with open(os.path.join(env["KAKAPO_WORKSPACE"], "clone/bank/bank.json"), "w") as f:
                    json.dump({}, f)
            return 0

        with self.assertRaisesRegex(ValueError, "no voice was found"):
            buildbank.build("空书", self.files, runner=run, unload_llm=lambda: None, log=lambda m: None)
        self.assertEqual(banks.names(self.ws), ["default"])
        self.assertTrue(os.path.exists(buildbank.scratch(self.ws, "空书")))  # kept, so the transcripts can be looked at


if __name__ == "__main__":
    unittest.main()
