"""The audiobook's lines through speak/1 plugins (services/speak.py), the only way a line is made, with the plugins'
models replaced by stand-ins (tests/plugins_speech): no model is loaded or run.

- the neutral item: speak/1's fields only, and only the controls the manifest says the model has;
- the service against the stand-in workers: the engine's result shape, the cache, the gain, cancel, out of memory, a
  batch, status, unload, idle unload, progress;
- the registry decides, never the model's name; a model with no plugin here fails in one sentence;
- IndexTTS 2.0 and Drama 3 through their plugins: x controls, a target, lines made together;
- the studio's routes: a line, several lines, progress, stop, unload, room for the chat model.
"""
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

import soundfile as sf

from kakapo.tts import engine as te
from kakapo.tts.engine import SpeechEngine
from tests.helpers import WorkspaceCase, clip
from tests.plugins_speech import host

ROOT = Path(__file__).resolve().parent.parent
PLUGINS = ROOT / "src" / "kakapo" / "plugins"
RESULT_KEYS = {"path", "ref", "delivery", "cached", "secs", "energy", "dur", "pace", "mood_by_model", "continued", "more_refs"}

try:
    import fastapi  # noqa: F401
    import httpx  # noqa: F401

    HAVE_WEB = True
except ImportError:
    HAVE_WEB = False


def write_wav(path, seconds, sr=24000):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"\x00\x01" * int(seconds * sr))


class Stand(WorkspaceCase):
    """A workspace with a bank, and engines whose speech service runs the stand-in plugins."""

    def setUp(self):
        super().setUp()
        self._plug = tempfile.TemporaryDirectory()
        self.plugdir = self._plug.name
        self.log = os.path.join(self.ws, "asked.jsonl")
        self.write_json("clone/bank/bank.json", {
            "W": [clip("n"), clip("s1", emotion="sad", text="这是一句完整的话。", dur=6.0), clip("h", text="慢慢地说的那一句。"),
                  clip("nt", text=""), clip("m1", own_sim=0.95, ep="e2"), clip("m2", own_sim=0.92, ep="e3"), clip("m3", own_sim=0.91, quality=3.0),
                  clip("e", text="A whole sentence.", dur=4.0)],
            "V": [clip("v1", text="我们走吧。", dur=5.0)],
            "NARRATOR": [clip("r1")]})
        self.write_json("studio/lexicon.json", {"entries": [{"written": "阿明", "spoken": "阿鸣"}]})

    def tearDown(self):
        self._plug.cleanup()
        super().tearDown()

    def engine(self, version, attach=True, **env):
        e = SpeechEngine(version=version, idle_unload_s=0)
        self.addCleanup(e.close)
        if attach:
            host.attach(e, self.plugdir, log=self.log, **env)
        return e

    def asked(self):
        """The native requests the stand-in models were given, in order (a batch's lines each with "together": n)."""
        if not os.path.exists(self.log):
            return []
        got = []
        with open(self.log, encoding="utf-8") as f:
            for a in map(json.loads, f):
                if "req" in a:
                    got.append(a)
                elif "together" in a:
                    got += [{"req": r, "out": o, "together": a["batch"]} for r, o in zip(a["together"], a["outs"])]
        return got


# ---------------------------------------------------------------- the neutral item
class ItemTest(Stand):
    def test_the_item_is_neutral(self):
        """The item carries speak/1's fields only, with speak/1's mood names, and no control the manifest says the model
        lacks; the strength only beside a direction."""
        e = self.engine("drama3")
        e.speech.pool.settings = lambda plugin: {}
        pl = e.plugin()
        it = e.speech.plan(pl, "走吧。", "W", emotion="fearful", emotion2="surprised", mood_mix=0.3, delivery_id="h", sound="sigh", take=1)["item"]
        self.assertEqual(set(it), {"text", "lang", "seed", "voice", "direction"})
        self.assertEqual(it["direction"]["mood"], {"primary": "fear", "secondary": "surprise", "mix": 0.3})
        self.assertNotIn("exemplar", it["direction"])  # Drama 3's manifest: exemplar = "none"
        self.assertEqual((it["seed"], it["lang"], it["direction"]["strength"]), (7919, "zh", e.direction))
        plain = e.speech.plan(pl, "阿明走吧。", "W")["item"]
        self.assertEqual((plain["direction"], plain["text"]), ({}, "阿鸣走吧。"))  # the book's lexicon, respelt by the host
        vox = self.engine("voxcpm2")
        vox.speech.pool.settings = lambda plugin: {}
        it = vox.speech.plan(vox.plugin(), "走吧。", "W", delivery_id="h")["item"]
        self.assertEqual(it["direction"]["exemplar"]["text"], "慢慢地说的那一句。")
        self.assertTrue(os.path.isabs(it["direction"]["exemplar"]["audio"]))


