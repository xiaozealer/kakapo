"""A deleted voice takes with it what was generated from its clips (the audio cache's list of clips, base.forget_clips)."""
import os
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from kakapo import books
from kakapo.project.artifacts import sha256_file
from tests.helpers import WorkspaceCase, clip, speech_engine


class ForgetTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.write_json("clone/bank/bank.json", {"V": [clip("a")]})
        self.engine = speech_engine(self, start=True)
        d = os.path.join(self.engine.custom, "voices", "new")
        os.makedirs(d)
        self.wav = os.path.join(d, "custom_1.wav")
        sf.write(self.wav, np.zeros(22050, dtype=np.float32), 22050)
        self.engine.add_custom_voice("new", self.wav, "你好。")

    def tearDown(self):
        self.engine.close()
        super().tearDown()

    def test_two_banks_can_add_and_forget_lines_in_the_same_workspace(self):
        from kakapo.tts.base import VoiceBank

        other = VoiceBank(self.ws)
        cache = Path(self.engine.cache)
        self.engine.remember("first", self.wav)
        other.remember("second", self.wav)
        other.remember("keep", "unrelated.wav")
        for name in ("first", "second", "keep"):
            (cache / f"{name}.wav").touch()
        self.assertEqual(self.engine.forget_clips([self.wav]), 2)
        self.assertTrue((cache / "keep.wav").exists())
        # An already-open bank must record a regenerated line again after deletion.
        other.remember("second", self.wav)
        (cache / "second.wav").touch()
        fresh = VoiceBank(self.ws)
        self.assertEqual(fresh.forget_clips([self.wav]), 1)
        self.assertEqual(fresh.forget_clips(["unrelated.wav"]), 1)

    def test_a_deleted_voice_takes_its_generated_lines_with_it(self):
        eng = self.engine
        mine = eng.synth("今天天气不错。", "new")
        loud = eng.synth("今天天气不错。", "new", gain_db=3)       # a louder copy of the same line
        composed = eng.synth("明天见。", "new", offset=[0.5] * 4, offset_relative=True)
        other = eng.synth("今天天气不错。", "V")
        files = [mine["path"], loud["path"], composed["path"]]
        self.assertTrue(all(os.path.exists(f) for f in files) and loud["path"] != mine["path"])
        self.assertEqual(eng.remove_voice("new"), "deleted")
        self.assertGreaterEqual(eng.forgotten, len(files))  # and any other file the plugin made from its clips
        self.assertFalse(any(os.path.exists(f) for f in files))
        self.assertFalse(os.path.exists(self.wav))                 # its clip, and the folder that held it
        self.assertFalse(os.path.exists(os.path.dirname(self.wav)))
        self.assertTrue(os.path.exists(other["path"]))             # another voice's line stays
        again = eng.synth("今天天气不错。", "V")
        self.assertEqual((again["path"], again["cached"]), (other["path"], True))

    def test_deletion_reaches_saved_chapter_takes_and_their_derivatives(self):
        shelf = books.Shelf(self.ws)
        n = shelf.own()["chapters"][0]["n"]
        shelf.own_text(n, "Chapter")
        req = {"voice": "new", "text": "今天好。"}
        res = self.engine.synth(req["text"], "new", gain_db=3)
        key = books.line_key(req)
        shelf.save_lines(books.OWN, n, [{**req, "req": req, "key": key, "res": res}])
        arts = shelf.chapters.arts
        take, = arts.lookup(key)
        self.assertEqual(arts.record(take)["inputs"], [sha256_file(self.wav)])
        derived = arts.put_bytes(b"derived", "bin", origin="made", inputs=[take])
        other = arts.put_bytes(b"unrelated", "bin")
        # Even after clearing the cache and its notes, the chapter knows its inputs.
        Path(res["path"]).unlink()
        (Path(self.engine.cache) / "clips.jsonl").unlink()
        self.engine.close()
        self.engine = speech_engine(self, start=True)
        self.assertIsNotNone(shelf.view(books.OWN, n)[0][0]["res"])
        self.assertEqual(self.engine.remove_voice("new"), "deleted")
        self.assertIsNone(books.Shelf(self.ws).view(books.OWN, n)[0][0]["res"])
        self.assertEqual(arts.lookup(key), [])
        self.assertFalse(arts.exists(take) or arts.exists(derived))
        self.assertTrue(arts.exists(other))

    def test_existing_take_with_only_a_cache_name_is_forgotten(self):
        from kakapo.project.store import ProjectStore

        result = self.engine.synth("昨天。", "new")
        store = ProjectStore(self.ws)
        name = Path(result["path"]).name
        key = store.artifacts.put(result["path"], name=name, origin="legacy")
        imported = store.artifacts.put_bytes(b"unrelated import", "bin", name=name)
        self.engine.remove_voice("new")
        self.assertFalse(store.artifacts.exists(key))
        self.assertTrue(store.artifacts.exists(imported))

    def test_the_list_survives_a_restart(self):
        mine = self.engine.synth("今天天气不错。", "new")
        self.engine.close()
        self.engine = speech_engine(self, start=True)
        self.engine.remove_voice("new")
        self.assertFalse(os.path.exists(mine["path"]))

    def test_a_hidden_voice_keeps_its_lines(self):
        line = self.engine.synth("今天天气不错。", "V")
        self.assertEqual(self.engine.remove_voice("V"), "hidden")  # an audiobook voice: it can be restored, and its lines with it
        self.assertTrue(os.path.exists(line["path"]))


if __name__ == "__main__":
    unittest.main()
