"""Intents (recipes/, CONTRACTS.md section 9.3): the intent files, the template language, which intents apply, the plan
and preview an intent becomes, whole intents run with the stand-in plugins of tests/plugins, and the two routes."""
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

import soundfile as sf
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo import recipes
from kakapo.ops.bindings import binding_for
from kakapo.project import mixdown
from kakapo.runtime.executor import Executor
from kakapo.studio import jobs_api
from tests.test_bindings_more import PlanCase, write_wav
from tests.test_pool import install_plugins, make_registry

FIRST = {"remove-music", "clean-up", "edit-words", "transcribe", "dub", "change-voice", "add-speech", "add-music", "add-effect"}


class FilesTest(unittest.TestCase):
    def test_every_file_parses_and_names_operations_that_have_bindings(self):
        intents = recipes.load()
        self.assertEqual({i["id"] for i in intents}, FIRST)
        self.assertEqual({f.name for f in recipes.FOLDER.glob("*.toml")}, {"improve.toml", "add.toml", "translate.toml"})
        for it in intents:
            self.assertIn(it["group"], recipes.GROUPS)
            for words in [it["title"], it["about"], *(p["label"] for p in it["params"]), *(s["what"] for s in it["steps"])]:
                self.assertTrue(words["en"].strip() and words["zh"].strip(), it["id"])
                self.assertNotEqual(words["en"], words["zh"], it["id"])
            for op in recipes.ops_of(it):
                self.assertIsNotNone(binding_for(op), f"{it['id']}: {op}")
                self.assertIn(op.split("/")[0], recipes.OP_WORDS)

    def test_the_dub_intent_has_four_steps_that_build_on_each_other(self):
        dub = next(i for i in recipes.load() if i["id"] == "dub")
        self.assertEqual([s["op"] for s in dub["steps"]], ["separate/1", "transcribe/1", "translate/1", "speak/1"])
        self.assertEqual(dub["steps"][1]["clip"], {"step": 0, "pick": "speech"})

    def test_the_files_ship_with_the_package(self):
        text = (Path(recipes.__file__).resolve().parents[3] / "pyproject.toml").read_text()
        self.assertIn('"recipes/*.toml"', text)


class TemplateTest(unittest.TestCase):
    def test_fill(self):
        values = {"to": "zh", "dur_s": 30.0, "voice": None, "lyrics": ""}
        tpl = {"clip": "$clip", "args": {"to": "$to", "dur_s": "$dur_s", "voice": {"refs": ["$voice"]}, "lyrics": "$lyrics",
                                         "clips": {"step": 2}, "stems": ["speech", "music"], "plain": "$5 a ticket"}}
        self.assertEqual(recipes.fill(tpl, "c3", values),
                         {"clip": "c3", "args": {"to": "zh", "dur_s": 30.0, "clips": {"step": 2}, "stems": ["speech", "music"],
                                                 "plain": "$5 a ticket"}})

    def write(self, text):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        Path(d, "x.toml").write_text(text)
        return d

    def test_bad_files_are_refused_with_a_sentence(self):
        head = 'group = "add"\n[[intent]]\nid = "x"\nneeds = "none"\ntitle = {en = "X", zh = "叉"}\nabout = {en = "X", zh = "叉"}\n'
        step = '[[intent.step]]\nop = "sfx/1"\nwhat = {en = "X", zh = "叉"}\n'
        for text, words in ((head + step + 'args = {prompt = "$nothing"}\n', "no parameter nothing"),
                            (head + step + 'clip = "$clip"\n', "only for intents that need a clip"),
                            (head + step + 'args = {clips = {step = 0}}\n', "earlier step"),
                            (head.replace('zh = "叉"}\nabout', 'zh = ""}\nabout') + step, "English and in Chinese"),
                            (head, "at least one step"),
                            ('group = "other"\n', "group must be one of")):
            with self.assertRaises(recipes.RecipeError) as cm:
                recipes.load(self.write(text))
            self.assertIn(words, cm.exception.message)