# ---------------------------------------------------------------- which plugin
class RegistryTest(Stand):
    def test_the_registry_decides_and_a_model_with_no_plugin_here_says_so(self):
        vox, drama, ix = self.engine("voxcpm2"), self.engine("drama3"), self.engine("2.0")
        self.assertEqual((vox.plugin().id, drama.plugin().id, ix.plugin().id), ("openbmb.voxcpm2", "fishaudio.drama3", "indexteam.indextts2"))
        # on a backend where Drama 3 has no variant, nothing makes its lines: one sentence, no other way
        e = self.engine("drama3", attach=False)
        from kakapo.services.speak import SpeakService

        e._speech = SpeakService(e, registry=host.registry(self.plugdir, backend="cpu"), pool=vox.speech.pool)
        for call in (e.plugin, lambda: e.synth("走吧。", "W")):
            with self.assertRaises(ValueError) as said:
                call()
            self.assertEqual(str(said.exception), "Fish Audio Drama 3 could not start here: choose another speech model under Models")
        self.assertEqual(e.model_name, "Fish Audio Drama 3")  # still named by its plugin

    def test_a_missing_linux_library_is_named_with_how_to_install_it(self):
        from kakapo.services.speak import cannot

        why = "audio.cpp's server stopped as it started: /x/audiocpp_server: error while loading shared libraries: libgomp.so.1: cannot open shared object file: No such file or directory"
        self.assertEqual(cannot("Kokoro 82M", why), "Kokoro 82M needs libgomp1, a system library: install it (on Ubuntu or Debian: "
                                                    "sudo apt install libgomp1), then restart Kakapo")
        self.assertEqual(cannot("Kokoro 82M", "no env"), "Kokoro 82M could not start here: choose another speech model under Models")
        e = self.engine("drama3")
        plugin = e.plugin()
        with self.assertRaises(ValueError):
            e.speech._unavailable(plugin, why)
        with self.assertRaises(ValueError) as said:  # the next line says it too
            e.plugin()
        self.assertIn("sudo apt install libgomp1", str(said.exception))

    def test_one_lane(self):
        e = self.engine("drama3")
        self.assertIs(e.speech.pool.gpu, e.lock)
        default = SpeechEngine(version="drama3", idle_unload_s=0)
        self.addCleanup(default.close)
        self.assertIs(default.speech.pool.gpu, default.lock)


