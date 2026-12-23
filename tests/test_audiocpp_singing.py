"""audio.cpp's singing models found and added from its own families file: singing voice conversion (its svc task, the
studio's convert_voice/1) and a speak family's text-to-singing route as a speech model of its own. The script that
writes the file reads every family by the same rules; no model, download or request to Hugging Face here."""

import json
import shutil
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace

from kakapo import hub, recipes
from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg
from kakapo.runtime import select
from kakapo.services import speak
from tests.test_hub import MAC, SHA, Hub
from tests.test_plugin_setup import HAVE_TOML

AC = "kakapo.audio-cpp"
SCRIPTS = rg.BUNDLED.parents[2] / "scripts"


def gen():
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    import hub_families_audiocpp
    return hub_families_audiocpp


def spec(family, tasks, routes=(), more=(), packages=None, caps=None, repo="o/r"):
    """A model spec as audio.cpp writes one, cut to what the script reads."""
    request = [{"name": "seed"}, *([{"name": "route", "values": list(routes)}] if routes else []), *({"name": n} for n in more)]
    return {"family": family, "display_name": family.title(), "tasks": list(tasks), "languages": ["en"], "status": "supported",
            "category": "voice_conversion", "capabilities": caps or {"svc": ["speaker_reference", "singing"], "tts": ["speaker_reference"]},
            "options": {"request": request},
            "packages": packages or [{"id": f"{family}_q8_0", "default": True, "files": [f"{family.title()}-GGUF/{family}-q8_0.gguf"]}],
            "package_defaults": {"download": {"kind": "huggingface_snapshot", "repo": repo}}}


SINGER = spec("singer", ["music", "svc"], more=["pitch_shift"], caps={"music": ["lyrics"], "svc": ["speaker_reference"]},
              packages=[{"id": "singer_svs_q8_0", "default": True, "files": ["Singer-GGUF/singer-q8_0.gguf"]},
                        {"id": "singer_svs_f16", "files": ["Singer-GGUF/singer-f16.gguf"]},
                        {"id": "singer_svc_q8_0", "files": ["Singer-SVC-GGUF/singer-svc-q8_0.gguf"]},
                        {"id": "singer_svc_f16", "files": ["Singer-SVC-GGUF/singer-svc-f16.gguf"]}])
VOCAL = spec("vocal", ["tts", "svc", "vc"], routes=["zero_shot_tts", "text_to_singing", "style_converted_svc", "style_preserved_svc"],
             more=["duration_sec"])
PLAIN = spec("plain", ["vc", "svc"], routes=["v2_vc", "v1_svc"], more=["semitone_shift"])