class IntentCase(PlanCase):
    def setUp(self):
        super().setUp()
        self.intents = recipes.load()

    def plan(self, iid, clip=None, **params):
        return recipes.plan(iid, self.p.id, clip, params, self.ex)

    def run_intent(self, iid, clip=None, **params):
        got = self.plan(iid, clip, **params)
        self.assertTrue(got["runnable"], got)
        return got, self.run_plan(got["plan"])


class ApplyTest(IntentCase):
    def ids(self, clip):
        return {i["id"] for i in recipes.for_project(self.project(), clip, self.reg, self.ex)}

    def test_which_intents_apply(self):
        self.assertEqual(self.ids(self.clip), FIRST)
        self.assertEqual(self.ids(None), {"add-speech", "add-music", "add-effect"})
        self.run_plan([{"op": "music/1", "args": {"prompt": "x", "dur_s": 1}}])
        music = next(c.id for c in self.project().clips.values() if c.kind == "music")
        self.assertEqual(self.ids(music), {"add-speech", "add-music", "add-effect", "change-voice"})
        one = recipes.for_project(self.project(), self.clip, self.reg, self.ex)[0]
        self.assertEqual(set(one), {"id", "group", "title", "about", "needs", "kinds", "params", "ops", "available", "missing", "plugin", "task"})
        self.assertEqual(one["task"], "speech", "the kind of model it needs: the model picker opens at it")
        self.assertIsNone(one["plugin"], "the studio's own")
        self.assertTrue(all(i["available"] and i["missing"] is None for i in recipes.for_project(self.project(), self.clip, self.reg, self.ex)))
        with self.assertRaises(recipes.RecipeError) as cm:
            recipes.for_project(self.project(), "c99", self.reg, self.ex)
        self.assertEqual(cm.exception.status, 404)

    def test_an_intent_whose_model_is_missing_is_listed_and_not_runnable(self):
        shutil.rmtree(os.path.join(self.ws, "work", "plugins", "test.music"))
        reg = make_registry(self.ws)
        ex = Executor(self.ws, reg, self.pool, self.artifacts, self.store, budget=lambda: 16.0)
        music = next(i for i in recipes.for_project(self.project(), None, reg, ex) if i["id"] == "add-music")
        self.assertFalse(music["available"])
        self.assertEqual(music["missing"], {"en": "No model that can make music is set up yet.", "zh": "还没有设置能生成音乐的模型。"})
        got = recipes.plan("add-music", self.p.id, None, {"prompt": "rain"}, ex)
        self.assertFalse(got["runnable"])
        self.assertIsNone(got["preview"][0]["model"])
        self.assertEqual(got["preview"][0]["missing"]["en"], "No model here can do this yet.")
        self.assertEqual(got["problem"], got["preview"][0]["missing"])

    def test_plans_refused_with_a_sentence(self):
        for iid, clip, params, words, status in (("nothing", None, {}, "no intent called nothing", 404),
                                                 ("add-music", None, {}, "What it sounds like is needed.", 400),
                                                 ("dub", None, {}, "Choose a clip", 400),
                                                 ("dub", "c99", {}, "no clip c99", 404),
                                                 ("add-music", None, {"prompt": "x", "dur_s": "long"}, "must be a number", 400),
                                                 ("dub", self.clip, {"to": "Chinese"}, "language code", 400)):
            with self.assertRaises(recipes.RecipeError) as cm:
                recipes.plan(iid, self.p.id, clip, params, self.ex)
            self.assertIn(words, cm.exception.message)
            self.assertEqual(cm.exception.status, status)
        self.run_plan([{"op": "sfx/1", "args": {"prompt": "x", "dur_s": 1}}])
        effect = next(c.id for c in self.project().clips.values() if c.kind == "effect")
        with self.assertRaises(recipes.RecipeError) as cm:
            recipes.plan("dub", self.p.id, effect, {}, self.ex)
        self.assertIn("works on audio clips, not on a effect clip", cm.exception.message)