# ---------------------------------------------------------------- the service against the stand-in workers
class ServiceTest(Stand):
    def test_a_line_has_the_engines_result_and_is_cached(self):
        for version in ("voxcpm2", "drama3"):
            e = self.engine(version)
            r = e.synth("我走了。", "W", instruct="稍慢，声音低沉", sound="sigh")
            self.assertEqual(set(r), RESULT_KEYS)
            self.assertFalse(r["cached"])
            self.assertTrue(os.path.basename(r["path"]).startswith("sp_") and os.path.isfile(r["path"]))
            self.assertAlmostEqual(r["dur"], sf.info(r["path"]).duration, 2)
            self.assertEqual((r["mood_by_model"], r["delivery"], r["energy"], r["pace"]), ("稍慢，声音低沉", None, 0.0, None))
            self.assertEqual(r["ref"]["id"], "m3")  # the voice's standing clip (the cleanest typical one)
            if version == "drama3":
                self.assertEqual([m["id"] for m in r["more_refs"]], ["m1", "m2"])  # Voice clips: 3
            n = len(self.asked())
            again = e.synth("我走了。", "W", instruct="稍慢，声音低沉", sound="sigh")
            self.assertEqual((again["cached"], again["path"], len(self.asked())), (True, r["path"], n))
            louder = e.synth("我走了。", "W", instruct="稍慢，声音低沉", sound="sigh", gain_db=3.0)  # a gain alone: no new line
            self.assertEqual((louder["cached"], len(self.asked())), (True, n))
            self.assertTrue(louder["path"].endswith("_g+3.0L.wav") and os.path.isfile(louder["path"]))
            with open(r["path"][:-4] + ".json", encoding="utf-8") as f:
                rec = json.load(f)
            self.assertEqual((rec["plugin"], rec["version"], rec["variant"]), (e.plugin().id, "1.0.0", e.plugin().variant.name))
            self.assertEqual(rec["item"]["voice"]["refs"][0]["audio"], "/nowhere/m3.wav")  # as the bank names it
            self.assertIn("sample_rate", rec["settings"])  # the worker's reported settings are in the key
            # a take is another line; the clip a deleted voice leaves takes its lines with it (clips.jsonl)
            e.synth("我走了。", "W", take=1)
            self.assertGreater(e.forget_clips(["/nowhere/m3.wav"]), 2)
            self.assertFalse(os.path.exists(r["path"]) or os.path.exists(louder["path"]))

    def test_vox_continues_from_a_delivery_clip(self):
        e = self.engine("voxcpm2")
        r = e.synth("我走了。", "W", delivery_id="h")
        self.assertEqual((r["delivery"]["id"], r["continued"]), ("h", True))
        r = e.synth("我走了。", "W", delivery_id="nt")  # no words: nothing to continue from
        self.assertEqual((r["delivery"], r["continued"]), (None, False))
        self.assertIsNone(e.synth("我走了。", "W", delivery_id="h", use_cache=True)["mood_by_model"])
        self.assertEqual(e.synth("我走了。", "W", delivery_id="h")["delivery"]["id"], "h")  # read back from the take's record

    def test_drama3_needs_the_clips_words_before_anything_starts(self):
        e = self.engine("drama3")
        with self.assertRaises(ValueError):
            e.synth("走吧。", "W", ref_id="nt")
        self.assertEqual(e.status()["loaded"], False)

    def test_a_line_that_went_on_talking_is_made_again_once_by_the_plugin(self):
        e = self.engine("drama3", VS_STANDIN_LONG="0")
        r = e.synth("我走了。", "W")
        self.assertLess(r["dur"], 10)
        self.assertEqual([a["req"]["seed"] for a in self.asked()], [0, 104729])  # the plugin's retry, not the host's too
        with open(r["path"][:-4] + ".json", encoding="utf-8") as f:
            self.assertEqual(json.load(f)["flags"], ["retried_runaway"])

    def test_cancel_stops_the_line_and_keeps_nothing(self):
        e = self.engine("voxcpm2", VS_STANDIN_DELAY="0.2")
        box = {}

        def go():
            try:
                box["out"] = e.synth("这是一句为了被取消而写得很长的话。" * 6, "W", job="j7")
            except BaseException as ex:
                box["err"] = ex

        t = threading.Thread(target=go)
        t.start()
        t0 = time.time()
        while not (e.progress and e.progress.get("frac", 0) > 0) and time.time() - t0 < 20:
            time.sleep(0.02)
        self.assertEqual(e.progress["job"], "j7")
        self.assertTrue(e.status()["busy"])
        self.assertTrue(e.cancel())
        t.join(15)
        self.assertIsInstance(box.get("err"), te.Cancelled)
        self.assertEqual([f for f in os.listdir(e.cache) if f.endswith(".wav")], [])
        self.assertFalse(e.cancel())  # nothing being made
        self.assertEqual(e.status()["cancelled"], 1)
        self.assertFalse(e.synth("走吧。", "W")["cached"])  # the worker goes on

    def test_out_of_memory_is_retried_once_on_a_fresh_worker(self):
        e = self.engine("voxcpm2", VS_STANDIN_OOM=os.path.join(self.ws, "oom.marker"))
        r = e.synth("oom then fine", "W")
        self.assertFalse(r["cached"])
        self.assertEqual((e.status()["oom_retries"], e.status()["loads"]), (1, 2))

    def test_a_batch_is_one_run_and_fails_whole(self):
        for version in ("voxcpm2", "drama3"):
            e = self.engine(version)
            e.synth("第一句。", "W")  # made before: cached in the batch
            runs = e.status()["runs"]
            items = [dict(text="第一句。", voice="W"), dict(text="第二句。", voice="W", emotion="sad"), dict(text="第三句。", voice="V", gain_db=2.0),
                     dict(text="第二句。", voice="W", emotion="sad", gain_db=-3.0)]
            rs = e.synth_many(items, job="b1")
            self.assertEqual([set(r) for r in rs], [RESULT_KEYS] * 4)
            self.assertEqual([r["cached"] for r in rs], [True, False, False, False])
            self.assertEqual(e.status()["runs"], runs + 1)  # one run for the two lines not in the cache
            self.assertEqual(rs[1]["dur"], rs[3]["dur"])  # the same line once, at two loudnesses
            self.assertTrue(rs[2]["path"].endswith("_g+2.0L.wav") and os.path.isfile(rs[2]["path"]))
            self.assertEqual(rs[1]["ref"]["id"], "s1")  # a clip of the line's mood (mood_matched)
            self.assertTrue(all(r["secs"] >= 0 for r in rs))
            again = e.synth_many(items)
            self.assertTrue(all(r["cached"] for r in again))
            # a line that fails fails the run, and none of its lines is kept
            before = sorted(os.listdir(e.cache))
            with self.assertRaises(ValueError):
                e.synth_many([dict(text="第四句。", voice="W"), dict(text="fail 这句", voice="W")])
            self.assertEqual(sorted(os.listdir(e.cache)), sorted(set(before) | {"clips.jsonl"}))
            self.assertFalse(e.synth("第四句。", "W")["cached"])

    def test_status_unload_and_idle_unload_are_the_plugin_workers(self):
        e = self.engine("drama3")
        self.assertEqual((e.status()["loaded"], e.loaded, e.status()["busy"]), (False, False, False))
        e.synth("走吧。", "W")
        st = e.status()
        self.assertEqual((st["loaded"], st["generations"], st["loads"]), (True, 1, 1))
        self.assertIsNotNone(st["gpu_mb"])
        self.assertTrue(e.loaded)
        e.unload()
        self.assertFalse(e.status()["loaded"])
        e.idle_unload_s = 0.3  # the studio's "Unload when idle", changed while it runs
        e.synth("再走吧。", "W")
        t0 = time.time()
        while e.status()["loaded"] and time.time() - t0 < 15:
            time.sleep(0.1)
        self.assertEqual((e.status()["loaded"], e.status()["idle_unloads"]), (False, 1))

    def test_switching_the_model_unloads_the_plugin_worker(self):
        e = self.engine("drama3")
        e.synth("走吧。", "W")
        drama = e.plugin()
        e.set_version("voxcpm2")
        self.assertFalse(e.speech.status(drama)["loaded"])
        self.assertEqual(e.plugin().id, "openbmb.voxcpm2")

    def test_incomplete_batch_never_publishes_the_first_line(self):
        e = self.engine("voxcpm2")

        def incomplete(plugin, op, items, **kwargs):
            sf.write(items[0]["out"], [0.0] * 800, 16000)
            return {"items": [{"ok": True, "audio": {"dur": 0.05}} for _ in items]}

        with mock.patch.object(e.speech.pool, "run", side_effect=incomplete):
            with self.assertRaisesRegex(ValueError, "complete audio"):
                e.synth_many([dict(text="第一句。", voice="W"), dict(text="第二句。", voice="W")])
        self.assertFalse(list(Path(e.cache).glob("sp_*")))
        self.assertFalse(list(Path(e.cache).glob(".speech-*")))

    def test_targets_and_the_usual_level_go_through_the_plugin(self):
        e = self.engine("voxcpm2")
        with mock.patch.object(te, "measure", lambda path: {"f0": 200.0, "level": -20.0}):
            r = e.synth_target("走吧。", "W", volume=3.0)
        self.assertEqual(set(r) - {"reached"}, RESULT_KEYS)
        self.assertEqual((r["reached"]["via"], r["reached"]["volume_target"]), ("gain", 3.0))
        self.assertTrue(r["path"].endswith("_g+3.0L.wav"))
        self.assertTrue(all(os.path.basename(a["out"]).startswith("sp_") for a in self.asked()))


