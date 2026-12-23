"""`kakapo speak` end to end with a fake LLM and the speech plugins' model-free stand-ins: text file in, MP3 and line
files out."""
import json
import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

from kakapo import llm
from kakapo.tools import speak
from tests.helpers import WorkspaceCase, clip, speech_engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "kakapo" / "plugins" / "fishaudio.drama3"))
import drama3_text  # noqa: E402  (the Drama 3 plugin's own text rules)

TEXT = "夜里很冷，他推开门。“今天真冷啊，你怎么才来？”阿明问。门外的人说：“路上耽搁了，快走吧！”两个人一起走进了雪里。"


def fake_ask(prompt, schema, max_tokens=0):
    props = schema["properties"]
    if "ranking" in props:
        return {"ranking": ["阿明"], "why": "the only voice"}
    if "gender" in props:
        return {"gender": "男", "age": "青年", "identity": "路人", "personality": ["急"], "speech": "快", "summary": "门外的人"}
    if "choice" in props:
        return {"choice": 1, "why": "closest"}
    if "situation" in props:  # the director in words (Drama 3, VoxCPM2)
        return {"situation": "雪夜", **{n: {"words": "焦急，语速稍快", "sound": "sigh"} for n in props if n != "situation"}}
    first = next(iter(props.values()))["properties"]
    if "speaker" in first:  # the split: line 1 is 阿明's quote, line 3 the stranger's
        ids = sorted(props, key=int)
        return {i: {"speaker": "C1" if k == 0 else "O", "name": "阿明" if k == 0 else "门外的人", "mood": "neutral"} for k, i in enumerate(ids)}
    return {n: {"mood": "neutral", "rate": "high", "f0": "normal", "loud": "normal", "why": "hurry"} for n in props}  # director sheets


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class SpeakTest(WorkspaceCase):
    def test_text_file_becomes_audio_with_cast_and_direction(self):
        lvl = dict(rate_level="normal", f0_level="normal", loud_level="normal", ctx_before=["旁白：前文。"])
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1", **lvl), clip("n2", **dict(lvl, rate_level="high"))], "阿明": [clip("m1", **lvl), clip("m2", **dict(lvl, rate_level="high"))]})
        self.write_json("clone/bank/voice_cards.json", {"NARRATOR": {"profile": {}, "sound": {}, "reserved": True},
                                                       "阿明": {"profile": {"gender": "男", "age": "青年", "identity": "学生", "personality": ["稳"], "speech": "平"},
                                                              "sound": {"pitch_vs_narration": 1.0, "rate_vs_narration": 1.0, "clips": 2}}})
        text = os.path.join(self.ws, "story.txt")
        with open(text, "w", encoding="utf-8") as f:
            f.write(TEXT)
        engine = lambda *a, **k: speech_engine(self, "2.0")  # delivery clips: IndexTTS
        unload = mock.Mock()
        with mock.patch.multiple(llm, ask=fake_ask, ensure=mock.Mock(), ready=lambda: True, unload=unload), \
                mock.patch("kakapo.tools.render_lines.make_engine", engine):
            speak.main([text, "--name", "story", "--passage", "3"])
        d = os.path.join(self.ws, "deliverables")
        with open(os.path.join(d, "story_lines.json")) as f:
            lines = json.load(f)
        self.assertEqual([l["label"] for l in lines], ["NARRATOR", "阿明", "NARRATOR", "门外的人", "NARRATOR"])
        self.assertEqual(lines[3]["voice"], "阿明")  # the stranger was cast to the only character voice
        with open(os.path.join(d, "story_director.json")) as f:
            sheets = json.load(f)
        self.assertEqual(set(sheets), {"1", "2", "3", "4", "5"})
        self.assertEqual(sheets["2"]["delivery_id"], "m2")  # the fast clip matches the "fast" sheet
        with open(os.path.join(d, "story_spoken_lines.json")) as f:
            spoken = json.load(f)
        self.assertEqual([s["delivery"] for s in spoken], ["n2", "m2", "n2", "m2", "n2"])
        self.assertTrue(all(os.path.exists(s["file"]) for s in spoken))
        self.assertGreater(os.path.getsize(os.path.join(d, "story.mp3")), 1000)
        unload.assert_called_once()  # the LLM is unloaded before the speech model is used
        with open(os.path.join(self.ws, "studio/custom/cast_map.json")) as f:
            self.assertEqual(json.load(f)["门外的人"]["voice"], "阿明")

        # a second run reuses the saved lines and direction: no LLM call at all
        with mock.patch.multiple(llm, ask=mock.Mock(side_effect=AssertionError("LLM used")), ensure=mock.Mock(), ready=lambda: False, unload=mock.Mock()), \
                mock.patch("kakapo.tools.render_lines.make_engine", engine):
            speak.main([text, "--name", "story"])

    def test_with_drama3_every_line_is_directed_in_words(self):
        """With a model directed in words, speak asks the director for words (only the sounds the model can make) and
        each line reaches the model with them; the narrator gets no sound."""
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": [clip("m1")]})
        self.write_json("clone/bank/voice_cards.json", {"NARRATOR": {"profile": {}, "sound": {}, "reserved": True},
                                                       "阿明": {"profile": {"gender": "男", "age": "青年", "identity": "学生", "personality": ["稳"], "speech": "平"},
                                                              "sound": {"pitch_vs_narration": 1.0, "rate_vs_narration": 1.0, "clips": 1}}})
        text = os.path.join(self.ws, "story.txt")
        with open(text, "w", encoding="utf-8") as f:
            f.write(TEXT)
        log = os.path.join(self.ws, "worker.jsonl")
        engine = lambda *a, **k: speech_engine(self, "drama3", log=log)
        with mock.patch.multiple(llm, ask=fake_ask, ensure=mock.Mock(), ready=lambda: True, unload=mock.Mock()), \
                mock.patch("kakapo.tools.render_lines.make_engine", engine):
            speak.main([text, "--name", "story", "--passage", "3"])
        with open(os.path.join(self.ws, "deliverables/story_director.json")) as f:
            sheets = json.load(f)
        self.assertEqual({s["words"] for s in sheets.values()}, {"焦急，语速稍快"})
        with open(log, encoding="utf-8") as f:  # each line the model was given, alone or with others
            texts = [x["text"] for r in map(json.loads, f) for x in ([r["req"]] if "req" in r else r.get("together") or [])]
        with open(os.path.join(self.ws, "deliverables/story_lines.json")) as f:
            lines = json.load(f)
        self.assertEqual(len(texts), len(lines))
        for line, t in zip(lines, texts):
            sound = "" if line["label"] == "NARRATOR" else "[sighs] "
            # at the usual direction strength (80%) the feeling is slight; the line is given an end mark (drama3_text.ended)
            self.assertEqual(t, f"[稍微焦急，语速稍快] {sound}{drama3_text.ended(line['text'])}")


if __name__ == "__main__":
    unittest.main()