class DubTest(IntentCase):
    def test_dub_a_clip(self):
        got = self.plan("dub", self.clip, to="zh")
        self.assertTrue(got["runnable"], got)
        self.assertIsNone(got["problem"])
        self.assertEqual(got["plan"], [
            {"op": "separate/1", "clip": self.clip, "args": {"stems": ["speech", "music"]}},
            {"op": "transcribe/1", "clip": {"step": 0, "pick": "speech"}, "args": {}},
            {"op": "translate/1", "clip": {"step": 1}, "args": {"to": "zh"}},
            {"op": "speak/1", "args": {"clips": {"step": 2}, "lang": "zh"}}])
        self.assertEqual([x["model"]["id"] for x in got["preview"]], ["test.split", "test.transcribe", "test.translate", "test.tone"])
        self.assertEqual(got["preview"][2]["what"], {"en": "Translate every sentence into Chinese", "zh": "把每句话翻译成中文"})
        for x in got["preview"]:
            self.assertTrue(x["why"]["en"].startswith("Using Test "), x)
            self.assertIn("Test ", x["why"]["zh"])
            self.assertIsNone(x["missing"])
        self.assertEqual(self.project().clips.keys(), {self.clip})  # nothing ran

        st = self.run_plan(got["plan"])
        self.assertEqual(st["state"], "done", st)
        p = self.project()
        speech, music = (p.clips[c] for c in st["steps"][0]["clips"])
        self.assertEqual((speech.payload["stem"], music.payload["stem"]), ("speech", "music"))
        tr = speech.checks["transcript"]
        self.assertEqual(len(tr["segments"]), 3)
        dub = [p.clips[c] for c in st["steps"][2]["clips"]]
        self.assertEqual(st["steps"][3]["clips"], [c.id for c in dub])
        self.assertEqual(p.track(dub[0].track).name, "Speech · talk (zh)")
        times = self.store.times(p)
        self.assertEqual([times[c.id][0] for c in dub], [3.0 + s["start"] for s in tr["segments"]])
        for c in dub:
            self.assertEqual((c.kind, c.status, len(c.takes), c.payload["lang"]), ("speech", "ok", 1, "zh"))
            self.assertTrue(c.payload["text"].startswith("[zh] part "))

        # the mix with the original and its speech muted: the dub over the music
        for t in (self.track, speech.track):
            self.store.change_track(self.p.id, t, mute=True)
        out = os.path.join(self.ws, "dub.wav")
        r = mixdown.export(self.project(), self.artifacts, out)
        self.assertGreater(r["duration_s"], 3.0 + self.SECS - 0.01)
        x, _ = sf.read(out)
        self.assertGreater(abs(x).max(), 0.01)  # the dub's tones are heard

        # the same intent again: every step a cache hit, nothing run, nothing added
        clips = set(self.project().clips)
        st = self.run_plan(self.plan("dub", self.clip, to="zh")["plan"])
        self.assertEqual(st["state"], "done", st)
        self.assertEqual([s["cache_hit"] for s in st["steps"]], [True, True, True, True])
        self.assertEqual(set(self.project().clips), clips)


