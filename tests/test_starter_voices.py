"""Starter voices (casting/starter.py): a bank with no voice gets three synthetic ones, designed from descriptions by a
speech model set up here; and what a piece of work needs of the models (plugins_api.needs_view), so the page offers the
one set-up that is missing instead of the whole list."""
import importlib.util
import math
import os
import struct
import sys
import unittest
import wave
from pathlib import Path
from unittest import mock

from kakapo import templates
from kakapo.casting import starter
from kakapo.runtime import registry as rg
from kakapo.runtime import select
from kakapo.services import speak
from kakapo.studio.page import read_page
from tests.helpers import WorkspaceCase, clip, speech_engine

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
ROOT = Path(__file__).resolve().parent.parent
PAGE = read_page()
VOX, BREEZE, DRAMA = "openbmb.voxcpm2", "breezeblue.breeze-tts2", "fishaudio.drama3"
KOKORO = "hexgrad.kokoro-82m"


def tone(path, hz, seconds=5.0, sr=24000):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"".join(struct.pack("<h", int(9000 * math.sin(2 * math.pi * hz * i / sr))) for i in range(int(seconds * sr))))


class Designer:
    """run(plugin, items) of starter.make: writes a tone per item at the pitch `hz(item, call number)` gives; a pitch of
    None is a take that ran away, "fail" one that failed."""

    def __init__(self, hz):
        self.hz, self.items = hz, []

    def __call__(self, plugin, items):
        out = []
        for it in items:
            self.items.append(it)
            hz = self.hz(it, len(self.items))
            if hz is None:
                out.append({"ok": False, "key": it["key"], "error": {"code": "failed", "message": "ran on", "data": {"reason": "runaway"}}})
            elif hz == "fail":
                out.append({"ok": False, "key": it["key"], "error": {"code": "failed", "message": "the model broke"}})
            else:
                tone(it["out"], hz)
                out.append({"ok": True, "key": it["key"], "audio": {"uri": it["out"], "sample_rate": 24000, "channels": 1, "dur": 5.0}})
        return out


def by_sex(item, n):
    return 220.0 if ("woman" in item["description"] or "女性" in item["description"]) else 110.0


class ManifestTest(unittest.TestCase):
    def setUp(self):
        self.reg = rg.load(backend="mlx", installed=False)

    def test_voxcpm2_designs_a_voice_only_when_it_is_named(self):
        p = self.reg.get(VOX)
        op = p.manifest.op("design_voice/1")
        self.assertIsNotNone(op)
        self.assertFalse(op.auto)  # Design a Voice… stays Breeze TTS 2's: its takes are heard, scored and chosen among
        self.assertEqual((op.languages, op.sample_rate, op.direction.get("style_text")), (("zh", "en"), 48000, "emulated"))
        self.assertTrue(speak.narrates(p))  # and it is still a chapter's speech model
        c = select.choose("design_voice", (), self.reg.serving("design_voice"), "personal", "mlx", "darwin-arm64", 64.0, {VOX})
        self.assertEqual(c.plugin.id, BREEZE)

    def test_the_designer_is_a_model_set_up_here_and_the_one_in_use_first(self):
        self.assertTrue(starter.designs(self.reg.get(VOX)) and starter.designs(self.reg.get(BREEZE)))
        self.assertFalse(starter.designs(self.reg.get(DRAMA)))
        self.assertIsNone(starter.designer(self.reg, ready=lambda p: False))
        self.assertEqual(starter.designer(self.reg, ready=lambda p: p.id == BREEZE).id, BREEZE)
        both = lambda p: p.id in (VOX, BREEZE)  # noqa: E731
        self.assertEqual(starter.designer(self.reg, ready=both).id, VOX)  # a chapter's speech model before the designer's own
        self.assertEqual(starter.designer(self.reg, ready=both, prefer=BREEZE).id, BREEZE)

    def test_what_is_offered_speaks_the_lines_too(self):
        self.assertEqual(starter.offer(self.reg).id, VOX)

    def test_the_worker_joins_how_to_who(self):
        folder = ROOT / "src/kakapo/plugins" / VOX
        sys.path.insert(0, str(folder))
        self.addCleanup(sys.path.remove, str(folder))
        spec = importlib.util.spec_from_file_location("voxcpm2_lowering_for_starter", folder / "lowering.py")
        w = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(w)
        self.assertEqual(w.description({"description": "(A warm, low voice.)"}), ("A warm, low voice.", ""))
        self.assertEqual(w.description({"description": "A warm, low voice.", "direction": {"style_text": "calm"}}), ("A warm, low voice, calm", "calm"))
        self.assertEqual(w.description({"description": "声音低沉。", "direction": {"style_text": "平静"}})[0], "声音低沉，平静")
        with self.assertRaises(ValueError):
            w.description({"description": " "})
        src = (folder / "worker.py").read_text(encoding="utf-8")  # the NVIDIA build's
        self.assertIn('if op == "design_voice/1":', src)
        self.assertIn('{"reason": "runaway"}', src)
        mac = (folder / "adapter.py").read_text(encoding="utf-8")  # the Mac's, run by the mlx-audio runtime
        self.assertIn('OPS = {"design_voice/1": design}', mac)
        self.assertIn('LineFailed("The take ran on far past its words, so it was not kept.", "runaway")', mac)
        self.assertIn('kw = {"ref_audio": r["ref"]} if r.get("ref") else {}', mac)


class MakeTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.engine = speech_engine(self)
        self.plugin = mock.Mock(id=VOX)
        self.plugin.name = "VoxCPM2"
        self.said = []

    def make(self, run, lang="en"):
        return starter.make(self.engine, self.plugin, run, lang=lang, log=self.said.append)

    def test_an_empty_bank_gets_a_narrator_a_woman_and_a_man(self):
        self.assertEqual(self.engine.bank, {})
        run = Designer(by_sex)
        r = self.make(run)
        self.assertEqual([v["name"] for v in r["voices"]], ["Narrator", "Emma", "James"])
        self.assertEqual((r["narrator"], r["model"]), ("Narrator", "VoxCPM2"))
        self.assertEqual(set(self.engine.bank), {"Narrator", "Emma", "James"})
        self.assertEqual(self.engine.narrator(), "Narrator")
        self.assertEqual([(i["lang"], i["seed"]) for i in run.items], [("en", starter.SEED)] * 3)  # the same voices every time
        self.assertTrue(all(i["description"] and i["text"] and "voice" not in i for i in run.items))  # no clip of anyone
        from kakapo import script
        from kakapo.tts import banks

        cards = script.read_cards(self.engine.card_files())
        self.assertEqual({v: (cards[v]["profile"]["gender"], cards[v]["profile"]["age"]) for v in cards},
                         {"Narrator": ("男", "中年"), "Emma": ("女", "青年"), "James": ("男", "青年")})
        made = cards["Emma"]["designed"]
        self.assertEqual((made["model"], made["starter"], made["flag"], made["book"]), (VOX, True, None, None))
        # no one's recording: no basis of use is asked for
        self.assertEqual({r["basis"] for r in banks.rights(self.ws, self.engine.bank_name, self.engine.voices(), cards).values()}, {"designed"})
        ref = self.engine.bank["Emma"][0]
        self.assertTrue(os.path.exists(os.path.join(self.ws, ref["audio"])) and ref["text"] == starter.VOICES[1]["text"]["en"])
        self.assertEqual(os.listdir(os.path.dirname(os.path.join(self.ws, ref["audio"]))), [os.path.basename(ref["audio"])])  # no take left behind

    def test_the_template_speakers_are_cast_from_them(self):
        from kakapo import script
        from kakapo.casting import cast

        self.make(Designer(by_sex))
        cards = {v: c for v, c in script.read_cards(self.engine.card_files()).items() if v != self.engine.narrator()}
        got, left = cast.by_profile({"Maya": {"gender": "female", "age": "young"}, "Leo": {"gender": "male", "age": "young"}}, cards)
        self.assertEqual(({c: x["voice"] for c, x in got.items()}, left), ({"Maya": "Emma", "Leo": "James"}, []))

    def test_chinese_names_and_sentences(self):
        r = self.make(Designer(by_sex), "zh")
        self.assertEqual([v["name"] for v in r["voices"]], ["旁白", "小雅", "小林"])
        self.assertEqual(self.engine.narrator(), "旁白")

    def test_a_take_of_the_other_sex_or_one_that_runs_on_is_made_again(self):
        def hz(item, n):  # the narrator's first take is a woman's pitch, the woman's first runs on
            return {1: 230.0, 3: None}.get(n, by_sex(item, n))
        run = Designer(hz)
        r = self.make(run)
        self.assertEqual([(v["name"], v["seed"], v["flag"]) for v in r["voices"]],
                         [("Narrator", starter.SEED + 7919, None), ("Emma", starter.SEED + 7919, None), ("James", starter.SEED, None)])
        self.assertEqual(len(run.items), 5)

    def test_after_the_tries_the_last_take_is_kept_and_flagged(self):
        r = self.make(Designer(lambda item, n: 230.0))  # every take sounds like a woman
        self.assertEqual([v["flag"] for v in r["voices"]], ["pitch", None, "pitch"])
        self.assertEqual(len(self.engine.bank), 3)

    def test_a_voice_that_cannot_be_made_says_so_and_keeps_the_ones_before(self):
        with self.assertRaises(starter.StarterError) as e:
            self.make(Designer(lambda item, n: "fail" if n == 2 else by_sex(item, n)))
        self.assertIn("could not make the voice Emma: the model broke", str(e.exception))
        self.assertEqual(set(self.engine.bank), {"Narrator"})
        with self.assertRaises(starter.StarterError):
            self.make(Designer(lambda item, n: None))  # every take runs on

    def test_only_the_missing_ones_are_made_and_a_bank_keeps_its_narrator(self):
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")]})
        self.engine.load_bank()
        run = Designer(by_sex)
        r = self.make(run)
        self.assertEqual(self.engine.narrator(), "NARRATOR")
        self.assertEqual(len(r["voices"]), 3)
        self.assertEqual(self.make(Designer(by_sex))["voices"], [])