@unittest.skipUnless(HAVE_TOML, "needs tomllib")
class Script(unittest.TestCase):
    """The rules the script reads each family's spec by."""

    def test_a_package_named_for_a_task_serves_that_task_only(self):
        g = gen()
        self.assertEqual([p["package"] for p in g.packages(SINGER, ["svc"])], ["singer_svc_q8_0", "singer_svc_f16"])
        self.assertEqual([p["package"] for p in g.packages(SINGER, ["music"])], ["singer_svs_q8_0", "singer_svs_f16"])  # svs: its music
        self.assertEqual(len(g.packages(SINGER)), 4)  # asked for no task: every package, as before
        own = spec("svc_thing", ["svc"], packages=[{"id": "svc_thing_q8_0", "default": True, "files": ["T/t.gguf"]}])
        self.assertEqual([p["package"] for p in g.packages(own, ["svc"])], ["svc_thing_q8_0"])  # its family's own name says nothing

    def test_conversion_rows_take_their_route_pitch_and_package_from_the_spec(self):
        g = gen()
        singer = g.rows(SINGER, {})["convert_voice"]
        self.assertEqual((singer["task"], singer["package"], singer["route"], singer["pitch_as"], singer["clone"], singer["sings"]),
                         ("svc", "singer_svc_q8_0", "", "pitch_shift", True, True))
        self.assertEqual([p["package"] for p in singer["packages"]], ["singer_svc_f16"])
        self.assertEqual((g.rows(VOCAL, {})["convert_voice"]["route"], g.rows(VOCAL, {})["convert_voice"]["pitch_as"]), ("style_preserved_svc", ""))
        plain = g.rows(PLAIN, {})["convert_voice"]
        self.assertEqual((plain["route"], plain["pitch_as"]), ("", "semitone_shift"))  # no route of ROUTES: the program's default for svc
        no_clip = spec("noclip", ["svc"], caps={"svc": ["singing"]})
        self.assertNotIn("convert_voice", g.rows(no_clip, {}))  # convert_voice/1 converts to the voice of a clip

    def test_a_text_to_singing_route_is_a_speech_model_of_its_own_and_speech_stays(self):
        g = gen()
        out = {(k, key): row for k, key, row in g.all_rows(VOCAL, {})}
        speak, sing = out[("speak", "vocal")], out[("speak", "vocal_text_to_singing")]
        self.assertNotIn("family", speak)
        self.assertNotIn("route", speak)  # its own speech, as before
        self.assertEqual((sing["family"], sing["task"], sing["route"], sing["sings"], sing["clone"], sing["package"]),
                         ("vocal", "tts", "text_to_singing", True, True, "vocal_q8_0"))
        self.assertEqual(set(g.rows(VOCAL, {})), {"speak", "convert_voice"})  # rows(): each operation's own row, as before
        lone = spec("lone", ["tts"], routes=["text_to_singing"], caps={"tts": []})
        self.assertNotIn(("speak", "lone_text_to_singing"), {(k, key) for k, key, _ in g.all_rows(lone, {})})  # it sings in a clip's voice

    def test_unseen_family_prefers_task_metadata_and_keeps_capabilities_separate(self):
        other = spec("duet", ["tts", "svc"], routes=["text_to_singing"],
                     caps={"tts": [], "svc": ["speaker_reference"]},
                     packages=[{"id": "duet_q8", "default": True, "files": ["D/default.gguf"]},
                               {"id": "duet_perform", "tasks": ["svc"], "files": ["D/perform.gguf"]},
                               {"id": "duet_svc", "task": "tts", "files": ["D/words.gguf"]}])
        other["options"]["request"].append({"name": "pitch_shift", "type": "float", "min": -3.5, "max": 5})
        rows = {key: row for key, _, row in gen().all_rows(other, {})}
        self.assertEqual(rows["convert_voice"]["package"], "duet_perform")
        self.assertEqual(rows["speak"]["package"], "duet_svc")
        self.assertFalse(rows["speak"]["clone"])
        self.assertNotIn("route", rows["speak"])
        self.assertFalse(rows["convert_voice"]["pitch_integer"])
        self.assertEqual((rows["convert_voice"]["pitch_min"], rows["convert_voice"]["pitch_max"]), (-3.5, 5))

    def test_the_file_calls_each_model_by_a_ref_no_other_model_has(self):
        g = gen()
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        for s in (SINGER, VOCAL, PLAIN):
            (tmp / f"{s['family']}.json").write_text(json.dumps(s))
        t = tomllib.loads(g.table(tmp, "", "0.9.8"))
        self.assertEqual(sorted(t["convert_voice"]), ["plain", "singer", "vocal"])
        self.assertEqual(t["speak"]["vocal"]["ref"], "o/r/Vocal-GGUF")
        self.assertEqual(t["speak"]["vocal_text_to_singing"]["ref"], "o/r/Vocal-GGUF#text_to_singing")
        self.assertEqual(t["convert_voice"]["vocal"]["ref"], "o/r/Vocal-GGUF#svc")  # speech has its folder: a later operation adds its task
        self.assertEqual(t["convert_voice"]["singer"]["ref"], "o/r/Singer-SVC-GGUF")
        self.assertEqual(t["convert_voice"]["plain"]["ref"], "o/r/Plain-GGUF")
        refs = [r["ref"] for kind in t.values() if isinstance(kind, dict) for r in kind.values() if isinstance(r, dict) and "ref" in r]
        self.assertEqual(len(refs), len(set(refs)))