class AddAndChangeTest(IntentCase):
    def test_add_music(self):
        got, st = self.run_intent("add-music", prompt="slow piano", dur_s=1.5, start_s=2)
        self.assertEqual(got["plan"], [{"op": "music/1", "args": {"prompt": "slow piano", "dur_s": 1.5, "start_s": 2.0}}])
        self.assertEqual(got["preview"][0]["what"]["en"], "Make 1.5 seconds of music: “slow piano”")
        self.assertEqual(st["state"], "done", st)
        c = self.project().clip(st["steps"][0]["clips"][0])
        self.assertEqual((c.kind, self.store.times(self.project())[c.id]), ("music", (2.0, 1.5)))

    def test_add_effect(self):
        got, st = self.run_intent("add-effect", prompt="a door closes")
        self.assertEqual(st["state"], "done", st)
        c = self.project().clip(st["steps"][0]["clips"][0])
        self.assertEqual((c.kind, c.payload["prompt"]), ("effect", "a door closes"))
        self.assertAlmostEqual(self.store.times(self.project())[c.id][1], 2.0, places=3)  # the default length

    def test_add_speech_with_and_without_a_voice(self):
        got, st = self.run_intent("add-speech", text="hello there", lang="en")
        self.assertEqual(got["plan"][0]["args"], {"text": "hello there", "lang": "en", "start_s": 0.0})
        self.assertEqual(st["state"], "done", st)
        got, st = self.run_intent("add-speech", text="again", lang="en", voice=self.clip, start_s=6)
        self.assertEqual(got["plan"][0]["args"]["voice"], {"refs": [self.clip]})
        self.assertEqual(st["state"], "done", st)
        p = self.project()
        c = p.clip(st["steps"][0]["clips"][0])
        self.assertEqual((c.kind, self.store.times(p)[c.id][0]), ("speech", 6.0))
        self.assertEqual(self.artifacts.record(c.take)["inputs"], [self.source_key])

    def test_convert_with_a_saved_voice_checks_permission_and_tracks_the_recording(self):
        from kakapo.ops.bindings import StepError, check_voice_ref
        from kakapo.tts import banks

        name = "performers"
        banks.set_active(self.ws, name)
        banks.write_meta(self.ws, name, banks.read_meta(self.ws, name))
        folder = Path(banks.folder(self.ws, name))
        wav = Path(write_wav(str(folder / "take.wav"), seed=21))
        refs = folder / "voices.json"
        refs.write_text(json.dumps({"Singer": [{"id": "first", "audio": str(wav.relative_to(self.ws))}]}))
        choice = "bank:" + json.dumps([name, "Singer", "first"])
        with self.assertRaisesRegex(StepError, "permission"):
            check_voice_ref(choice, self.project(), self.artifacts)
        banks.set_rights(self.ws, name, ["Singer"], "consent")
        got, st = self.run_intent("change-voice", self.clip, voice=choice)
        self.assertEqual(st["state"], "done", st)
        self.assertNotIn(str(wav), json.dumps(got["plan"]))
        inputs = self.artifacts.record(self.project().clip(self.clip).take)["inputs"]
        self.assertEqual(self.artifacts.path(inputs[1]).read_bytes(), wav.read_bytes())
        refs.write_text("{}")
        with self.assertRaisesRegex(StepError, "available recording"):
            check_voice_ref(choice, self.project(), self.artifacts)
        banks.set_active(self.ws, "different")
        with self.assertRaisesRegex(StepError, "bank changed"):
            check_voice_ref(choice, self.project(), self.artifacts)

    def test_change_voice(self):
        other = self.artifacts.put(write_wav(os.path.join(self.ws, "other.wav"), secs=1.0, seed=1), name="other.wav")
        got, st = self.run_intent("change-voice", self.clip, voice=other)
        self.assertEqual(got["plan"], [{"op": "convert_voice/1", "clip": self.clip, "args": {"voice": {"refs": [other]}, "pitch_shift": 0.0}}])
        self.assertEqual(st["state"], "done", st)
        c = self.project().clip(self.clip)
        self.assertEqual(len(c.takes), 2)
        self.assertEqual(self.artifacts.record(c.take)["inputs"], [self.source_key, other])
        with self.assertRaises(recipes.RecipeError) as cm:
            self.plan("change-voice", self.clip)
        self.assertEqual(cm.exception.message, "Voice is needed.")