# ---------------------------------------------------------------- IndexTTS 2.0 through its plugin
try:
    TIP = __import__("tests.test_indextts_plugin", fromlist=["L"])
except unittest.SkipTest:
    TIP = None
IX_PLUGIN = "indexteam.indextts2"


@unittest.skipIf(TIP is None, "requires the optional IndexTTS integration package")
class IndexStand(WorkspaceCase):
    """A bank with a voice of 20 measured clips (V, its energy axis) and one without (W), as test_indextts_plugin's."""

    def setUp(self):
        super().setUp()
        self._plug = tempfile.TemporaryDirectory()
        self.addCleanup(self._plug.cleanup)
        self.log = os.path.join(self.ws, "asked.jsonl")
        refs = [clip(f"c{k}", f0=90 + 10 * k, loud=-30 + k, own_sim=0.9 + 0.001 * k) for k in range(20)]
        for r in refs:
            r["dur"] = 5.0
        self.write_json("clone/bank/bank.json", {"V": refs + [clip("h", text="the delivery clip's words")], "W": [clip("w1"), clip("w2")]})

    def engine(self, attach=True, **env):
        e = SpeechEngine(version="2.0", idle_unload_s=0)
        self.addCleanup(e.close)
        if attach:
            host.attach(e, self._plug.name, log=self.log, **env)
        return e