class OwnVoicesTest(WorkspaceCase):
    """A model that only speaks in voices of its own (Kokoro) also gives a newcomer the three voices, with no recording."""

    def setUp(self):
        super().setUp()
        with mock.patch.dict(os.environ, {"KAKAPO_PREVIEW_BUILDS": "1"}):
            self.reg = rg.load(backend="cpu", platform="windows-x86_64", installed=False)
        self.engine, self.plugin = speech_engine(self), self.reg.get(KOKORO)
        self.sent = []

    def run_items(self, plugin, items):
        self.sent += items
        for it in items:
            tone(it["out"], 230.0)  # one pitch for all: the voice's sex is the model's word, not measured
        return [{"ok": True, "key": it["key"], "audio": {"dur": 5.0}} for it in items]

    def test_it_is_the_model_offered_where_none_designs(self):
        self.assertEqual(starter.offer(self.reg).id, KOKORO)
        self.assertEqual(starter.designer(self.reg, ready=lambda p: p.id == KOKORO).id, KOKORO)
        self.assertFalse(starter.designs(self.plugin))

    def test_a_model_that_designs_comes_before_one_of_its_own_voices(self):
        with mock.patch.dict(os.environ, {"KAKAPO_PREVIEW_BUILDS": "1"}):
            reg = rg.load(backend="cuda", platform="linux-x86_64", installed=False)
        self.assertEqual(starter.offer(reg).id, VOX)
        both = lambda p: p.id in (VOX, KOKORO)  # noqa: E731
        self.assertEqual(starter.designer(reg, ready=both).id, VOX)
        self.assertEqual(starter.designer(reg, ready=both, prefer=KOKORO).id, KOKORO)  # the one in use

    def test_each_voice_is_one_of_the_models_and_its_lines_keep_it(self):
        op = self.plugin.manifest.op("speak/1")
        for lang, names in (("en", ["Narrator", "Emma", "James"]), ("zh", ["旁白", "小雅", "小林"])):
            with self.subTest(lang=lang):
                self.sent.clear()
                r = starter.make(self.engine, self.plugin, self.run_items, lang=lang, log=lambda m: None)
                self.assertEqual([(v["name"], v["flag"]) for v in r["voices"]], [(n, None) for n in names])
                self.assertEqual(len(self.sent), 3)  # one take each
                by_id = {p.id: p for p in op.voice.presets}
                chosen = [by_id[i["voice"]["preset"]] for i in self.sent]
                self.assertEqual([p.gender for p in chosen], ["male", "female", "male"])
                self.assertEqual({p.lang for p in chosen}, {lang})
                self.assertEqual(len({p.id for p in chosen}), 3)
                spoken = self.engine.presets(self.plugin.id, op.voice.presets, op.voice.default_preset, lang)
                self.assertEqual([spoken[n] for n in names], [p.id for p in chosen])  # what was heard is what reads the lines

    def test_the_speech_service_sends_it_as_speech(self):
        service = self.engine.speech
        with mock.patch.object(service, "_worker_run", return_value={"items": [{"ok": True}]}) as run:
            service.design(self.plugin, [{"key": "a"}])
            self.assertEqual(run.call_args.args[1], "speak/1")
            service.design(rg.load(backend="mlx", platform="darwin-arm64", installed=False).get(VOX), [{"key": "a"}])
            self.assertEqual(run.call_args.args[1], "design_voice/1")