class HttpTest(PlanCase):
    def test_pick_a_ready_model_for_one_run_without_changing_the_default(self):
        install_plugins(self.ws, ("test.second", "test.voice", []))
        app = FastAPI()
        executor = jobs_api.mount(app, self.ws, registry=make_registry(self.ws), pool=self.pool)
        http = TestClient(app)
        url = f"/api/projects/{self.p.id}/intents/change-voice/plan"
        body = {"clip": self.clip, "params": {"voice": self.clip}}
        tasks = http.get(f"/api/intents?project={self.p.id}&clip={self.clip}").json()
        models = next(t["models"] for t in tasks if t["id"] == "change-voice")
        self.assertEqual({m["id"] for m in models}, {"test.voice", "test.second"})
        default = http.post(url, json=body).json()["preview"][0]["model"]["id"]
        other = next(m["id"] for m in models if m["id"] != default)
        chosen = http.post(url, json={**body, "model": other}).json()
        self.assertTrue(chosen["runnable"], chosen)
        self.assertEqual(chosen["plan"][0]["plugin"], other)
        self.assertEqual(chosen["preview"][0]["model"]["id"], other)
        self.assertEqual(http.post(url, json=body).json()["preview"][0]["model"]["id"], default)
        executor.installed = lambda: {default}
        for bad in (other, "test.music", "missing", ["test.voice"]):
            self.assertEqual(http.post(url, json={**body, "model": bad}).status_code, 400)

    def test_list_plan_and_run_over_http(self):
        app = FastAPI()
        executor = jobs_api.mount(app, self.ws, pool=self.pool)
        http = TestClient(app)
        r = http.get(f"/api/intents?project={self.p.id}&clip={self.clip}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual({i["id"] for i in r.json()}, FIRST)
        self.assertEqual({i["id"] for i in http.get("/api/intents").json()}, {"add-speech", "add-music", "add-effect"})
        self.assertEqual(http.get(f"/api/intents?project={self.p.id}&clip=c99").status_code, 404)
        self.assertEqual(http.get("/api/intents?project=p-nothere").status_code, 404)

        r = http.post(f"/api/projects/{self.p.id}/intents/dub/plan", json={"clip": self.clip, "params": {"to": "en"}})
        self.assertEqual(r.status_code, 200, r.text)
        got = r.json()
        self.assertEqual(set(got), {"plan", "preview", "runnable", "problem"})
        self.assertTrue(got["runnable"])
        self.assertEqual(len(got["plan"]), 4)
        self.assertEqual(http.post(f"/api/projects/{self.p.id}/intents/nothing/plan", json={}).status_code, 404)
        r = http.post(f"/api/projects/{self.p.id}/intents/add-music/plan", json={"params": {}})
        self.assertEqual((r.status_code, r.json()["detail"]), (400, "What it sounds like is needed."))

        # an Add task told its track: what it makes goes there, not on a new one (the chapter strip's Music track)
        _, tr = self.store.add_track(self.p.id, "Music", "music", "anchored")
        r = http.post(f"/api/projects/{self.p.id}/intents/add-music/plan", json={"track": tr.id, "params": {"prompt": "soft piano", "dur_s": 4, "start_s": 2.5}})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["plan"][0]["args"], {"prompt": "soft piano", "dur_s": 4, "start_s": 2.5, "track": tr.id})
        r = http.post(f"/api/projects/{self.p.id}/intents/add-music/plan", json={"track": "t99", "params": {"prompt": "soft piano"}})
        self.assertEqual((r.status_code, r.json()["detail"]), (404, "This project has no track t99."))
        self.assertEqual(http.post(f"/api/projects/{self.p.id}/intents/add-music/plan", json={"track": 3, "params": {"prompt": "x"}}).status_code, 400)
        r = http.post(f"/api/projects/{self.p.id}/intents/dub/plan", json={"clip": self.clip, "track": tr.id, "params": {"to": "en"}})
        self.assertFalse(any("track" in s.get("args", {}) for s in r.json()["plan"]), "only a task that makes something new is placed")

        # the plan, references and all, runs through POST …/run
        r = http.post(f"/api/projects/{self.p.id}/run", json={"plan": got["plan"]})
        self.assertEqual(r.status_code, 200, r.text)
        jid = r.json()["job"]
        for _ in range(1500):
            st = http.get(f"/api/jobs/{jid}").json()
            if st["state"] not in ("queued", "running"):
                break
            time.sleep(0.02)
        self.assertEqual(st["state"], "done", st)
        self.assertEqual(len(st["steps"][3]["clips"]), 3)
        self.assertEqual(executor.store.load(self.p.id).clips[st["steps"][3]["clips"][0]].status, "ok")
        r = http.post(f"/api/projects/{self.p.id}/run", json={"plan": [{"op": "enhance/1", "clip": {"step": 0}}]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("only build on a step before it", r.json()["detail"])
        r = http.post(f"/api/projects/{self.p.id}/run", json={"plan": [{"op": "enhance/1", "clip": "c99"}]})
        self.assertEqual(r.status_code, 404)


DRONE = '''group = "add"
[[intent]]
id = "drone"
needs = "none"
title = {en = "Add a Drone…", zh = "添加持续音…"}
about = {en = "A low held note.", zh = "一个低沉的长音。"}
[[intent.param]]
name = "dur_s"
label = {en = "Length (seconds)", zh = "长度（秒）"}
type = "number"
default = 2
[[intent.step]]
op = "music/1"
args = {prompt = "drone", dur_s = "$dur_s"}
what = {en = "Make the drone", zh = "生成持续音"}
'''
OWN = {"add-speech", "add-music", "add-effect"}


class PluginTasksTest(IntentCase):
    """A plugin's own tasks: files of the studio's format in its recipes/ folder."""

    def bring(self, plugin="test.music", text=DRONE, name="drone.toml", **kw):
        d = Path(self.ws, "work", "plugins", plugin, "recipes")
        d.mkdir(exist_ok=True)
        (d / name).write_text(text, encoding="utf-8")
        self.reg = make_registry(self.ws)
        self.ex = Executor(self.ws, self.reg, self.pool, self.artifacts, self.store, budget=lambda: 16.0, **kw)

    def listed(self, clip=None):
        return {i["id"]: i for i in recipes.for_project(self.project(), clip, self.reg, self.ex)}

    def refused(self, text, plugin="test.music"):
        self.bring(plugin, text)
        with self.assertRaises(recipes.RecipeError) as cm:
            recipes.of_plugin(self.reg.get(plugin))
        return cm.exception.message

    def test_they_are_offered_beside_the_studios_own_and_run_by_the_plugin(self):
        self.assertEqual(set(self.listed()), OWN, "a plugin that brings none")
        self.bring()
        got = self.listed()
        self.assertEqual(set(got), OWN | {"test.music:drone"})
        self.assertEqual(list(got)[-1], "test.music:drone", "after the studio's own")
        mine = got["test.music:drone"]
        self.assertEqual(mine["plugin"], {"id": "test.music", "name": self.reg.get("test.music").name})
        self.assertEqual((mine["group"], mine["available"], mine["missing"]), ("add", True, None))
        self.assertEqual(mine["title"], {"en": "Add a Drone…", "zh": "添加持续音…"})
        self.assertEqual(set(self.listed(self.clip)), FIRST | {"test.music:drone"}, "one that needs no clip, with a clip selected too")
        plan, st = self.run_intent("test.music:drone", dur_s=1)
        self.assertEqual(plan["plan"], [{"op": "music/1", "plugin": "test.music", "args": {"prompt": "drone", "dur_s": 1.0}}])
        self.assertEqual(plan["preview"][0]["model"]["id"], "test.music")
        self.assertIn("as the plan asks", plan["preview"][0]["why"]["en"])
        self.assertEqual(st["state"], "done", st)
        self.assertEqual([c.kind for c in self.project().clips.values()].count("music"), 1)
        self.assertEqual(self.runs("test.music"), 1)

    def test_only_the_steps_the_plugin_does_are_its_own(self):
        text = DRONE.replace('group = "add"', 'group = "translate"').replace('needs = "none"', 'needs = "clip"\nkinds = ["audio"]').replace(
            'op = "music/1"\nargs = {prompt = "drone", dur_s = "$dur_s"}', 'op = "transcribe/1"\nclip = "$clip"').replace(
            "Add a Drone", "Subtitle It") + '[[intent.step]]\nop = "translate/1"\nargs = {from = {step = 0}, to = "en"}\nwhat = {en = "Translate", zh = "翻译"}\n'
        self.bring("test.translate", text)
        it = recipes.of_plugin(self.reg.get("test.translate"))[0]
        self.assertEqual([(s["op"], s.get("plugin")) for s in it["steps"]], [("transcribe/1", None), ("translate/1", "test.translate")])
        self.assertIn("test.translate:drone", self.listed(self.clip))
        self.assertNotIn("test.translate:drone", self.listed(), "it needs a clip")

    def test_until_the_plugin_is_set_up_its_task_is_listed_and_cannot_run(self):
        others = {p.id for p in make_registry(self.ws).plugins()} - {"test.music"}
        self.bring(installed=lambda: others)
        mine = self.listed()["test.music:drone"]
        self.assertFalse(mine["available"])
        name = self.reg.get("test.music").name
        self.assertIn(name, mine["missing"]["en"])
        self.assertIn(name, mine["missing"]["zh"])
        got = self.plan("test.music:drone")
        self.assertFalse(got["runnable"])
        self.assertEqual(got["problem"], mine["missing"])
        self.assertEqual(got["preview"][0]["missing"], mine["missing"])
        self.assertTrue(self.listed()["add-effect"]["available"], "the rest are as they were")

    def test_the_studios_own_task_waits_until_a_model_for_it_is_set_up(self):
        """A model that serves the operation but is not set up here is chosen with its download in the reason; the
        task is offered as not available yet and its plan does not run (a run would fail on the missing environment)."""
        others = {p.id for p in make_registry(self.ws).plugins()} - {"test.sfx"}
        self.bring(installed=lambda: others)
        effect = self.listed()["add-effect"]
        self.assertFalse(effect["available"])
        self.assertEqual(effect["missing"], recipes.missing_words("sfx/1"))
        got = self.plan("add-effect", prompt="a door closes", dur_s=1)
        self.assertFalse(got["runnable"])
        self.assertIn(self.reg.get("test.sfx").name, got["preview"][0]["missing"]["en"])
        self.bring(installed=lambda: others | {"test.sfx"})
        self.assertTrue(self.listed()["add-effect"]["available"])
        self.assertTrue(self.plan("add-effect", prompt="a door closes", dur_s=1)["runnable"])

    def test_a_plugin_removed_takes_its_tasks_with_it(self):
        self.bring()
        shutil.rmtree(os.path.join(self.ws, "work", "plugins", "test.music"))
        self.reg = make_registry(self.ws)
        self.ex = Executor(self.ws, self.reg, self.pool, self.artifacts, self.store, budget=lambda: 16.0)
        self.assertNotIn("test.music:drone", self.listed())
        with self.assertRaises(recipes.RecipeError) as cm:
            self.plan("test.music:drone")
        self.assertEqual(cm.exception.status, 404)
        gone = recipes.plugin_missing({"id": "test.music", "name": "Test Music"}, self.reg, self.ex)
        self.assertEqual(gone["en"], "Test Music is not added here any more.")

    def test_a_folder_that_is_not_right_is_refused_with_a_sentence(self):
        step = 'op = "music/1"\nargs = {prompt = "drone", dur_s = "$dur_s"}'
        for text, words in (
                (DRONE.replace(step, step + '\nplugin = "test.sfx"'), "can name only the plugin itself (test.music)"),
                (DRONE.replace(step, 'op = "sfx/1"\nargs = {prompt = "drone", dur_s = "$dur_s"}'), "at least one step must use an operation this plugin does (music/1)"),
                (DRONE.replace(step, 'op = "paint/1"'), "there is no operation called paint/1"),
                (DRONE.replace("Add a Drone…", "Add a " + "Very " * 12 + "Long Drone…"), "its title may be up to 60 characters"),
                (DRONE.replace("A low held note.", "A low held note. " * 20), "its about may be up to 300 characters"),
                (DRONE.replace("Add a Drone…", "add music"), "the studio already has a task called add music"),
                (DRONE.replace("zh = \"添加持续音…\"", 'zh = ""'), "English and in Chinese"),
                (DRONE + "".join(f'[[intent]]\nid = "d{i}"\nneeds = "none"\ntitle = {{en = "Drone {i}", zh = "音 {i}"}}\nabout = {{en = "x", zh = "叉"}}\n'
                                 f'[[intent.step]]\nop = "music/1"\nwhat = {{en = "x", zh = "叉"}}\n' for i in range(12)), "up to 12 tasks, and this one has 13")):
            self.assertIn(words, self.refused(text), text[:60])
        # in the studio it brings none, says why, and the rest are as they were
        problems = []
        self.assertEqual({i["id"] for i in recipes.everything(self.reg, problems)}, FIRST)
        self.assertEqual([p[0] for p in problems], ["test.music"])
        self.assertIn("up to 12 tasks", problems[0][1])
        self.assertEqual(set(self.listed()), OWN)
        # and it is not added in the first place
        from kakapo.runtime import plugins_cli

        m, said = plugins_cli.check_folder(os.path.join(self.ws, "work", "plugins", "test.music"))
        self.assertEqual(m.id, "test.music")
        self.assertTrue(any("up to 12 tasks" in x for x in said), said)

    def test_the_plugins_list_and_the_add_preview_name_its_tasks(self):
        from kakapo.studio import plugins_api

        self.bring()
        p = self.reg.get("test.music")
        want = [{"id": "test.music:drone", "group": "add", "title": {"en": "Add a Drone…", "zh": "添加持续音…"}}]
        self.assertEqual(plugins_api.tasks_of(p), want)
        self.assertEqual(plugins_api.entry(p, self.ws)["tasks"], want)
        self.assertEqual(plugins_api.entry(self.reg.get("test.sfx"), self.ws)["tasks"], [])
        staged = os.path.join(self.ws, "staged")
        shutil.copytree(p.folder, staged)
        seen = plugins_api.add_preview(Path(staged), self.ws, self.reg)
        self.assertEqual(seen["tasks"], want)

    def test_over_http_with_its_plugin_in_its_name(self):
        self.bring()
        app = FastAPI()
        jobs_api.mount(app, self.ws, pool=self.pool)
        http = TestClient(app)
        got = {i["id"]: i for i in http.get("/api/intents").json()}
        self.assertEqual(got["test.music:drone"]["plugin"]["id"], "test.music")
        r = http.post(f"/api/projects/{self.p.id}/intents/test.music%3Adrone/plan", json={"params": {"dur_s": 1}})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["plan"][0]["plugin"], "test.music")
        self.assertTrue(r.json()["runnable"])

    def test_the_template_brings_one(self):
        from kakapo.runtime import plugins_cli
        from kakapo.runtime import registry as rg

        root = Path(__file__).resolve().parents[1] / "sdk" / "template"
        m, said = plugins_cli.check_folder(root)
        self.assertEqual(said, [])
        got = recipes.of_plugin(rg.Plugin(m, None, "installed", str(root)))
        self.assertEqual([(i["id"], i["group"], i["needs"]) for i in got], [("example.tone:timing-tone", "add", "none")])
        self.assertEqual(got[0]["steps"][0]["plugin"], "example.tone")


if __name__ == "__main__":
    unittest.main()


class WordsTest(unittest.TestCase):
    def test_a_language_is_shown_by_its_name(self):
        from kakapo import recipes

        said = recipes._what({"en": "Translate into {to}", "zh": "翻译成 {to}"}, {"to": "ja", "n": 2.0}, {"to"})
        self.assertEqual(said, {"en": "Translate into Japanese", "zh": "翻译成 日语"})
        self.assertEqual(recipes._what({"en": "{to} {n}"}, {"to": "xx", "n": 2.0}, {"to"}), {"en": "xx 2"})