class IndexItemTest(IndexStand):
    def test_the_manifest_decides_what_goes_in_x(self):
        e = self.engine()
        e.speech.pool.settings = lambda plugin: {}
        pl = e.plugin()
        plain = e.speech.plan(pl, "走吧。", "V")["item"]
        self.assertEqual(plain["direction"], {})  # an ordinary line sends none of IndexTTS's own controls
        self.assertEqual(plain["seed"], e.seed)
        self.assertEqual(e.speech.plan(pl, "走吧。", "V", take=3)["item"]["seed"], e.seed)  # takes = "none": the old seed
        it = e.speech.plan(pl, "走吧。", "V", speed=1.0, hold=1.0, delivery_alpha=0.5, energy=0.0, offset_relative=False)["item"]
        self.assertEqual(it["direction"], {})  # the defaults the manifest names are not sent
        x = e.speech.plan(pl, "走吧。", "V", speed=1.2, hold=2.0)["item"]["direction"]["x"][IX_PLUGIN]
        self.assertEqual(x, {"speed": 1.2, "hold": 2.0})  # no bank: neither energy nor a target asks for it
        x = e.speech.plan(pl, "走吧。", "V", energy=1.0)["item"]["direction"]["x"][IX_PLUGIN]
        self.assertEqual(set(x), {"energy", "bank"})
        facts = lambda b: {"own": [{k: c.get(k) for k in ("audio", "f0", "loud", "dur")} for c in b["own"]],
                           "voices": [[{k: c.get(k) for k in ("audio", "f0", "loud", "dur")} for c in v] for v in b["voices"]]}
        self.assertEqual(x["bank"], facts(TIP.x_bank(e, "V")))  # each clip as the manifest says: {audio, f0, loud, dur}
        keyed = e.speech.plan(pl, "走吧。", "V", energy=1.0)["keyed"]["direction"]["x"][IX_PLUGIN]["bank"]["own"][0]["audio"]
        self.assertEqual(keyed, "/nowhere/c0.wav")  # the key holds the bank's names, not this workspace's paths
        # VoxCPM2's manifest declares no [op.x]: the same arguments send nothing
        vox = SpeechEngine(version="voxcpm2", idle_unload_s=0)
        self.addCleanup(vox.close)
        host.attach(vox, self._plug.name)
        vox.speech.pool.settings = lambda plugin: {}
        self.assertNotIn("x", vox.speech.plan(vox.plugin(), "走吧。", "V", speed=1.2, energy=1.0)["item"]["direction"])