@unittest.skipUnless(HAVE_TOML, "needs tomllib")
class Bundled(unittest.TestCase):
    """The runtime's own families file, written from audio.cpp 0.9.8's specs."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bundled = rg.load(installed=False)
        self.rt = hub.Runtime(self.bundled.get(AC))

    def test_it_lists_conversion_from_its_svc_families(self):
        m = mf.load(rg.BUNDLED / AC)
        self.assertIn(("convert", "convert_voice/1", True), [(x.task, x.contract, x.listed) for x in m.runtime.search])
        fams = self.rt.families("convert_voice/1")
        self.assertEqual({k: (v["package"], v["task"], v.get("route", ""), v.get("pitch_as", "")) for k, v in fams.items()},
                         {"seed_vc": ("seed_vc_mlx_q8_0", "svc", "", "semitone_shift"),
                          "soulx_singer": ("soulx_singer_svc_q8_0", "svc", "", "pitch_shift"),
                          "vevo2": ("vevo2_q8_0", "svc", "style_preserved_svc", "source_shift_steps")})
        self.assertTrue(all("svs" not in p["package"] for p in fams["soulx_singer"]["packages"]))
        self.assertEqual((fams["seed_vc"]["licence"], fams["soulx_singer"]["licence"]), ("GPL-3.0", "Apache-2.0"))
        rows = hub.search("", task="convert", get=Hub(listing=[]), platform=MAC, registry=self.bundled)
        self.assertEqual(sorted(r["family"] for r in rows if r["runtime"] == AC), ["seed_vc", "soulx_singer", "vevo2"])

    def test_vevo2_sings_as_a_speech_model_of_its_own_and_still_speaks(self):
        speak = self.rt.families("speak/1")
        self.assertNotIn("route", speak["vevo2"])
        sing = speak["vevo2_text_to_singing"]
        self.assertEqual((sing["family"], sing["task"], sing["route"], sing["sings"], sing["ref"]),
                         ("vevo2", "tts", "text_to_singing", True, "audio-cpp/audio.cpp-gguf/Vevo2-GGUF#text_to_singing"))
        found = hub.search("vevo2", task="speech", get=Hub(listing=[]), platform=MAC, registry=self.bundled)
        self.assertEqual(sorted(r["family"] for r in found if r["runtime"] == AC), ["vevo2", "vevo2_text_to_singing"])

        by_task = hub.search("singing", task="speech", get=Hub(listing=[]), platform=MAC, registry=self.bundled)
        families = {row["family"] for row in by_task if row["runtime"] == AC}
        self.assertIn("vevo2_text_to_singing", families)
        self.assertNotIn("vevo2", families)

    def test_new_singing_family_offers_a_dedicated_task_and_never_narrates(self):
        model = spec("newbird", ["tts", "svc"], routes=["text_to_singing"])
        (self.tmp / "spec.json").write_text(json.dumps(model))
        table = tomllib.loads(gen().table(self.tmp, "", "test"))
        row = table["speak"]["newbird_text_to_singing"]
        repo = {"id": row["repo"], "sha": SHA, "siblings": [{"rfilename": row["files"][0], "size": 1024}]}
        f = hub._inspect_listed(self.rt, "newbird_text_to_singing", row, "speech", Hub(repo), MAC)
        folder = hub.make(f, self.tmp / f["id"])
        m = mf.load(folder)
        plugin = rg.Plugin(m, m.variants[0], "installed", str(folder))
        self.assertFalse(speak.narrates(plugin))
        self.assertFalse(select.choose("speak/1", ["voice:clone"], [plugin], "personal", "cpu", MAC, 64, {m.id}))
        reg = SimpleNamespace(plugins=lambda: [plugin], get=lambda key: plugin if key == m.id else None,
                              serving=lambda op: [plugin] if m.serves(op) else [])
        task, = recipes.of_plugin(plugin)
        available = {it["id"]: it["available"] for it in recipes.for_project(None, None, reg)}
        self.assertTrue(available[task["id"]])
        self.assertFalse(available["add-speech"])
        self.assertEqual(task["id"], m.id + ":sing-lyrics")
        params = {"lyrics": "Rise and shine", "voice": "recording", "lang": "en"}
        steps, _ = recipes.expand(task, None, params)
        self.assertEqual(steps, [{"op": "speak/1", "plugin": m.id, "args": {"text": params["lyrics"], "lang": "en",
                                                                             "voice": {"refs": ["recording"]}, "start_s": 0.0}}])
        for bad in ({"voice": ""}, {"lyrics": ""}, {"lang": "de"}):
            with self.assertRaises(recipes.RecipeError):
                recipes.expand(task, None, {**params, **bad})

    def test_each_is_added_as_a_model_of_its_operation(self):
        gg = {"id": "audio-cpp/audio.cpp-gguf", "sha": SHA, "gated": False, "tags": [],
              "siblings": [{"rfilename": f, "size": 1_000_000} for f in ("Vevo2-GGUF/vevo2-q8_0.gguf", "SeedVC-MLX-GGUF/seed-vc-mlx-q8_0.gguf")]}
        sx = {"id": "audio-cpp/SoulX-Singer-GGUF", "sha": SHA, "gated": False, "tags": [],
              "siblings": [{"rfilename": "SoulX-Singer-SVC-GGUF/soulx-singer-svc-q8_0.gguf", "size": 1_000_000}]}
        ids = set()
        for ref, task, x, fam, contract in [
                ("audio-cpp/audio.cpp-gguf/Vevo2-GGUF#svc", "convert", gg, "vevo2", "convert_voice/1"),
                ("audio-cpp/audio.cpp-gguf/SeedVC-MLX-GGUF", "convert", gg, "seed_vc", "convert_voice/1"),
                ("audio-cpp/SoulX-Singer-GGUF/SoulX-Singer-SVC-GGUF", "convert", sx, "soulx_singer", "convert_voice/1"),
                ("audio-cpp/audio.cpp-gguf/Vevo2-GGUF#text_to_singing", "speech", gg, "vevo2_text_to_singing", "speak/1"),
                ("audio-cpp/audio.cpp-gguf/Vevo2-GGUF", "speech", gg, "vevo2", "speak/1")]:
            f = hub.inspect(ref, get=Hub(x), platform=MAC, task=task, registry=self.bundled)
            folder = hub.make(f, self.tmp / f["id"])
            facts = json.loads((folder / "model.json").read_text())
            self.assertEqual((facts["family"], facts["contract"], facts["ref"]), (fam, contract, ref))
            op = mf.load(folder).op(contract)
            self.assertEqual((op.voice.modes, op.voice.refs_min, op.voice.refs_max), (("clone",), 1, 1))
            if contract == "speak/1":
                self.assertEqual(op.auto, not facts["takes"]["sings"])
            if contract == "convert_voice/1":
                self.assertEqual((facts["sample_rate"], facts["takes"]["sings"]), (44100, True))
                self.assertTrue(facts["takes"]["pitch_as"])
            ids.add(f["id"])
        self.assertEqual(len(ids), 5)
        self.assertEqual(hub.model_id("audio-cpp/audio.cpp-gguf/Vevo2-GGUF#svc", task="convert", registry=self.bundled),
                         "hf.audio-cpp-audio-cpp-gguf-vevo2-gguf-svc")


if __name__ == "__main__":
    unittest.main()
