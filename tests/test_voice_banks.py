"""Voice banks: several named sets of voices in one workspace, removal and restore, the narrator, and bank files."""
import json
import os
import zipfile

from kakapo import script
from kakapo.tts import banks
from kakapo.tts.base import VoiceBank
from tests.helpers import WorkspaceCase, clip


class VoiceBanksTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        os.environ.pop("KAKAPO_BANK", None)
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": [clip("m1")]})

    def own_clip(self, bank, voice, cid):
        os.makedirs(bank.voice_dir(voice), exist_ok=True)
        path = os.path.join(bank.voice_dir(voice), cid + ".wav")
        with open(path, "wb") as f:
            f.write(b"RIFF" + cid.encode())
        return clip(cid, audio=os.path.relpath(path, self.ws))

    def test_names_and_the_active_bank(self):
        self.assertEqual((banks.names(self.ws), banks.active(self.ws)), (["default"], "default"))
        for bad in ("", "default", "a/b", "../x", ".hidden", " x", "x" * 41):
            self.assertFalse(banks.valid_name(bad), bad)
        banks.create(self.ws, "家人 2026")
        with self.assertRaises(ValueError):
            banks.create(self.ws, "家人 2026")
        self.assertEqual(banks.names(self.ws), ["default", "家人 2026"])
        banks.set_active(self.ws, "家人 2026")
        self.assertEqual((banks.active(self.ws), VoiceBank().bank_name), ("家人 2026", "家人 2026"))
        os.environ["KAKAPO_BANK"] = "default"  # the command line's choice wins over the studio's
        try:
            self.assertEqual(VoiceBank().bank_name, "default")
        finally:
            del os.environ["KAKAPO_BANK"]
        banks.delete(self.ws, "家人 2026")
        self.assertEqual((banks.names(self.ws), banks.active(self.ws)), (["default"], "default"))  # a deleted choice falls back
        with self.assertRaises(ValueError):
            banks.delete(self.ws, "default")
        self.assertEqual((banks.free_name(self.ws, "default"), banks.free_name(self.ws, "a/b?")), ("bank", "a_b_"))

    def test_only_the_default_bank_offers_the_audiobooks_voices(self):
        vb = VoiceBank()
        self.assertEqual((sorted(vb.bank), vb.narrator(), len(vb.card_files())), (["NARRATOR", "阿明"], "NARRATOR", 2))
        banks.create(self.ws, "fresh")
        vb.use_bank("fresh")
        self.assertEqual((vb.bank, vb.narrator(), vb.built_voices, len(vb.card_files())), ({}, None, set(), 1))
        self.assertTrue(vb.custom.endswith("studio/banks/fresh"))
        vb.add_custom_clips("阿明", [self.own_clip(vb, "阿明", "a1")])  # the audiobook's names are free in another bank
        vb.add_custom_clips("小李", [self.own_clip(vb, "小李", "l1")])
        self.assertEqual((list(vb.bank), vb.narrator()), (["阿明", "小李"], "阿明"))
        vb.set_narrator("小李")
        self.assertEqual(VoiceBank(bank="fresh").narrator(), "小李")
        with self.assertRaises(ValueError):
            vb.set_narrator("nobody")
        with self.assertRaises(ValueError):
            vb.use_bank("nope")
        self.assertEqual(sorted(VoiceBank(bank="default").bank), ["NARRATOR", "阿明"])  # untouched

    def test_removing_voices(self):
        vb = VoiceBank()
        vb.add_custom_clips("小李", [self.own_clip(vb, "小李", "l1")])
        self.assertEqual((vb.remove_voice("小李"), vb.remove_voice("阿明"), vb.remove_voice("nobody")), ("deleted", "hidden", None))
        self.assertEqual((list(vb.bank), vb.hidden), (["NARRATOR"], ["阿明"]))
        self.assertFalse(os.path.exists(os.path.join(self.ws, "studio/custom/voices/小李/l1.wav")))  # its clips are gone
        with open(os.path.join(self.ws, "clone/bank/bank.json")) as f:
            self.assertEqual(sorted(json.load(f)), ["NARRATOR", "阿明"])  # the audiobook's file is not changed
        self.assertEqual(VoiceBank().hidden, ["阿明"])  # remembered
        self.assertEqual((vb.restore_voices(), sorted(vb.bank), vb.hidden), (["阿明"], ["NARRATOR", "阿明"], []))
        own = [r["id"] for r in vb.bank["阿明"]]
        vb.add_custom_clips("阿明", [self.own_clip(vb, "阿明", "a1")])  # clips added to an audiobook voice join its own
        self.assertEqual([r["id"] for r in vb.bank["阿明"]], own + ["a1"])
        self.assertEqual((vb.remove_voice("阿明"), vb.hidden), ("hidden", ["阿明"]))  # removing it deletes them and hides the voice
        self.assertEqual((vb.restore_voices(), [r["id"] for r in vb.bank["阿明"]]), (["阿明"], own))
        vb.remove_voice("NARRATOR")  # even the narrator: another voice then reads narration
        self.assertEqual(vb.narrator(), "阿明")

    def test_text_is_split_for_the_banks_narrator(self):
        voices = {"小李": [clip("l1")], "阿明": [clip("m2")]}
        lines, method = script.split_text("天黑了。“走吧。”他说。", voices, use_llm=False, narrator="小李")
        self.assertEqual((method, {l["voice"] for l in lines}, {l["label"] for l in lines}), ("rules", {"小李"}, {"NARRATOR", "OTHER"}))
        self.assertEqual({l["voice"] for l in script.split_text("天黑了。", {}, use_llm=False, narrator=None)[0]}, {""})
        cards = self.write_json("cards.json", {"小李": {"profile": {}, "sound": {}}, "阿明": {"profile": {}, "sound": {}}})
        lines = [{"label": "老王", "voice": "小李", "text": "走吧。"}]
        self.write_json("map.json", {"老王": {"voice": "小李"}})
        info, unknown = script.cast_unknown(lines, voices, cards, os.path.join(self.ws, "map.json"), use_llm=False, narrator="小李")
        self.assertEqual((lines[0]["voice"], unknown), ("小李", []))  # a saved choice is kept as it is

    def test_a_bank_file_round_trip(self):
        vb = VoiceBank()
        vb.add_custom_clips("小李", [self.own_clip(vb, "小李", "l1"), self.own_clip(vb, "小李", "l2")], card={"profile": {"gender": "男"}, "sound": {}})
        out = os.path.join(self.ws, "b.zip")
        cards = script.read_cards(vb.card_files())
        stats = banks.export_zip(self.ws, "audiobook", vb.bank, cards, vb.narrator(), out)
        self.assertEqual((stats["voices"], stats["clips"]), (1, 2))  # the synthetic audiobook clips have no audio file: left out
        name = banks.import_zip(self.ws, out)
        self.assertEqual(name, "audiobook")
        got = VoiceBank(bank=name)
        self.assertEqual(([r["id"] for r in got.bank["小李"]], list(got.bank), got.meta["audiobook"], got.narrator()), (["l1", "l2"], ["小李"], False, "小李"))
        with open(os.path.join(self.ws, got.bank["小李"][0]["audio"]), "rb") as f:
            self.assertEqual(f.read(), b"RIFFl1")
        self.assertTrue(all(r["custom"] and r["audio"].startswith("studio/banks/audiobook/voices/") for r in got.bank["小李"]))
        loaded_cards = script.read_cards(got.card_files())
        self.assertEqual((loaded_cards["小李"]["profile"]["gender"], list(loaded_cards)), ("男", ["小李"]))
        self.assertEqual(banks.import_zip(self.ws, out, "audiobook"), "audiobook 2")  # never overwrites a bank

    def test_a_file_that_is_not_a_bank_is_refused_and_leaves_nothing(self):
        def made(members):
            path = os.path.join(self.ws, "x.zip")
            with zipfile.ZipFile(path, "w") as z:
                for k, v in members.items():
                    z.writestr(k, v)
            return path

        ok = {"kind": banks.KIND, "format": 1, "name": "x", "voices": {"V": [{"id": "c1", "audio": "audio/000/0000.wav"}]}}
        cases = {
            "not a zip": None,
            "no bank.json": {"readme.txt": "hi"},
            "another kind": {"bank.json": json.dumps({"kind": "something", "voices": {}})},
            "clip audio missing": {"bank.json": json.dumps(ok)},
            "clip outside the audio folder": {"bank.json": json.dumps({**ok, "voices": {"V": [{"id": "c1", "audio": "../../evil.wav"}]}}), "../../evil.wav": "x"},
            "not audio": {"bank.json": json.dumps({**ok, "voices": {"V": [{"id": "c1", "audio": "audio/000/run.sh"}]}}), "audio/000/run.sh": "x"},
            "newer format": {"bank.json": json.dumps({**ok, "format": 99}), "audio/000/0000.wav": "x"},
        }
        for what, members in cases.items():
            path = made(members) if members is not None else self.write_json("x.zip", {"not": "a zip"})
            with self.assertRaises(ValueError, msg=what):
                banks.import_zip(self.ws, path)
        self.assertEqual(banks.names(self.ws), ["default"])
        self.assertFalse(os.path.exists(os.path.join(self.ws, "evil.wav")))
        self.assertEqual(banks.import_zip(self.ws, made({"bank.json": json.dumps(ok), "audio/000/0000.wav": "x"})), "x")