class IndexServiceTest(IndexStand):
    def test_a_line_and_a_run_through_the_plugin(self):
        e = self.engine()
        r = e.synth("今天天气很好。", "V", emotion="sad")
        self.assertEqual(set(r), RESULT_KEYS)
        self.assertTrue(os.path.basename(r["path"]).startswith("sp_"))
        self.assertEqual((r["mood_by_model"], r["delivery"], r["energy"]), ("sad", None, 0.0))
        self.assertTrue(e.synth("今天天气很好。", "V", emotion="sad")["cached"])
        rs = e.synth_many([dict(text=f"第{k}句话。", voice="V") for k in range(3)] + [dict(text="第一句话。", voice="W", energy=1.0)])
        self.assertEqual([x["cached"] for x in rs], [False] * 4)
        with open(self.log, encoding="utf-8") as f:
            asked = [json.loads(x) for x in f]
        many = [a for a in asked if "many" in a]
        self.assertEqual([len(a["many"]) for a in many], [4])  # one run, its lines sharing the token loop
        self.assertEqual(many[0]["many"][3]["energy"], 1.0)  # W borrows V's axis, from the bank the host sent

    def test_a_worker_that_cannot_start_says_so_in_one_sentence(self):
        broken = Path(self._plug.name) / "broken"
        reg = host.registry(broken)
        (broken / IX_PLUGIN / "worker.py").write_text("raise SystemExit(3)\n")
        e = self.engine(attach=False)
        from kakapo.services.speak import SpeakService

        e._speech = SpeakService(e, registry=reg)
        self.assertEqual(e.plugin().id, IX_PLUGIN)
        sentence = "IndexTTS 2.0 could not start here: choose another speech model under Models"
        with self.assertRaises(ValueError) as said:
            e.synth("走吧。", "V")
        self.assertEqual(str(said.exception), sentence)
        self.assertIn(IX_PLUGIN, e.speech.unavailable)
        with self.assertRaises(ValueError) as said:  # and the next lines too, without trying again
            e.synth_many([dict(text="再走吧。", voice="V")])
        self.assertEqual(str(said.exception), sentence)
        e.speech.refresh()  # a plugin replaced: tried again
        self.assertEqual(e.speech.unavailable, {})


class IndexSteeringTest(IndexStand):
    """synth_target through the service, line after line, on test_indextts_plugin's fake model (the plugin's stand-in
    measures its takes with the same formula): the plugin steers, the host applies the gain it chose."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, {"VS_STANDIN_FAKE_MODEL": "1"})
        patch.start()
        self.addCleanup(patch.stop)

    def measured(self, path):
        """The fake model's level of the take the plugin chose, at the gain the host applied."""
        base = re.sub(r"_g[+-]\d+\.\dL\.wav$", ".wav", path)
        with open(base[:-4] + ".json", encoding="utf-8") as f:
            got = json.load(f)["reached"]
        return {"f0": None, "level": got["level"] + TIP.gained(path)}

    def engine_(self, adapter=False):
        e = self.engine()
        e.direction = 0.8
        if adapter:
            ad = os.path.join(self.ws, "work/models/speech_mlx", "2.0", "adapter_pitch.safetensors")
            os.makedirs(os.path.dirname(ad))
            open(ad, "wb").close()
            os.environ["VS_STANDIN_ADAPTER"] = ad
            self.addCleanup(os.environ.pop, "VS_STANDIN_ADAPTER", None)
        return e

    def memos(self, folder):
        return set(Path(folder).glob("target_*.json"))

    def go(self, e, text, pitch=None, volume=None, **kw):
        cache = Path(self.ws) / "work" / "plugin_cache" / IX_PLUGIN / "cache"
        before = self.memos(cache)
        with mock.patch.object(te, "measure", self.measured):
            n = e.synth_target(text, "V", pitch=pitch, volume=volume, **kw)
        (memo,) = self.memos(cache) - before
        tries = json.loads(memo.read_text())["tries"]
        got = n["reached"]
        self.assertEqual((got["tries"], got["pitch_target"], got["volume_target"]), (len(tries), pitch, volume), text)
        self.assertEqual(set(n) - {"reached"}, RESULT_KEYS)
        self.assertTrue(os.path.basename(n["path"]).startswith("sp_"))
        if volume is not None:
            self.assertAlmostEqual(got["volume"], volume, delta=0.11)
        # asked again: from the cache, the same
        with mock.patch.object(te, "measure", self.measured):
            again = e.synth_target(text, "V", pitch=pitch, volume=volume, **kw)
        self.assertEqual((again["reached"], again["path"], again["cached"]), (got, n["path"], True))
        return got

    def test_along_the_energy_axis_line_after_line(self):
        e = self.engine_()
        got = self.go(e, "快跑！", pitch=60, volume=8)
        self.assertGreaterEqual(got["tries"], 2)
        self.assertLessEqual(abs(got["pitch"] - 60), 8)
        self.go(e, "快走吧！", pitch=30, volume=2)  # from the slope the first line taught
        quiet = self.go(e, "嘘。", volume=-6)
        self.assertEqual((quiet["tries"], quiet["energy"]), (1, 0.0))
        self.go(e, "Run, now!", pitch=-20)

    def test_with_the_trained_adapter(self):
        e = self.engine_(adapter=True)
        self.assertEqual(self.go(e, "快跑！", pitch=60, volume=8)["via"], "adapter")
        self.go(e, "慢点。", pitch=-25)

    def test_a_strong_mood_gives_way(self):
        got = self.go(self.engine_(), "别出声。", pitch=-15, volume=-8, emotion="fearful", mood_strength=0.9)
        self.assertIsNotNone(got["mood_strength"])
        self.assertLess(got["mood_strength"], 0.9)

    def test_the_stand_in_measures_with_the_tests_fake_model(self):
        sys.path.insert(0, str(Path(host.HERE)))
        self.addCleanup(sys.path.remove, str(Path(host.HERE)))
        entry = __import__("indextts2_entry")
        for req in ({}, {"energy": 1.5}, {"features": [0.3, 0.1], "emo_vector": [0.1, 0.2]}, {"energy": -1, "emo_vector": [0.5]}):
            self.assertEqual(entry.fake_model(req, 2.0), TIP.fake_model(req, 2.0))


