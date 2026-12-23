"""The studio's HTTP API around a real engine object whose worker is the model-free stand-in."""
import importlib.util
import json
import os
import re
import shutil
import sys
import threading
import time
import unittest
from unittest import mock

import pytest

from kakapo import config, script
from tests.helpers import WorkspaceCase, clip, speech_engine

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))


def gained(path):
    """The gain a louder or quieter copy of a line was written with (its file name says it): a stand-in measure adds it."""
    m = re.search(r"_g([+-]\d+\.\d)L\.wav$", path)
    return float(m[1]) if m else 0.0


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class StudioApiTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1"), clip("n2", emotion="happy")], "阿明": [clip("m1")]})
        self.server = server
        self.engine = speech_engine(self, start=True)  # IndexTTS behaviour; VoxCPM2 has test_voxcpm
        self.no_llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        self.no_llm.start()
        self.client = TestClient(server.create_app(self.engine))

    def tearDown(self):
        self.client.close()
        self.no_llm.stop()
        self.engine.close()
        super().tearDown()

    def test_starting_the_studio_loads_no_model(self):
        from fastapi.testclient import TestClient


        lazy = speech_engine(self)  # the default, as `kakapo studio` creates it
        try:
            with mock.patch.object(self.server, "read_json", side_effect=AssertionError("a workspace file was read at start-up")):
                client = TestClient(self.server.create_app(lazy))
            self.assertFalse(client.get("/api/info").json()["status"]["loaded"])  # listing voices needs no model
            self.assertEqual(lazy.status()["loads"], 0)
            self.assertFalse(client.post("/api/tts", json={"text": "你好。", "voice": "阿明"}).json()["cached"])
            self.assertEqual((lazy.loaded, lazy.status()["loads"]), (True, 1))  # the first line loaded it
        finally:
            lazy.close()

    def test_health_and_info(self):
        self.assertEqual(self.client.get("/api/health").json()["voices"], 2)
        info = self.client.get("/api/info").json()
        self.assertEqual((info["engine"], info["status"]["loaded"], info["llm"]), ("IndexTTS 2.0", True, False))  # its plugin's name
        self.assertEqual([v["name"] for v in info["voices"]], ["NARRATOR", "阿明"])
        self.assertTrue(info["status"]["loaded"])
        self.assertIn("Kakapo", self.client.get("/").text)
        self.assertIn("<svg", self.client.get("/icon.svg").text)  # the page's icon (a browser tab, an app window, the Linux launcher)
        # when it started, the same on every answer: a different time means another studio process (a restart)
        self.assertEqual(info["started"], self.client.get("/api/health").json()["started"])
        self.assertGreater(info["started"], 1_700_000_000)

    def test_mixed_batch_checks_every_request_before_starting_generation(self):
        lines = [{"text": "清晨", "voice": "阿明", "volume": 2}, {"text": "下一句", "voice": "阿明", "speed": 9}]
        with mock.patch.object(self.engine, "synth_target") as synth:
            self.assertEqual(self.client.post("/api/tts_many", json={"lines": lines}).status_code, 400)
            synth.assert_not_called()

    def test_batch_uses_one_snapshot_of_the_models_controls(self):
        lines = [{"text": text, "voice": "阿明"} for text in ("清晨", "下雨了")]
        with mock.patch.object(self.engine.speech, "facts", wraps=self.engine.speech.facts) as facts:
            response = self.client.post("/api/tts_many", json={"lines": lines})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(response.json()["lines"]), 2)
        facts.assert_called_once_with()

    def test_generate_then_cached_and_bad_requests(self):
        a = self.client.post("/api/tts", json={"text": "你好。", "voice": "阿明"}).json()
        b = self.client.post("/api/tts", json={"text": "你好。", "voice": "阿明"}).json()
        self.assertEqual((a["cached"], b["cached"], a["ref_id"]), (False, True, "m1"))
        self.assertEqual(self.client.get(a["url"]).status_code, 200)
        self.assertEqual(self.client.post("/api/tts", json={"text": "  ", "voice": "阿明"}).status_code, 400)
        self.assertEqual(self.client.post("/api/tts", json={"text": "你好。", "voice": "nobody"}).status_code, 400)

    def test_audio_endpoint_only_serves_workspace_files(self):
        self.assertEqual(self.client.get("/audio", params={"path": "../../etc/hosts"}).status_code, 404)
        self.assertEqual(self.client.get("/audio", params={"path": "/etc/hosts"}).status_code, 404)

    def test_progress_and_stop(self):
        box = {}
        t = threading.Thread(target=lambda: box.update(r=self.client.post("/api/tts", json={"text": "slow line", "voice": "阿明", "job": "job-1"})))
        t.start()
        seen = None
        for _ in range(200):
            seen = self.client.get("/api/progress").json()["progress"]
            if seen and seen["frac"] > 0.2:
                break
            time.sleep(0.02)
        self.assertEqual(seen["job"], "job-1")
        self.assertTrue(self.client.post("/api/cancel").json()["cancelled"])
        t.join(5)
        self.assertEqual((box["r"].status_code, box["r"].json()["detail"]), (409, "cancelled"))
        after = self.client.get("/api/progress").json()
        self.assertIsNone(after["progress"])
        self.assertTrue(after["status"]["loaded"])  # stopping a line keeps the model
        self.assertFalse(self.client.post("/api/cancel").json()["cancelled"])  # nothing left to stop

    def test_unload_frees_the_model_and_the_next_line_loads_it_again(self):
        pid = self.engine.speech._client(self.engine.plugin()).proc.pid  # the speech plugin's worker
        r = self.client.post("/api/unload").json()
        self.assertFalse(r["status"]["loaded"])
        self.server.llm.unload.assert_called_once()
        with self.assertRaises(ProcessLookupError):
            for _ in range(100):
                os.kill(pid, 0)
                time.sleep(0.02)
        self.assertFalse(self.client.post("/api/tts", json={"text": "再来一句。", "voice": "阿明"}).json()["cached"])
        self.assertEqual(self.engine.status()["loads"], 2)

    @pytest.mark.usefixtures("optional_speech_catalogue")
    def test_models_can_be_listed_switched_and_are_remembered(self):
        from kakapo.runtime import setup

        ready, real = {"indexteam.indextts2"}, setup.state  # IndexTTS 2.0 is set up here (environment and weights)

        def state(plugin, workspace=None):
            s = real(plugin, workspace)
            return dict(s, ready=s["ready"] or plugin.id in ready)

        with mock.patch.dict(os.environ), mock.patch.object(setup, "state", state):
            m = self.client.get("/api/models").json()
            options = [(o["id"], o["available"]) for o in m["speech"]["options"]]  # no VoxCPM environment in this workspace
            drama = [("drama3", False)] if config.backend() == "mlx" else []  # Drama 3 is offered on a Mac only
            # then every other speak/1 plugin that clones a voice and runs here (CosyVoice3 on a Mac), not set up in this workspace
            cosy = [("funaudiollm.cosyvoice3", False)] if config.backend() == "mlx" else []
            self.assertEqual((m["speech"]["current"], options), ("2.0", drama + [("voxcpm2", False), ("2.0", True)] + cosy))
            self.assertEqual(self.client.post("/api/model", json={"speech": "voxcpm2"}).status_code, 400)  # its environment is missing
            self.assertEqual(self.client.post("/api/model", json={"speech": "2.5"}).status_code, 400)  # dropped
            self.assertEqual(self.client.post("/api/model", json={"llm": "nope"}).status_code, 400)  # not a chat model's folder (test_llm_builtin has the rest)
            # install VoxCPM2, switch: the worker is replaced lazily and audio is cached per model
            ready.add("openbmb.voxcpm2")  # set up under Models
            # An invalid second choice must not unload or switch the first model.
            self.assertEqual(self.client.post("/api/model", json={"speech": "voxcpm2", "llm": "nope"}).status_code, 400)
            self.assertEqual(self.engine.version, "2.0")
            a = self.client.post("/api/tts", json={"text": "同一句。", "voice": "阿明"}).json()
            m = self.client.post("/api/model", json={"speech": "voxcpm2"}).json()
            self.assertEqual((m["speech"]["current"], self.engine.loaded), ("voxcpm2", False))
            b = self.client.post("/api/tts", json={"text": "同一句。", "voice": "阿明"}).json()
            self.assertEqual((b["cached"], a["path"] != b["path"], self.client.get("/api/info").json()["speech"]), (False, True, "voxcpm2"))
        with open(os.path.join(self.ws, "studio/custom/settings.json")) as f:
            self.assertEqual(json.load(f), {"speech": "voxcpm2"})

    def test_local_translation_is_off_until_chosen_and_is_remembered(self):
        with mock.patch.dict(os.environ, {"KAKAPO_LOCAL_TRANSLATION": "1"}):
            self.assertEqual(self.client.get("/api/models").json()["translation"], {"local": True})
            m = self.client.post("/api/model", json={"local_translation": False}).json()
            self.assertEqual((m["translation"], config.local_translation()), ({"local": False}, False))  # the saved choice wins
        with mock.patch.dict(os.environ):
            os.environ.pop("KAKAPO_LOCAL_TRANSLATION", None)
            self.assertEqual(self.client.post("/api/model", json={"local_translation": True}).json()["translation"], {"local": True})
            self.assertEqual(self.client.post("/api/model", json={"reviewer": ""}).json()["translation"], {"local": True})  # kept
        with open(os.path.join(self.ws, "studio/custom/settings.json")) as f:
            self.assertIs(json.load(f)["local_translation"], True)

    def test_strengths_and_speed_are_checked_and_passed_on(self):
        info = self.client.get("/api/info").json()
        self.assertEqual(info["defaults"], {"delivery_strength": 0.5, "mood_strength": 0.7})
        bad = [{"speed": 3}, {"mood_strength": 1.5}, {"delivery_strength": -0.1}]
        for b in bad:
            self.assertEqual(self.client.post("/api/tts", json={"text": "你好。", "voice": "阿明", **b}).status_code, 400)
        a = self.client.post("/api/tts", json={"text": "你好。", "voice": "阿明", "mood": "happy"}).json()
        b = self.client.post("/api/tts", json={"text": "你好。", "voice": "阿明", "mood": "happy", "mood_strength": 0.3, "speed": 1.1}).json()
        self.assertNotEqual(a["path"], b["path"])  # another take

    def test_loudness_and_direction_mode_are_checked(self):
        self.assertEqual(self.client.post("/api/tts", json={"text": "你好。", "voice": "阿明", "gain_db": 20}).status_code, 400)
        a = self.client.post("/api/tts", json={"text": "你好。", "voice": "阿明"}).json()
        b = self.client.post("/api/tts", json={"text": "你好。", "voice": "阿明", "gain_db": -3}).json()
        self.assertEqual((b["cached"], a["path"] != b["path"]), (True, True))  # only the loudness is new: no generation
        self.assertEqual(self.client.post("/api/tts", json={"text": "你好。", "voice": "阿明", "mood": "sad", "mood2": "fearful", "mood_mix": 0.8}).status_code, 400)
        self.assertIn("melancholic", self.client.get("/api/info").json()["moods"])
        for bad in ({"pitch": 150}, {"volume": -20}, {"hold": 9}):
            self.assertEqual(self.client.post("/api/tts", json={"text": "你好。", "voice": "阿明", **bad}).status_code, 400)
        for gone in ("loud", "settings", "auto", "manner"):  # no such mode, and the three that were removed
            r = self.client.post("/api/direct", json={"lines": [{"label": "阿明", "voice": "阿明", "text": "好。"}], "nums": [1], "mode": gone})
            self.assertEqual(r.status_code, 400)

    def test_optional_worker_reports_native_moods_and_steering(self):
        from kakapo import models

        if not models.package_available("speech"):
            self.skipTest("requires the optional IndexTTS integration package")
        c = self.client.post("/api/tts", json={"text": "你好。", "voice": "阿明", "mood": "sad", "mood2": "fearful", "mood_mix": 0.3}).json()
        self.assertEqual(c["mood_by_model"], "sad + fearful")
        with mock.patch("kakapo.tts.engine.measure", lambda path: {"f0": 100.0, "level": -20.0 + gained(path)}):  # a voice that never moves
            r = self.client.post("/api/tts", json={"text": "快跑！", "voice": "阿明", "pitch": 40, "volume": 6}).json()
            self.assertEqual((r["reached"]["pitch_target"], r["reached"]["tries"], r["reached"]["volume"]), (40, 3, 6.0))

    def test_directing_reads_the_story_once_per_text(self):
        lines = [{"label": "NARRATOR", "voice": "NARRATOR", "text": "天黑了。"}, {"label": "阿明", "voice": "阿明", "text": "快走！"}]
        story = {"summary": "两人在夜里赶路。", "tone": "紧张", "characters": [{"name": "阿明", "about": "急性子"}]}
        asked = []

        def fake_ask(prompt, schema, max_tokens=0):
            asked.append("story" if "summary" in schema["properties"] else "sheet")
            if "summary" in schema["properties"]:
                return story
            return {n: {"mood": "fearful", "strength": "medium", "rate": "high", "f0": "normal", "loud": "high", "why": "急"} for n in schema["properties"]}

        with mock.patch.object(self.server.llm, "ready", lambda: True), mock.patch.object(self.server.director.llm, "ask", fake_ask):
            r = self.client.post("/api/direct", json={"lines": lines, "nums": [2], "mode": "clips"}).json()
            self.assertEqual((r["story"], r["sheets"]["2"]["sheet"]["rate"]), (story, "high"))
            self.client.post("/api/direct", json={"lines": lines, "nums": [1], "mode": "clips"})
        self.assertEqual(asked, ["story", "sheet", "sheet"])  # the second passage reuses the story

    def test_split_without_llm_uses_rules_and_reports_unknown_speakers(self):
        r = self.client.post("/api/parse", json={"text": "他推开门，说：“今天真冷啊，你怎么才来？”屋里没有人回答。"}).json()
        self.assertEqual(r["method"], "rules")
        self.assertEqual([l["voice"] for l in r["lines"]], ["NARRATOR", "NARRATOR", "NARRATOR"])
        self.assertEqual(r["lines"][1]["label"], "OTHER")
        self.assertEqual(self.client.post("/api/parse", json={"text": "   "}).json()["lines"], [])

    def test_cast_again_from_chosen_voices(self):
        lines = [{"label": "NARRATOR", "voice": "NARRATOR", "text": "老周说："}, {"label": "老周", "voice": "NARRATOR", "text": "走吧。"},
                 {"label": "阿明", "voice": "阿明", "text": "好。"}]
        self.assertEqual(self.client.post("/api/cast", json={"lines": lines}).status_code, 503)  # needs the LLM
        self.write_json("clone/bank/voice_cards.json", {"阿明": {"profile": {}, "sound": {}}})
        with mock.patch.object(self.server.llm, "ready", lambda: True), \
                mock.patch.object(self.server.script.casting, "cast", return_value={"老周": {"voice": "阿明", "reason": "fits", "note": ""}}) as cast:
            r = self.client.post("/api/cast", json={"lines": lines, "voices": ["阿明"]}).json()
            self.assertEqual((r["voices"], r["cast"]["老周"]["voice"], r["unknown"]), (["NARRATOR", "阿明", "阿明"], "阿明", []))
            self.assertEqual(sorted(cast.call_args[0][1]), ["阿明"])
            r = self.client.post("/api/cast", json={"lines": lines, "voices": []}).json()  # no voice to choose from
            self.assertEqual((r["voices"][1], r["unknown"]), ("NARRATOR", ["老周"]))

    def test_cast_automatically_leaves_the_characters_who_have_a_voice(self):
        lines = [{"label": "老周", "voice": "阿明", "text": "走吧。"}, {"label": "小李", "voice": "NARRATOR", "text": "好。"}]  # 老周: chosen by hand
        self.write_json("clone/bank/voice_cards.json", {"阿明": {"profile": {}, "sound": {}}})
        with mock.patch.object(self.server.llm, "ready", lambda: True), \
                mock.patch.object(self.server.script.casting, "cast", return_value={"小李": {"voice": "阿明", "reason": "fits", "note": ""}}) as cast:
            r = self.client.post("/api/cast", json={"lines": lines}).json()
            self.assertEqual((r["voices"], sorted(r["cast"]), cast.call_args[1]["only"], cast.call_args[0][2]), (["阿明", "阿明"], ["小李"], ["小李"], {"老周": {"voice": "阿明"}}))
            done = [dict(x, voice="阿明") for x in lines]
            cast.reset_mock()
            r = self.client.post("/api/cast", json={"lines": done}).json()  # everyone has a voice: nothing is asked
            self.assertEqual((r["voices"], r["cast"], r["unknown"], cast.called), (["阿明", "阿明"], {}, [], False))
            self.client.post("/api/cast", json={"lines": done, "everyone": True})  # Cast Everyone Again
            self.assertEqual(cast.call_args[1]["only"], ["小李", "老周"])

    def test_directing_needs_the_llm(self):
        r = self.client.post("/api/direct", json={"lines": [{"label": "NARRATOR", "voice": "NARRATOR", "text": "一句。"}], "nums": [1]})
        self.assertEqual(r.status_code, 503)

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_export_joins_lines_with_pauses(self):
        import soundfile as sf

        made = [self.client.post("/api/tts", json={"text": t, "voice": v}).json() for t, v in (("第一句。", "NARRATOR"), ("第二句。", "阿明"))]
        r = self.client.post("/api/export", json={"paths": [m["path"] for m in made], "voices": ["NARRATOR", "阿明"]}).json()
        out = os.path.join(self.ws, "studio/cache", os.path.basename(r["url"].split("path=")[1]))
        self.assertAlmostEqual(sf.info(out).duration, made[0]["dur"] + 0.7 + made[1]["dur"], delta=0.08)  # the two lines + the voice-change pause
        self.assertEqual(self.client.post("/api/export", json={"paths": ["studio/cache/missing.wav"]}).status_code, 400)

    def test_a_voices_standing_clip_is_chosen_and_kept(self):
        voices = {v["name"]: v for v in self.client.get("/api/info").json()["voices"]}
        name = next(n for n, v in voices.items() if v["refs"] >= 2)
        ids = [r["id"] for r in self.engine.bank[name]]
        other = next(i for i in ids if i != voices[name]["default_ref"])
        self.assertEqual(self.client.post("/api/voice/standing", json={"voice": name, "ref_id": other}).json()["default_ref"], other)
        self.engine.load_bank()  # read from disk again, as after a restart
        self.assertEqual(self.engine.pick_ref(name)["id"], other)
        self.assertEqual(self.client.post("/api/voice/standing", json={"voice": name, "ref_id": "nope"}).status_code, 404)
        back = self.client.post("/api/voice/standing", json={"voice": name, "ref_id": None}).json()["default_ref"]
        self.assertEqual(back, voices[name]["default_ref"])

    def test_a_bad_clip_is_removed_and_can_come_back(self):
        voices = {v["name"]: v for v in self.client.get("/api/info").json()["voices"]}
        name = next(n for n, v in voices.items() if v["refs"] >= 2)
        ids = [r["id"] for r in self.engine.bank[name]]
        bad = ids[0]
        self.client.post("/api/voice/standing", json={"voice": name, "ref_id": bad})
        r = self.client.post("/api/refs/remove", json={"voice": name, "ref_id": bad}).json()
        self.assertEqual((r["clips"], bad in [x["id"] for x in self.client.get("/api/refs", params={"voice": name}).json()]), (len(ids) - 1, False))
        self.assertNotEqual(r["default_ref"], bad)  # it was the default clip: the automatic choice takes over
        self.engine.load_bank()  # kept with the bank, as after a restart
        self.assertNotIn(bad, [x["id"] for x in self.engine.bank[name]])
        self.assertEqual([x["id"] for x in self.client.get("/api/refs", params={"voice": name, "removed": True}).json()], [bad])
        self.assertEqual(self.client.get("/api/info").json()["voices"][list(voices).index(name)]["refs"], len(ids) - 1)
        self.assertEqual(self.client.post("/api/refs/remove", json={"voice": name, "ref_id": "nope"}).status_code, 400)
        back = self.client.post("/api/refs/restore", json={"voice": name, "ref_id": bad}).json()
        self.assertEqual((back["restored"], back["clips"]), ([bad], len(ids)))
        for i in ids[1:]:  # a voice keeps at least one clip
            self.client.post("/api/refs/remove", json={"voice": name, "ref_id": i})
        self.assertEqual(self.client.post("/api/refs/remove", json={"voice": name, "ref_id": bad}).status_code, 400)
        self.assertEqual(self.client.post("/api/refs/restore", json={"voice": name}).json()["clips"], len(ids))


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class StudioUploadTest(WorkspaceCase):
    """Uploading recordings of a new speaker: built by the addvoice stand-in (tests/fake_addvoice.py), then castable and speakable."""

    def setUp(self):
        super().setUp()
        import numpy as np
        import soundfile as sf
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1", f0=120.0, rate=5.0, loud=-22.0)], "阿明": [clip("m1")]})
        self.write_json("clone/bank/voice_cards.json", {"NARRATOR": {"profile": {}, "sound": {}, "reserved": True}, "阿明": {"profile": {}, "sound": {}}})
        self.wav = os.path.join(self.ws, "rec.wav")
        sf.write(self.wav, 0.1 * np.sin(np.arange(6 * 16000) * 0.06), 16000)
        self.engine = speech_engine(self, start=True)  # IndexTTS behaviour; VoxCPM2 has test_voxcpm
        self.no_llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        self.no_llm.start()
        fake = lambda name: [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), name)]
        self.client = TestClient(server.create_app(self.engine, builder=fake("fake_addvoice.py"), splitter=fake("fake_speakers.py"),
                                                   bank_builder=fake("fake_buildbank.py")))

    def tearDown(self):
        self.client.close()
        self.no_llm.stop()
        self.engine.close()
        super().tearDown()

    def upload(self, name, n=1, **form):
        files = [("files", (f"take {k}.wav", open(self.wav, "rb"), "audio/wav")) for k in range(n)]
        try:
            return self.client.post("/api/voices/upload", data={"name": name, **form}, files=files)
        finally:
            for _, (_, f, _) in files:
                f.close()

    def wait(self, job):
        for _ in range(500):
            st = self.client.get(f"/api/voices/upload/{job}").json()
            if st["state"] != "running":
                return st
            time.sleep(0.02)
        self.fail("the upload did not finish")

    def test_voice_profile_accepts_form_and_card_values_and_rejects_unknown_labels(self):
        from fastapi import HTTPException

        from kakapo.studio.voices_api import voice_profile

        self.assertEqual(voice_profile("male", "old"), ("男", "老年"))
        self.assertEqual(voice_profile("男", "老年"), ("男", "老年"))
        self.assertEqual(voice_profile("", ""), ("", ""))
        for gender, age in (("unknown", "old"), ("female", "adult")):
            with self.assertRaises(HTTPException) as error:
                voice_profile(gender, age)
            self.assertEqual(error.exception.status_code, 400)

    def test_uploaded_voice_is_listed_castable_and_speaks(self):
        r = self.upload("老周", n=2, clean="true", gender="male", age="old", about="退休的老船长")  # the values the page sends
        st = self.wait(r.json()["job"])
        self.assertEqual((st["state"], st["result"]["clips"], st["result"]["clean"], st["result"]["card"]), ("done", 2, True, True))
        self.assertFalse(os.listdir(os.path.join(self.ws, "studio/custom/uploads")))  # uploaded files are not kept
        v = {x["name"]: x for x in self.client.get("/api/info").json()["voices"]}
        self.assertEqual((v["老周"]["custom"], v["老周"]["castable"], v["老周"]["refs"], v["阿明"]["castable"]), (True, True, 2, True))
        refs = self.client.get("/api/refs", params={"voice": "老周"}).json()
        self.assertEqual(refs[0]["src"], "take 0.wav")  # the uploaded file's own name
        self.assertEqual(self.client.get(refs[0]["url"]).status_code, 200)
        line = self.client.post("/api/tts", json={"text": "开船了。", "voice": "老周"}).json()
        self.assertIn(line["ref_id"], [x["id"] for x in refs])
        self.assertEqual(self.client.get(line["url"]).status_code, 200)
        cards = script.read_cards([os.path.join(self.ws, "clone/bank/voice_cards.json"), self.engine.custom_cards])
        self.assertEqual(cards["老周"]["profile"]["identity"], "退休的老船长")  # what /api/parse hands to automatic casting
        self.assertEqual((cards["老周"]["profile"]["gender"], cards["老周"]["profile"]["age"]), ("男", "老年"))  # as the casting LLM reads them
        # without a gender: speakable, but cast by hand only; a second upload under the same name adds clips
        self.assertEqual(self.wait(self.upload("-小李-", about="-x").json()["job"])["state"], "done")  # not taken for an option
        self.wait(self.upload("小李").json()["job"])
        self.wait(self.upload("小李", n=2).json()["job"])
        v = {x["name"]: x for x in self.client.get("/api/info").json()["voices"]}
        self.assertEqual((v["小李"]["castable"], v["小李"]["refs"]), (False, 2))

    def test_a_recording_made_in_the_page_is_uploaded_like_a_file(self):
        page = self.client.get("/").text
        self.assertIn('id="recbtn"', page)  # the form can record from the microphone
        self.assertNotIn("multiple required", page)  # so choosing a file is no longer mandatory
        with open(self.wav, "rb") as f:  # what the page sends for a take: a WAV file named by its date and time, no chosen file
            r = self.client.post("/api/voices/upload", data={"name": "我的声音"}, files=[("files", ("recording 2026-11-10 22.56.20.wav", f, "audio/wav"))])
        self.assertEqual(self.wait(r.json()["job"])["state"], "done")
        refs = self.client.get("/api/refs", params={"voice": "我的声音"}).json()
        self.assertEqual((len(refs), refs[0]["src"]), (1, "recording 2026-11-10 22.56.20.wav"))

    def test_bad_uploads_are_refused_or_reported(self):
        self.assertEqual(self.upload("OTHER").status_code, 400)
        self.assertEqual(self.upload(" ").status_code, 400)
        self.assertEqual(self.upload("老周", gender="x").status_code, 400)
        st = self.wait(self.upload("bad voice").json()["job"])
        self.assertEqual((st["state"], st["error"]), ("failed", "no usable clip: every stretch of speech was under 3 s"))
        self.assertNotIn("bad voice", [x["name"] for x in self.client.get("/api/info").json()["voices"]])
        self.assertEqual(self.client.get("/api/voices/upload/nope").status_code, 404)

    def test_one_build_at_a_time(self):
        job = self.upload("slow one").json()["job"]
        self.assertEqual(self.upload("老周").status_code, 409)
        self.assertEqual(self.wait(job)["state"], "done")
        self.assertEqual(self.wait(self.upload("老周").json()["job"])["state"], "done")

    def test_remove_an_uploaded_voice(self):
        self.wait(self.upload("老周", gender="男").json()["job"])
        self.write_json("studio/custom/cast_map.json", {"老王": {"voice": "老周"}, "小红": {"voice": "阿明"}})
        self.assertEqual(self.client.delete("/api/voices/nobody").status_code, 404)
        self.assertEqual(self.client.delete("/api/voices/老周").json(), {"ok": True, "how": "deleted"})
        self.assertNotIn("老周", [x["name"] for x in self.client.get("/api/info").json()["voices"]])
        self.assertEqual(self.client.post("/api/tts", json={"text": "开船了。", "voice": "老周"}).status_code, 400)
        with open(os.path.join(self.ws, "studio/custom/cast_map.json")) as f:
            self.assertEqual(json.load(f), {"小红": {"voice": "阿明"}})  # characters cast to it are cast again

    def test_clips_added_to_an_audiobook_voice_join_its_own(self):
        self.assertEqual(self.wait(self.upload("阿明", gender="男").json()["job"])["state"], "done")
        refs = self.client.get("/api/refs", params={"voice": "阿明"}).json()
        self.assertEqual([r["id"] for r in refs][0], "m1")  # its audiobook clip, then the added one
        self.assertEqual(len(refs), 2)
        v = next(x for x in self.client.get("/api/info").json()["voices"] if x["name"] == "阿明")
        self.assertEqual((v["custom"], v["added"], v["refs"]), (False, 1, 2))
        cards = os.path.join(self.ws, "studio/custom/voice_cards.json")
        self.assertFalse(os.path.exists(cards) and "阿明" in json.load(open(cards)))  # an audiobook voice keeps its own card
        n = len(self.client.get("/api/refs", params={"voice": "NARRATOR"}).json())
        self.assertEqual(self.wait(self.upload("NARRATOR").json()["job"])["state"], "done")  # the narrator too
        self.assertEqual(len(self.client.get("/api/refs", params={"voice": "NARRATOR"}).json()), n + 1)
        # removing it deletes the added clips and hides the audiobook voice; restoring brings back its own clips only
        self.assertEqual(self.client.delete("/api/voices/阿明").json(), {"ok": True, "how": "hidden"})
        self.assertEqual(self.client.post("/api/bank/restore").json()["restored"], ["阿明"])
        self.assertEqual([r["id"] for r in self.client.get("/api/refs", params={"voice": "阿明"}).json()], ["m1"])
        with open(os.path.join(self.ws, "clone/bank/bank.json")) as f:
            self.assertEqual([r["id"] for r in json.load(f)["阿明"]], ["m1"])  # the audiobook's own bank file is never changed

    def test_an_audiobook_voice_is_hidden_and_can_be_restored(self):
        self.write_json("studio/custom/cast_map.json", {"小红": {"voice": "阿明"}})
        self.assertEqual(self.client.delete("/api/voices/阿明").json(), {"ok": True, "how": "hidden"})
        info = self.client.get("/api/info").json()
        self.assertEqual(([v["name"] for v in info["voices"]], info["bank"]["hidden"]), (["NARRATOR"], ["阿明"]))
        self.assertEqual(self.client.post("/api/tts", json={"text": "开船了。", "voice": "阿明"}).status_code, 400)
        with open(os.path.join(self.ws, "clone/bank/bank.json")) as f:
            self.assertIn("阿明", json.load(f))  # the audiobook's own bank file is never changed
        with open(os.path.join(self.ws, "studio/custom/cast_map.json")) as f:
            self.assertEqual(json.load(f), {})
        self.assertEqual(self.client.post("/api/bank/restore").json()["restored"], ["阿明"])
        self.assertEqual(len(self.client.get("/api/info").json()["voices"]), 2)

    def test_a_fresh_bank_starts_empty_and_gets_its_own_voices(self):
        r = self.client.post("/api/banks", json={"name": "我的声音库"}).json()
        self.assertEqual((r["bank"]["current"], r["bank"]["banks"], r["bank"]["audiobook"]), ("我的声音库", ["default", "我的声音库"], False))
        info = self.client.get("/api/info").json()
        self.assertEqual((info["voices"], info["narrator"]), ([], None))
        self.assertEqual(self.client.get("/api/sample").json()["lines"], [])
        self.assertEqual(self.client.post("/api/parse", json={"text": "你好。"}).status_code, 400)  # nothing to speak with yet
        self.assertEqual(self.client.post("/api/tts", json={"text": "你好。", "voice": "NARRATOR"}).status_code, 400)
        self.assertEqual(self.client.get("/api/bank/export").status_code, 400)
        self.assertEqual(self.wait(self.upload("阿明", gender="男").json()["job"])["state"], "done")  # the audiobook's names are free here
        self.wait(self.upload("小李").json()["job"])
        info = self.client.get("/api/info").json()
        self.assertEqual(([v["name"] for v in info["voices"]], info["narrator"]), (["阿明", "小李"], "阿明"))  # the first voice narrates
        self.assertEqual(self.client.post("/api/bank/narrator", json={"voice": "小李"}).json()["narrator"], "小李")
        self.assertEqual(self.client.post("/api/bank/narrator", json={"voice": "nobody"}).status_code, 404)
        lines = self.client.post("/api/parse", json={"text": "天黑了。“走吧。”他说。"}).json()["lines"]
        self.assertEqual({l["voice"] for l in lines}, {"小李"})  # narration and unknown speakers use the bank's narrator
        self.assertEqual(self.client.post("/api/tts", json={"text": "天黑了。", "voice": "NARRATOR"}).status_code, 200)  # an old line list still speaks
        self.assertTrue(os.path.isdir(os.path.join(self.ws, "studio/banks/我的声音库/voices")))
        # back in the default bank nothing of that is there
        self.assertEqual(self.client.post("/api/bank", json={"name": "default"}).json()["bank"]["current"], "default")
        self.assertEqual({v["name"] for v in self.client.get("/api/info").json()["voices"]}, {"NARRATOR", "阿明"})
        self.assertFalse(os.path.exists(os.path.join(self.ws, "studio/custom/voices.json")))
        self.assertEqual(self.client.post("/api/bank", json={"name": "nope"}).status_code, 404)
        self.assertEqual(self.client.post("/api/banks", json={"name": "a/b"}).status_code, 400)
        self.assertEqual(self.client.post("/api/banks", json={"name": "我的声音库"}).status_code, 400)

    def test_a_bank_is_saved_to_a_file_loaded_again_and_deleted(self):
        self.client.post("/api/banks", json={"name": "one"})
        self.wait(self.upload("老周", n=2, gender="男", about="老船长").json()["job"])
        saved = self.client.get("/api/bank/export")
        self.assertEqual((saved.status_code, saved.headers["content-type"]), (200, "application/zip"))
        loaded = self.client.post("/api/banks/import", files={"file": ("one.voicebank.zip", saved.content, "application/zip")}).json()
        self.assertEqual(loaded["bank"]["current"], "one 2")  # a new bank; the name was taken
        v = self.client.get("/api/info").json()["voices"]
        self.assertEqual([(x["name"], x["refs"], x["castable"]) for x in v], [("老周", 2, True)])
        refs = self.client.get("/api/refs", params={"voice": "老周"}).json()
        self.assertTrue(all(r["audio"].startswith("studio/banks/one 2/voices/") for r in refs))
        self.assertEqual(self.client.get(refs[0]["url"]).status_code, 200)  # the clips came along
        self.assertEqual(self.client.post("/api/tts", json={"text": "开船了。", "voice": "老周"}).status_code, 200)
        bad = self.client.post("/api/banks/import", files={"file": ("x.zip", b"not a zip", "application/zip")})
        self.assertEqual((bad.status_code, bad.json()["detail"]), (400, "not a voice-bank file"))
        self.assertEqual(self.client.delete("/api/banks/default").status_code, 400)
        gone = self.client.delete("/api/banks/one 2").json()["bank"]
        self.assertEqual((gone["current"], gone["banks"]), ("default", ["default", "one"]))  # deleting the bank in use falls back to the default
        self.assertFalse(os.path.exists(os.path.join(self.ws, "studio/banks/one 2")))
        # the audiobook bank can be saved too: its voices are then ordinary voices of the loaded bank (clips without audio are left out)
        self.assertEqual(self.client.get("/api/bank/export").status_code, 200)

    # ---------------- recordings with several speakers
    def split(self, filename="talk.wav", **form):
        with open(self.wav, "rb") as f:
            return self.client.post("/api/voices/split", data=form, files=[("files", (filename, f, "audio/wav"))])

    def wait_split(self, job):
        for _ in range(500):
            st = self.client.get(f"/api/voices/split/{job}").json()
            if st["state"] != "running":
                return st
            time.sleep(0.02)
        self.fail("the speakers were not found in time")

    def test_speakers_of_a_recording_become_voices_once_they_are_named(self):
        job = self.split().json()["job"]
        st = self.wait_split(job)
        self.assertEqual((st["state"], [x["id"] for x in st["speakers"]], st["speakers"][0]["seconds"]), ("choose", ["S01", "S02"], 3.0))
        self.assertEqual(self.client.get(st["speakers"][0]["sample"]).status_code, 200)  # a sample of each speaker can be played
        self.assertNotIn("spans", st)
        self.assertEqual(self.client.post(f"/api/voices/split/{job}", json={}).status_code, 400)  # nobody named
        self.assertEqual(self.client.post(f"/api/voices/split/{job}", json={"S01": "OTHER"}).status_code, 400)  # a reserved name
        self.assertEqual(self.client.post(f"/api/voices/split/{job}", json={"S01": "甲", "S02": "甲"}).status_code, 400)
        self.assertEqual(self.client.post(f"/api/voices/split/{job}", json={"S09": "甲"}).status_code, 400)
        self.assertEqual(self.client.post(f"/api/voices/split/{job}", json={"S01": {"name": "老王", "gender": "M"}}).status_code, 400)  # not a listed gender
        # a speaker can come with gender, age and a sentence about them (the voice card); the second speaker is skipped
        self.assertTrue(self.client.post(f"/api/voices/split/{job}", json={"S01": {"name": "老王", "gender": "male", "age": "old", "about": ""}, "S02": " "}).json()["ok"])
        done = self.wait_split(job)
        self.assertEqual((done["state"], done["result"]), ("done", {"voices": [{"voice": "老王", "clips": 1}], "errors": []}))
        names = [v["name"] for v in self.client.get("/api/info").json()["voices"]]
        self.assertIn("老王", names)
        self.assertEqual(self.client.post("/api/tts", json={"text": "你好。", "voice": "老王"}).status_code, 200)
        self.assertFalse(os.listdir(os.path.join(self.ws, "studio/custom/uploads")))  # nothing of the upload is kept
        self.assertEqual(self.client.post(f"/api/voices/split/{job}", json={"S01": "again"}).status_code, 404)  # already used

    def test_speakers_that_cannot_be_found_or_are_not_wanted(self):
        st = self.wait_split(self.split("alone.wav").json()["job"])
        self.assertEqual((st["state"], st["error"]), ("failed", "no speaker has 10 s of speech of their own (1 voice(s) heard)"))
        job = self.split(speakers="1").json()["job"]
        self.assertEqual(len(self.wait_split(job)["speakers"]), 1)  # the number of speakers can be given
        second = self.split().json()["job"]  # a new upload replaces one whose speakers were never named
        self.assertEqual(self.client.get(f"/api/voices/split/{job}").status_code, 404)
        self.wait_split(second)
        self.assertTrue(self.client.delete(f"/api/voices/split/{second}").json()["ok"])
        self.assertFalse(os.listdir(os.path.join(self.ws, "studio/custom/uploads")))
        self.assertEqual(self.client.get("/api/voices/split/nope").status_code, 404)

    # ---------------- a bank from an audiobook
    def build(self, name, n=2, **form):
        files = [("files", (f"{k + 1}.wav", open(self.wav, "rb"), "audio/wav")) for k in range(n)]
        try:
            return self.client.post("/api/banks/build", data={"name": name, **form}, files=files or None)
        finally:
            for _, (_, f, _) in files:
                f.close()

    def wait_build(self):
        for _ in range(500):
            st = self.client.get("/api/banks/build").json()
            if st["state"] != "running":
                return st
            time.sleep(0.02)
        self.fail("the bank build did not finish")

    def test_an_audiobook_becomes_a_new_bank(self):
        self.assertEqual(self.client.get("/api/banks/build").json(), {"state": "none", "unfinished": []})
        self.client.post("/api/tts", json={"text": "你好。", "voice": "阿明"})
        self.assertTrue(self.client.get("/api/progress").json()["status"]["loaded"])
        self.assertTrue(self.build("新书").json()["ok"])
        self.assertFalse(self.client.get("/api/progress").json()["status"]["loaded"])  # the speech model made room for the build
        st = self.wait_build()
        self.assertEqual((st["state"], st["result"]["voices"], st["result"]["clips"], st["unfinished"]), ("done", 2, 2, []))
        self.assertFalse(os.path.exists(os.path.join(self.ws, "studio/builds/新书")))  # uploads and scratch files are gone
        self.assertEqual(self.client.get("/api/banks").json()["banks"], ["default", "新书"])
        self.assertEqual(self.client.get("/api/banks").json()["current"], "default")  # the bank in use is not changed behind the user's back
        self.client.post("/api/bank", json={"name": "新书"})
        info = self.client.get("/api/info").json()
        self.assertEqual(([v["name"] for v in info["voices"]], info["narrator"]), (["NARRATOR", "角色2"], "NARRATOR"))
        self.assertEqual(self.client.post("/api/tts", json={"text": "你好。", "voice": "角色2"}).status_code, 200)
        self.assertEqual(self.build("新书").status_code, 400)  # the name is taken now
        self.assertEqual(self.build("a/b").status_code, 400)
        self.assertEqual(self.build("nothing", n=0).status_code, 400)  # no recordings and nothing to continue
        self.assertEqual(self.build("x", n=0, folder="/no/such/folder").status_code, 400)
        folder = os.path.join(self.ws, "book")  # a folder on this machine instead of an upload
        os.makedirs(folder)
        shutil.copyfile(self.wav, os.path.join(folder, "01.wav"))
        self.assertTrue(self.build("from folder", n=0, folder=folder).json()["ok"])
        self.assertEqual(self.wait_build()["result"]["voices"], 1)

    def test_a_bank_build_can_be_stopped_continued_and_discarded(self):
        self.assertTrue(self.build("slow book").json()["ok"])
        self.assertEqual(self.client.post("/api/tts", json={"text": "你好。", "voice": "阿明"}).status_code, 409)  # the GPU is taken
        self.assertEqual(self.upload("老周").status_code, 409)
        self.assertEqual(self.client.post("/api/banks", json={"name": "other"}).status_code, 409)
        self.assertEqual(self.build("second").status_code, 409)
        self.assertTrue(self.client.post("/api/banks/build/cancel").json()["cancelled"])
        st = self.wait_build()
        self.assertEqual((st["state"], st["unfinished"]), ("cancelled", ["slow book"]))
        self.assertEqual(self.client.post("/api/tts", json={"text": "你好。", "voice": "阿明"}).status_code, 200)
        self.assertTrue(self.build("slow book", n=0).json()["ok"])  # continue: no recordings needed again
        self.assertEqual(self.wait_build()["state"], "done")
        self.assertIn("slow book", self.client.get("/api/banks").json()["banks"])
        self.build("bad book")
        st = self.wait_build()
        self.assertEqual((st["state"], st["error"], st["unfinished"]), ("failed", "finding the characters (LLM): tag stopped with exit code 1", ["bad book"]))
        self.assertEqual(self.client.delete("/api/banks/build/bad book").json(), {"ok": True, "unfinished": []})
        self.assertFalse(os.path.exists(os.path.join(self.ws, "studio/builds/bad book")))
        self.assertEqual(self.client.delete("/api/banks/build/bad book").status_code, 404)
        self.assertFalse(self.client.post("/api/banks/build/cancel").json()["cancelled"])  # nothing is running


if __name__ == "__main__":
    unittest.main()


class WatchParentTest(unittest.TestCase):
    def test_the_studio_hears_when_the_app_that_started_it_ends(self):
        import subprocess

        from kakapo.studio.server import watch_parent

        app = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.6)"])
        ended = threading.Event()
        watch_parent(app.pid, ended.set, every=0.1)
        self.assertFalse(ended.wait(0.3))  # still running
        app.wait()
        self.assertTrue(ended.wait(5))