class NeedsTest(unittest.TestCase):
    def setUp(self):
        from kakapo.studio import plugins_api as pa

        self.pa, self.reg = pa, rg.load(backend="mlx", installed=False)

    def needs(self, kinds, ready=(), **kw):
        state = lambda p, ws=None: {"ready": p.id in ready, "missing_mb": p.variant.size_mb}  # noqa: E731
        with mock.patch.object(self.pa.su, "state", state), mock.patch("kakapo.runtime.manifest.current_platform", return_value="darwin-arm64"):
            return self.pa.needs_view(self.reg, None, kinds, budget=64.0, **kw)

    def test_a_template_names_the_kinds_of_model_it_needs(self):
        self.assertEqual({x["id"]: x["needs"] for x in templates.listing()},
                         {"podcast": ["speech", "music"], "drama": ["speech", "sfx"], "voiceover": ["speech", "music"], "recording": []})

    def test_what_is_set_up_needs_nothing(self):
        rows = self.needs(["speech", "music", "sfx", "nonsense"], ready={VOX, "acestep.ace-step-1.5", "openmoss.moss-soundeffect-2"})
        self.assertEqual([(r["kind"], r["ready"], r["id"]) for r in rows], [("speech", True, None), ("music", True, None), ("sfx", True, None)])

    def test_what_is_missing_names_one_model_each(self):
        from kakapo import models

        rows = {r["kind"]: r for r in self.needs(["speech", "music", "sfx"])}
        with mock.patch.object(models, "default_speech", lambda: "drama3"):
            usual = self.needs(["speech"])[0]
        self.assertEqual((usual["id"], usual["short"], usual["ready"]), (DRAMA, "drama3", False))
        self.assertEqual(rows["music"]["id"], "acestep.ace-step-1.5")
        self.assertIn(rows["sfx"]["id"], ("openmoss.moss-soundeffect-2", "stabilityai.stable-audio-3-sfx"))
        self.assertTrue(all(r["name"] and r["download_mb"] > 0 for r in rows.values()))
        # a designer that is not a chapter's speech model does not count as one
        self.assertFalse(self.needs(["speech"], ready={BREEZE})[0]["ready"])

    def test_with_no_voice_yet_the_speech_model_offered_also_makes_the_starter_voices(self):
        from kakapo import models

        with mock.patch.object(models, "default_speech", lambda: "drama3"):
            quick = self.needs(["speech"], quick=True)[0]
        self.assertEqual((quick["id"], quick["short"]), (VOX, "voxcpm2"))


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class ApiTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.server = server
        self.engine = speech_engine(self, start=True)
        self.no_llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        self.no_llm.start()
        self.client = TestClient(server.create_app(self.engine))

    def tearDown(self):
        self.client.close()
        self.no_llm.stop()
        self.engine.close()
        super().tearDown()

    def test_with_no_designer_set_up_it_says_what_to_set_up(self):
        with mock.patch.object(starter, "designer", lambda *a, **k: None):
            s = self.client.get("/api/info").json()["starter"]
            self.assertEqual((s["ready"], s["model"], s["need"]["id"], s["need"]["short"]), (False, None, VOX, "voxcpm2"))
            self.assertGreater(s["need"]["download_mb"], 0)
            self.assertEqual(s["need"]["licence"], "Apache-2.0")  # said where the download is offered
            r = self.client.post("/api/voices/starter", json={"lang": "en"})
        self.assertEqual((r.status_code, r.json()["detail"]), (400, "no speech model that designs voices is set up here yet: set one up under Models"))
        self.assertEqual(self.client.post("/api/parse", json={"text": "Hello there."}).status_code, 400)  # still no voice

    def test_the_voices_are_made_and_the_text_splits(self):
        p = mock.Mock(id=VOX)
        p.name = "VoxCPM2"
        with mock.patch.object(starter, "designer", lambda *a, **k: p), mock.patch.object(self.engine.speech, "design", Designer(by_sex)):
            self.assertEqual(self.client.get("/api/info").json()["starter"], {"ready": True, "model": "VoxCPM2", "need": None})
            r = self.client.post("/api/voices/starter", json={"lang": "en"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(([v["name"] for v in r.json()["voices"]], r.json()["narrator"]), (["Narrator", "Emma", "James"], "Narrator"))
        info = self.client.get("/api/info").json()
        self.assertEqual(([v["name"] for v in info["voices"]], info["narrator"]), (["Narrator", "Emma", "James"], "Narrator"))
        self.assertTrue(all(v["designed"] and v["rights"]["basis"] == "designed" for v in info["voices"]))
        lines = self.client.post("/api/parse", json={"text": "Maya: Hello there.\nLeo: Hi."}).json()
        self.assertEqual([x["label"] for x in lines["lines"]], ["Maya", "Leo"])
        cast = self.client.post("/api/cast", json={"lines": lines["lines"], "profiles": {"Maya": {"gender": "female", "age": "young"}, "Leo": {"gender": "male", "age": "young"}}}).json()
        self.assertEqual(cast["voices"], ["Emma", "James"])

    def test_a_voice_that_fails_is_a_sentence(self):
        p = mock.Mock(id=VOX)
        p.name = "VoxCPM2"
        with mock.patch.object(starter, "designer", lambda *a, **k: p), mock.patch.object(self.engine.speech, "design", Designer(lambda i, n: "fail")):
            r = self.client.post("/api/voices/starter", json={})
        self.assertEqual((r.status_code, r.json()["detail"]), (500, "VoxCPM2 could not make the voice Narrator: the model broke"))

    def test_needs_and_the_templates_say_what_is_not_set_up(self):
        rows = self.client.get("/api/needs", params={"kinds": "speech,music"}).json()["needs"]
        self.assertEqual([r["kind"] for r in rows], ["speech", "music"])  # (which models: NeedsTest; here the test's own plugins)
        self.assertTrue(all(set(r) == {"kind", "ready", "id", "short", "name", "download_mb"} and isinstance(r["ready"], bool) for r in rows))
        from kakapo.studio import plugins_api as pa

        with mock.patch.object(pa, "needs_view", wraps=pa.needs_view) as view:
            self.client.get("/api/needs", params={"kinds": "speech"})
            self.assertTrue(view.call_args.kwargs["quick"])  # this bank has no voice: a speech model that also makes the starter voices
            self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")]})
            self.engine.load_bank()
            self.client.get("/api/needs", params={"kinds": "speech"})
            self.assertFalse(view.call_args.kwargs["quick"])
        xs = {x["id"]: x for x in self.client.get("/api/templates").json()["templates"]}
        self.assertEqual([r["kind"] for r in xs["podcast"]["needs"]], ["speech", "music"])
        self.assertEqual(xs["recording"]["needs"], [])


class PageTest(unittest.TestCase):
    def test_first_run_offers_one_set_up_not_the_whole_list(self):
        self.assertIn('useReadySpeech().then(ok => { if (!ok && !pref("narratorskip")) chooseNarrator(); })', PAGE)  # a choice, asked once
        self.assertNotIn("if (!m.speech.options.some(o => o.available)) openSetup();", PAGE)
        self.assertIn('api("/api/needs?kinds=" + encodeURIComponent(kinds.join(",")))', PAGE)
        self.assertIn("SETUP.queue = can.slice(1).map(x => x.id); SETUP.resume = resume || null;", PAGE)

    def test_the_work_goes_on_when_the_set_up_is_done(self):
        self.assertIn('const setupShown = () => ["setupsheet", "hubsheet"].find(id => $(id).open);', PAGE)  # Models, or the model picker
        self.assertIn("if (go && sheet && go.still()) { $(sheet).close(); go.run(); }", PAGE)
        self.assertIn("y.short === q || y.id === q", PAGE)  # a model without a short id is queued by its plugin id
        self.assertIn('if (j.state !== "done") { SETUP.queue = []; SETUP.resume = null; return; }', PAGE)  # a failed set-up starts nothing
        self.assertIn("if (!(await speechReady(still)) || !still()) return;", PAGE)
        self.assertIn('if (still()) chooseNarrator({still, run: genAll});', PAGE)
        self.assertIn("const ready = o.filter(x => x.available && !x.server)", PAGE)  # a model that is here speaks, never a server nobody chose

    def test_an_empty_bank_offers_starter_voices_where_the_user_is(self):
        self.assertIn("if (!INFO.voices.length && !(await starterVoices())) return false;", PAGE)  # Split, and so Generate All
        self.assertIn('onclick="starterVoices()"', PAGE)  # the empty bank's own screen
        self.assertIn('api("/api/voices/starter", {lang: starterLang()})', PAGE)
        self.assertIn("synthetic voices, no one's recording", PAGE)
        self.assertIn('t("To use your own voice instead, cancel and press Record a Voice….")', PAGE)

    def test_a_template_says_what_it_sets_up_and_offers_it(self):
        self.assertIn('t("Sets up {names} first ({size})"', PAGE)
        self.assertIn("if (kinds.length) needKinds(kinds, loc(x.title));", PAGE)
        self.assertIn("if (!(await abTodoNeeds(list, abTodoMakeAll))) return;", PAGE)
        self.assertIn('"strip|Set Up": "已安排"', PAGE)  # the strip's label is not the Models button's word
        self.assertIn('"Set Up": "安装"', PAGE)
        self.assertEqual(PAGE.count('"Set Up": '), 1)


if __name__ == "__main__":
    unittest.main()