# ---------------------------------------------------------------- Drama 3: lines made together on the plugin path
class Drama3BatchTest(Stand):
    LINES = ("第一句话。", "第二句，慢慢说。", "Third line here.", "第四句。")

    def test_a_batch_is_made_in_groups_of_its_size(self):
        items = [dict(text=t, voice="W", emotion="sad" if k == 1 else None, instruct="紧张" if k == 3 else None) for k, t in enumerate(self.LINES)]
        for batch in (4, 2):
            e = self.engine("drama3")
            e.batch = batch
            if os.path.exists(self.log):
                os.remove(self.log)
            rs = e.synth_many(items)
            self.assertEqual([r["cached"] for r in rs], [False] * 4)
            with open(self.log, encoding="utf-8") as f:
                calls = [a for a in map(json.loads, f) if "together" in a]
            self.assertEqual([(len(c["together"]), c["batch"]) for c in calls], [(batch, batch)] * (4 // batch))
            got = [r["text"] for c in calls for r in c["together"]]
            self.assertEqual(got, ["第一句话。", "[slightly sad] 第二句，慢慢说。", "Third line here.", "[稍微紧张] 第四句。"])  # the usual strength: a step down
            self.assertFalse([a for a in self.asked() if "together" not in a])  # none made alone
            for f in os.listdir(e.cache):  # the next batch size makes them again
                if f.startswith("sp_"):
                    os.remove(os.path.join(e.cache, f))

    def test_the_batch_is_not_part_of_a_lines_key(self):
        e = self.engine("drama3")
        e.speech.pool.settings = lambda plugin: {}
        keys = set()
        for batch in (1, 2, 8):
            e.batch = batch
            p = e.speech.plan(e.plugin(), "走吧。", "W")
            keys.add(p["key"])
            self.assertEqual((p["run_options"]["batch"], p["options"]), (batch, {"refs": e.ref_clips}))
        self.assertEqual(len(keys), 1)

    def test_a_line_of_a_batch_that_went_on_talking_is_made_again_alone(self):
        e = self.engine("drama3", VS_STANDIN_LONG="7919")
        e.batch = 4
        rs = e.synth_many([dict(text="一。", voice="W"), dict(text="二。", voice="W", take=1), dict(text="三。", voice="W")])
        asked = self.asked()
        self.assertEqual([(a["req"]["seed"], "together" in a) for a in asked], [(0, True), (7919, True), (0, True), (7919 + 104729, False)])
        self.assertLess(rs[1]["dur"], 10)
        with open(rs[1]["path"][:-4] + ".json", encoding="utf-8") as f:
            self.assertEqual(json.load(f)["flags"], ["retried_runaway"])

    def test_batch_one_makes_them_one_at_a_time(self):
        e = self.engine("drama3")
        e.batch = 1
        e.synth_many([dict(text=t, voice="W") for t in self.LINES])
        self.assertEqual([("together" in a) for a in self.asked()], [False] * 4)


# ---------------------------------------------------------------- the studio's routes with the plugin path
@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class StudioPluginTest(Stand):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import jobs_api, server

        self.server = server
        self.engine = self.engine_("drama3")
        self.llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        self.llm.start()
        seen = {}
        mount = jobs_api.mount
        with mock.patch.object(jobs_api, "mount", lambda *a, **k: seen.setdefault("ex", mount(*a, **k))):
            self.client = TestClient(server.create_app(self.engine))
        self.executor = seen["ex"]

    def engine_(self, version):
        return self.engine(version)

    def tearDown(self):
        self.client.close()
        self.llm.stop()
        super().tearDown()

    def test_one_pool_for_plan_jobs_and_lines(self):
        self.assertIs(self.executor.pool, self.engine.speech.pool)

    def test_a_line_several_lines_progress_and_unload(self):
        w = self.client.post("/api/tts", json={"text": "我走了。", "voice": "W", "words": "稍慢，声音低沉", "sound": "sigh"}).json()
        self.assertEqual(w["composed"]["words"], "稍慢，声音低沉")
        self.assertEqual((w["ref_id"], [m["id"] for m in w["more_refs"]], w["mood_by_model"]), ("m3", ["m1", "m2"], "稍慢，声音低沉"))
        self.assertEqual(self.asked()[-1]["req"]["text"], "[稍慢，声音低沉] [sighs] 我走了。")
        st = self.client.get("/api/progress").json()
        self.assertEqual((st["progress"], st["status"]["loaded"]), (None, True))
        lines = [{"text": f"第{k}句话。", "voice": "W", "words": "稍慢" if k == 1 else None} for k in range(3)]
        r = self.client.post("/api/tts_many", json={"lines": lines, "job": "j1"}).json()["lines"]
        self.assertEqual(len(r), 3)
        self.assertEqual(r[1]["composed"]["words"], "稍慢")
        self.assertEqual([a["req"]["text"] for a in self.asked()[-3:]], ["第0句话。", "[稍慢] 第1句话。", "第2句话。"])
        again = self.client.post("/api/tts_many", json={"lines": lines}).json()["lines"]
        self.assertTrue(all(x["cached"] for x in again))
        self.assertEqual(self.client.post("/api/tts", json={"text": "走吧。", "voice": "W", "ref_id": "nt"}).status_code, 400)
        u = self.client.post("/api/unload").json()
        self.assertFalse(u["status"]["loaded"])
        self.assertEqual(self.client.get("/api/info").json()["status"]["loaded"], False)

    def test_stop_from_the_page(self):
        os.environ["VS_STANDIN_DELAY"] = "0.2"
        self.addCleanup(os.environ.pop, "VS_STANDIN_DELAY", None)
        box = {}

        def go():
            box["r"] = self.client.post("/api/tts", json={"text": "这是一句为了被取消而写得很长的话。" * 6, "voice": "W", "job": "p1"})

        t = threading.Thread(target=go)
        t.start()
        t0 = time.time()
        while time.time() - t0 < 20:
            p = self.client.get("/api/progress").json()["progress"]
            if p and p["frac"] > 0:
                break
            time.sleep(0.05)
        self.assertEqual(p["job"], "p1")
        self.assertTrue(self.client.post("/api/cancel").json()["cancelled"])
        t.join(15)
        self.assertEqual((box["r"].status_code, box["r"].json()["detail"]), (409, "cancelled"))

    def test_the_chat_model_gets_room_from_the_plugin_worker(self):
        """Drama 3's plugin worker is a memory resident (27 GB, its manifest): the director's chat model unloads it when
        both do not fit, as it unloads the engine's own worker."""
        self.client.post("/api/tts", json={"text": "我走了。", "voice": "W"})
        self.assertTrue(self.engine.loaded)
        large = mock.patch.object(self.server.llm_builtin, "need_gb", lambda path=None: 20.0)
        with mock.patch("kakapo.memory.budget_gb", lambda: 33.6), large:
            r = self.client.post("/api/direct", json={"lines": [{"label": "W", "voice": "W", "text": "走吧。"}], "nums": [1], "mode": "words"})
        self.assertEqual(r.status_code, 503)
        self.assertFalse(self.engine.loaded)


if __name__ == "__main__":
    unittest.main()
