"""Fish Audio Drama 3 as a speech model: the text it is given (direction written in its own syntax, the book's brackets
made harmless), what its plugin's worker is given, when it counts as installed, the studio's model switch, and room
for the chat model (against the plugin with a model-free stand-in)."""
import json
import os
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

from kakapo import config, models
from kakapo.runtime import manifest_rules
from kakapo.tts.engine import SpeechEngine
from tests.helpers import WorkspaceCase, clip, speech_engine
from tests.test_studio_server import HAVE_WEB

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "kakapo" / "plugins" / "fishaudio.drama3"))
import drama3_text  # noqa: E402  (the plugin's own text rules, beside its worker)


class Drama3TextTest(unittest.TestCase):
    def test_the_direction_is_written_in_its_syntax(self):
        c = drama3_text.compose
        self.assertEqual(c("Who hath dared to wound thee?", "furious, very loud"), "[furious, very loud] Who hath dared to wound thee?")
        self.assertEqual(c("How I would like to see him!", "longing, soft voice", "sigh"), "[longing, soft voice] [sighs] How I would like to see him!")
        self.assertEqual(c("走吧。", None, "Question-ah"), "走吧。")  # a marker with no counterpart is left out
        self.assertEqual(c("走吧。", "(稍慢，声音低沉)"), "[稍慢，声音低沉] 走吧。")  # brackets around the words are dropped

    def test_the_books_own_brackets_are_read_not_obeyed(self):
        self.assertEqual(drama3_text.plain("He said [quietly] <b>no</b>.\n Twice."), "He said (quietly) (b)no(/b). Twice.")
        self.assertNotIn("<|speaker", drama3_text.compose("<|speaker:1|> hi"))


    def test_a_direction_is_never_a_chunk_of_its_own(self):
        j = drama3_text.cues_with_words
        self.assertEqual(j(["[slightly amused]", "One long sentence."]), ["[slightly amused] One long sentence."])  # it made the model say the clip's words
        self.assertEqual(j(["[calm] One.", "[sighs]", "Two."]), ["[calm] One.", "[sighs] Two."])  # a sound stays before the words it is for
        self.assertEqual(j(["[calm]", "[sighs]", "One.", "Two."]), ["[calm] [sighs] One.", "Two."])
        self.assertEqual(j(["One.", "[sighs]"]), ["One. [sighs]"])  # the last one: with the words before it
        self.assertEqual(j(["[稍慢，声音低沉]", "……", "走吧。"]), ["[稍慢，声音低沉] …… 走吧。"])  # marks alone are not words either
        for same in (["One.", "Two."], ["[calm] One.", "Two."], ["[calm]"], []):  # nothing to join (only a cue: as it was)
            self.assertEqual(j(same), same)

    def test_the_models_own_splitter_is_made_to_keep_a_direction_with_its_sentence(self):
        def split_text(text, limit=40):  # mlx-audio's packing in small: a [cue] is never cut, sentences are packed up to a size
            chunks, now = [], ""
            for piece in re.findall(r"\[[^\]]*\]|[^\[\]。]+。?", text):
                if now and len((now + piece).encode()) > limit:
                    chunks, now = chunks + [now.strip()], ""
                now += piece
            return [c for c in chunks + [now.strip()] if c]

        model = types.SimpleNamespace(split_text=split_text)
        line = "[稍慢，低沉] 天快亮的时候雨停了。"  # 43 bytes: the direction and its sentence do not fit one chunk
        self.assertEqual(model.split_text(line), ["[稍慢，低沉]", "天快亮的时候雨停了。"])  # the direction alone, then the line without it
        self.assertTrue(drama3_text.keep_cues_with_words(model))
        self.assertEqual(model.split_text(line), [line])
        self.assertEqual(model.split_text("[稍慢] 雨停了。天亮了。我们走吧。大家都跟上。"), ["[稍慢] 雨停了。天亮了。", "我们走吧。大家都跟上。"])  # others as they were
        once = model.split_text
        self.assertTrue(drama3_text.keep_cues_with_words(model))
        self.assertIs(model.split_text, once)  # asked again (another model loaded): not wrapped twice
        self.assertFalse(drama3_text.keep_cues_with_words(types.SimpleNamespace()))  # a library that splits elsewhere: said, not guessed
        self.assertFalse(drama3_text.keep_cues_with_words(None))


class Drama3EngineTest(WorkspaceCase):
    """What the Drama 3 plugin's worker is given for a line (its native request, from the stand-in model's log)."""

    def setUp(self):
        super().setUp()
        self.write_json("clone/bank/bank.json", {"W": [clip("n"), clip("q", text="")]})
        self.log = os.path.join(self.ws, "asked.jsonl")
        self.eng = self.engine()

    def engine(self):
        eng = speech_engine(self, "drama3", log=self.log)
        eng.direction = 1.0  # the direction as it is asked (the studio's strength has its own tests: test_degree)
        return eng

    def asked(self):
        """The native request of the last line the model was given."""
        with open(self.log, encoding="utf-8") as f:
            return [json.loads(x)["req"] for x in f if '"req"' in x][-1]

    def say(self, eng=None, text="Go away.", voice="W", **kw):
        """(result, native request) of a line made now."""
        r = (eng or self.eng).synth(text, voice, use_cache=False, **kw)
        return r, self.asked()

    def test_whole_whisper_is_opt_in_at_studio_strength_and_cached_separately(self):
        self.eng.direction = 0.8
        def take(words):
            return self.eng.synth("Stay close.", "W", ref_id="n", instruct=words)

        plain = take(None)
        whispered = take("whisper throughout")
        self.assertEqual(self.asked()["text"], "<whisper>Stay close.</whisper>")
        self.assertNotEqual(plain["path"], whispered["path"])
        self.assertTrue(take("whisper throughout")["cached"])
        self.assertEqual(take(None)["path"], plain["path"])
        self.eng.direction = 0.0
        self.assertEqual(take("whisper throughout")["path"], plain["path"])

    def test_the_worker_gets_the_line_with_its_direction_and_the_clips_words(self):
        text = lambda **kw: self.say(ref_id="n", **kw)[1]["text"]
        _, r = self.say(ref_id="n", instruct="angry, loud", sound="sigh")
        self.assertEqual((r["text"], r["ref_text"], os.path.basename(r["ref"])), ("[angry, loud] [sighs] Go away.", "text of n", "n.wav"))
        self.assertEqual(text(emotion="sad"), "[sad] Go away.")  # no words: the line's mood
        self.assertEqual(text(emotion="neutral"), "Go away.")
        self.assertEqual([text(emotion="sad", emotion2="fearful", mood_mix=m) for m in (0.3, 0.5)],
                         ["[sad, a little afraid] Go away.", "[sad and afraid] Go away."])  # Mixed with, and its balance
        self.assertEqual(text(emotion="sad", mood_strength=0.3), "[slightly sad] Go away.")  # Mood strength
        path = lambda **kw: self.eng.synth("Go away.", "W", ref_id="n", **kw)["path"]
        self.assertEqual(path(speed=1.3, hold=2.0), path())  # no input for these: the same line
        r1, req1 = self.say(ref_id="n", take=1)
        self.assertNotEqual((r1["path"], req1["seed"]), (path(), 0))  # another take: another seed
        with self.assertRaises(ValueError):
            self.eng.synth("Go away.", "W", ref_id="q")  # a clip without its words cannot be cloned from
        a = self.eng.synth("Go away.", "W", ref_id="n", instruct="angry")
        self.assertEqual((a["cached"], a["mood_by_model"]), (False, "angry"))
        self.assertEqual(self.asked()["text"], "[angry] Go away.")
        with self.assertRaises(ValueError):
            self.eng.synth_target("Go away.", "W", pitch=20)  # no pitch input

    def test_more_clips_of_the_voice_go_beside_the_line_s_clip(self):
        bank = {"W": [clip("n", ep="e1", quality=2.5), clip("q", text=""), clip("same_ep", ep="e1", quality=4.0),
                      clip("best", ep="e2", quality=3.5), clip("good", ep="e3", quality=3.0, dur=9.0),
                      clip("untypical", ep="e4", quality=4.5, own_sim=0.5), clip("sad", ep="e5", emotion="sad", quality=5.0),
                      clip("sad2", ep="e6", emotion="sad")],
                "X": [clip("x", ep="e2", quality=5.0)]}
        self.write_json("clone/bank/bank.json", bank)
        eng = self.engine()
        ids = lambda ref_id, **kw: [r["id"] for r in eng.more_refs(eng.find_ref(ref_id), **kw)]
        # of its mood, typical, with words, other episodes first, the cleanest first; two more at most
        self.assertEqual(ids("n"), ["best", "good"])
        self.assertEqual((ids("n", most=2), ids("n", most=1), ids("n", most=5)), (["best"], [], ["best", "good", "same_ep"]))
        eng.ref_clips = 1  # Voice clips under Models: the line's clip alone, as before 2026-12-02
        self.assertFalse(self.say(eng, ref_id="n")[1].get("more_refs"))
        eng.ref_clips = 3
        self.assertEqual(ids("sad"), ["sad2"])  # a clip of a mood takes clips of its mood
        self.assertEqual(ids("x"), [])  # a voice of one clip
        alone, r = self.say(eng, ref_id="n")
        self.assertEqual((os.path.basename(r["ref"]), [(os.path.basename(m["ref"]), m["ref_text"]) for m in r["more_refs"]]),
                         ("n.wav", [("best.wav", "text of best"), ("good.wav", "text of good")]))
        self.assertFalse(self.say(eng, voice="X", ref_id="x")[1].get("more_refs"))
        with mock.patch.object(eng, "more_refs", lambda ref, most=None: []):
            self.assertNotEqual(eng.synth("Go away.", "W", ref_id="n")["path"], alone["path"])  # other references: another line

    def test_a_line_with_a_mood_is_spoken_from_a_clip_of_that_mood(self):
        bank = {"W": [clip("n", quality=3.0), clip("calm2"), clip("angry1", emotion="angry", quality=2.5), clip("angry2", emotion="angry"),
                      clip("sad1", emotion="sad")]}
        self.write_json("clone/bank/bank.json", bank)
        eng = self.engine()
        ref = lambda **kw: os.path.basename(self.say(eng, "滚出去！", **kw)[1]["ref"])
        self.assertEqual(ref(), "n.wav")  # no mood: the voice's own clip
        self.assertEqual(ref(instruct="愤怒，大声"), "angry1.wav")  # the feeling its words start with
        self.assertEqual(ref(ref_id="n", instruct="愤怒，大声"), "angry1.wav")  # the page sends the voice's default clip
        self.assertEqual(ref(emotion="sad"), "sad1.wav")  # a mood chosen for the line
        self.assertEqual(ref(emotion="melancholic"), "sad1.wav")
        self.assertEqual(ref(instruct="惊讶，提高音调"), "n.wav")  # no surprised clip: as before
        self.assertEqual(ref(instruct="语速稍慢，压低声音"), "n.wav")  # words that name no feeling
        self.assertEqual(ref(ref_id="calm2", instruct="愤怒，大声"), "calm2.wav")  # a clip chosen for the line is kept
        more = self.say(eng, "滚出去！", instruct="愤怒")[1]["more_refs"]
        self.assertEqual([os.path.basename(m["ref"]) for m in more], ["angry2.wav"])  # and its mood's clips beside it

    def test_without_its_environment_a_line_fails_in_one_sentence(self):
        """Made only by its plugin: with no VoxCPM environment its worker cannot start, and the line says so; the chat
        model is not unloaded for it."""
        mac = mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "mlx"})  # exercise the MLX environment path on Linux CI
        mac.start()
        self.addCleanup(mac.stop)
        eng = SpeechEngine(idle_unload_s=0, version="2.0")
        self.addCleanup(eng.close)
        eng.set_version("drama3")
        self.assertEqual(eng.model_name, "Fish Audio Drama 3")  # its plugin's name
        with mock.patch("kakapo.llm.unload") as unload:
            with self.assertRaises(ValueError) as said:
                eng.synth("Go away.", "W", ref_id="n")
            self.assertEqual(str(said.exception), "Fish Audio Drama 3 could not start here: choose another speech model under Models")
            self.assertIn("fishaudio.drama3", eng.speech.unavailable)
            with self.assertRaises(ValueError):
                eng.start()
        unload.assert_not_called()  # the environment is checked first


def runtime_env(ws):
    """Drama 3's environment as set-up makes it: the mlx-audio runtime's lock's (made empty here), marked done."""
    from kakapo.runtime import registry as rg
    from kakapo.runtime import setup

    plugin = rg.load(backend="mlx", platform="darwin-arm64", workspace=ws).get("fishaudio.drama3")
    env = setup.env_dir(plugin, ws)
    (env / "bin").mkdir(parents=True, exist_ok=True)
    (env / "bin" / "python").write_text("")
    (env / setup.DONE).write_text(setup.lock_stamp(plugin))


class Drama3InstalledTest(WorkspaceCase):
    def test_it_needs_its_weights_and_the_mlx_audio_runtimes_environment(self):
        from kakapo.runtime import registry as rg
        from kakapo.runtime import setup
        from kakapo.services import speak

        with mock.patch.dict(os.environ, KAKAPO_BACKEND="mlx"):
            reg = rg.load(platform="darwin-arm64", workspace=self.ws)
            plugin = reg.get("fishaudio.drama3")
            ready = lambda: setup.state(plugin, self.ws)["ready"]
            self.assertFalse(ready())
            d = config.drama3_weights_dir()
            d.mkdir(parents=True)
            (d / "config.json").write_text("{}")
            self.assertTrue(models.weights_ready(models.BY_ID["drama3"]))
            self.assertFalse(ready())  # no environment yet
            self.assertFalse(models.status(models.BY_ID["drama3"])["installed"])
            py = Path(config.voxcpm_python())  # the VoxCPM environment it used to share is not it
            py.parent.mkdir(parents=True)
            py.write_text("")
            self.assertFalse(ready())
            runtime_env(self.ws)  # the runtime's lock's, made for it
            self.assertTrue(ready())
            self.assertTrue(models.status(models.BY_ID["drama3"])["installed"])
            self.assertIn("drama3", [c["id"] for c in speak.choices(reg, self.ws) if c["available"]])
        with mock.patch.object(config, "backend", return_value="cuda"):
            self.assertNotIn("drama3", models.BY_ID)  # the makers' NVIDIA build is a server of its own


class Drama3DefaultTest(unittest.TestCase):
    def test_it_is_the_default_where_it_fits(self):
        mac = mock.patch.object(manifest_rules, "current_platform", return_value="darwin-arm64")
        with mock.patch.object(config, "backend", return_value="mlx"), mac:
            with mock.patch.object(models, "memory_gb", return_value=48.0):
                self.assertEqual(models.default_speech(), "drama3")
                self.assertTrue(models.status(models.BY_ID["drama3"])["default"])
                self.assertFalse(models.status(models.BY_ID["voxcpm2"])["default"])
            with mock.patch.object(models, "memory_gb", return_value=36.0):
                self.assertEqual(models.default_speech(), "voxcpm2")  # 27 GB at its peak does not fit a 36 GB Mac (25 GB budget)
        with mock.patch.object(config, "backend", return_value="cuda"), mock.patch.object(config, "nvidia_gpus", return_value=[]):
            self.assertEqual(models.default_speech(), "voxcpm2")  # local servers are never automatic defaults


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class Drama3StudioTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": [clip("m1", ep="e1"), clip("m2", ep="e2", quality=3.0)]})
        self.log = os.path.join(self.ws, "asked.jsonl")
        py = os.path.join(self.ws, "voxpy")
        open(py, "w").close()
        d = os.path.join(self.ws, "work/models/speech_mlx/drama3")
        os.makedirs(d)
        for f in ("config.json", "codec.safetensors"):
            open(os.path.join(d, f), "w").close()
        runtime_env(self.ws)
        self.env = mock.patch.dict(os.environ, {"KAKAPO_VOXCPM_PYTHON": py, "KAKAPO_BACKEND": "mlx"})
        self.env.start()
        self.server = server
        self.engine = speech_engine(self, "voxcpm2", log=self.log)
        self.llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        self.llm.start()
        self.client = TestClient(server.create_app(self.engine))

    def tearDown(self):
        self.client.close()
        self.llm.stop()
        self.env.stop()
        super().tearDown()

    def asked(self):
        with open(self.log, encoding="utf-8") as f:
            return [json.loads(x) for x in f if '"load"' not in x]

    def test_pair_pins_two_clips_in_order_for_just_one_line(self):
        self.client.post("/api/model", json={"speech": "drama3"})
        self.assertTrue(self.client.get("/api/info").json()["facts"]["reference_pair"])
        self.engine.bank["阿明"].append(clip("m3", emotion="sad"))
        self.engine.direction = 0.8
        line = dict(text="谁在那儿？", voice="阿明", words="全句耳语", ref_id="m2")
        pair = dict(line, support_ref_id="m3")
        batch = self.client.post("/api/tts_many", json={"lines": [line, pair]}).json()["lines"]
        single, pinned = batch
        self.assertEqual([x["id"] for x in single["more_refs"]], ["m1"])
        self.assertEqual((pinned["ref_id"], [x["id"] for x in pinned["more_refs"]]), ("m2", ["m3"]))
        self.assertEqual(pinned["composed"]["words"], "全句耳语")
        self.assertEqual(self.asked()[-1]["together"][1]["text"], "<whisper>谁在那儿？</whisper>")
        self.assertNotEqual(single["path"], pinned["path"])
        for req, expected in zip([line, pair], batch):
            again = self.client.post("/api/tts", json=req).json()
            self.assertTrue(again["cached"])
            self.assertEqual((again["path"], again["composed"]), (expected["path"], expected["composed"]))
        reverse = self.client.post("/api/tts", json=dict(pair, ref_id="m3", support_ref_id="m2", volume=0)).json()
        self.assertEqual((reverse["ref_id"], reverse["more_refs"][0]["id"]), ("m3", "m2"))
        self.assertNotEqual(reverse["path"], pinned["path"])
        self.assertEqual(self.engine.pick_ref("阿明")["id"], "m2")

    def test_pair_fails_closed_before_a_mixed_batch_runs(self):
        self.client.post("/api/model", json={"speech": "drama3"})
        self.engine.bank["阿明"].extend([clip("silent", text="  "), clip("alias", audio="/nowhere/m1.wav")])
        line = dict(text="先别出声。", voice="阿明", ref_id="m1")
        pair = dict(line, support_ref_id="m2")
        invalid = [dict(pair, ref_id=None), dict(pair, ref_id="n1"), dict(pair, voice="NARRATOR")]
        invalid += [dict(pair, support_ref_id=key) for key in ("", "n1", "missing", "m1", "alias", "silent")]
        with mock.patch.object(self.engine, "synth_target") as targeted:
            for bad in invalid:
                batch = {"lines": [dict(line, volume=-1), bad]}
                self.assertEqual(self.client.post("/api/tts_many", json=batch).status_code, 400, bad)
            targeted.assert_not_called()
        self.engine.ref_clips = 1
        self.assertIn("Voice clips", self.client.post("/api/tts", json=pair).json()["detail"])
        self.engine.ref_clips = 3
        with self.assertRaisesRegex(ValueError, "cannot use"):
            self.engine.speech.reference_pair(self.engine.speech.find("voxcpm2"), "阿明", "m1", "m2")

    def test_existing_book_keys_survive_and_explicit_pairs_round_trip(self):
        from kakapo import books
        from kakapo.studio.narration import line_request

        raw = dict(text="我看见了。", voice="阿明", ref_id="m1")
        legacy = line_request(raw)
        self.assertNotIn("support_ref_id", legacy)
        self.assertEqual(line_request({"req": dict(legacy, support_ref_id=None)}), legacy)
        paired = line_request(dict(raw, support_ref_id="m2"))
        self.assertEqual(paired, dict(legacy, support_ref_id="m2"))
        self.assertEqual(line_request({"req": paired}), paired)
        self.assertNotEqual(books.line_key(legacy), books.line_key(paired))

    def test_the_page_s_lines_are_made_together(self):
        self.client.post("/api/model", json={"speech": "drama3"})
        self.engine.batch = 4
        lines = [{"text": f"第{k}句话。", "voice": "阿明", "words": "稍慢" if k == 1 else None} for k in range(3)]
        r = self.client.post("/api/tts_many", json={"lines": lines, "job": "j1"}).json()["lines"]
        self.assertEqual(len(r), 3)
        self.assertTrue(all(x["url"] and x["ref_id"] == "m2" for x in r))
        self.assertEqual(r[1]["composed"]["words"], "稍慢")
        together = self.asked()[-1]
        self.assertEqual(([x["text"] for x in together["together"]], together["batch"]), (["第0句话。", "[稍慢] 第1句话。", "第2句话。"], 4))  # one run, 4 at a time
        again = self.client.post("/api/tts_many", json={"lines": lines}).json()["lines"]
        self.assertTrue(all(x["cached"] for x in again))
        self.assertEqual(self.client.post("/api/tts_many", json={"lines": []}).status_code, 400)
        self.assertEqual(self.client.post("/api/tts_many", json={"lines": [{"text": " ", "voice": "阿明"}] * 2}).status_code, 400)

    def test_switch_to_drama3_speak_in_words_and_make_room_for_the_llm(self):
        m = self.client.get("/api/models").json()
        self.assertIn(("drama3", True), [(o["id"], o["available"]) for o in m["speech"]["options"]])
        self.assertEqual(self.client.post("/api/model", json={"speech": "drama3"}).json()["speech"]["current"], "drama3")
        info = self.client.get("/api/info").json()
        self.assertEqual((info["engine"], info["controls"]["pitch"]), ("Fish Audio Drama 3", False))
        self.assertIn("sigh", info["sounds"])
        self.assertNotIn("Question-ah", info["sounds"])  # a VoxCPM2 marker with no Drama 3 tag is not offered
        self.assertEqual(info["sound_labels"]["sigh"], "sighs")
        shown = [info["sound_labels"][k] for k in info["sounds"]]
        self.assertEqual((len(shown), shown.count("gasps")), (len(set(shown)), 1))  # the pop-up lists each sound once
        w = self.client.post("/api/tts", json={"text": "我走了。", "voice": "阿明", "words": "稍慢，声音低沉", "sound": "sigh"}).json()
        self.assertEqual(w["composed"]["words"], "稍慢，声音低沉")
        self.assertEqual((w["ref_id"], [(m["id"], m["text"]) for m in w["more_refs"]]), ("m2", [("m1", "text of m1")]))  # the inspector lists both
        self.assertTrue(w["more_refs"][0]["url"])
        self.assertEqual(self.asked()[-1]["req"]["text"], "[稍慢，声音低沉] [sighs] 我走了。")
        d = self.client.post("/api/direct", json={"lines": [{"label": "阿明", "voice": "阿明", "text": "走吧。"}], "nums": [1], "mode": "clips"})
        self.assertEqual(d.status_code, 400)  # Drama 3 is directed in words
        self.assertTrue(self.engine.loaded)
        large = mock.patch.object(self.server.llm_builtin, "need_gb", lambda path=None: 20.0)
        with mock.patch("kakapo.memory.budget_gb", lambda: 33.6), large:  # a 48 GB Mac: Drama 3 (27) and a large chat model (20) do not fit together
            r = self.client.post("/api/direct", json={"lines": [{"label": "阿明", "voice": "阿明", "text": "走吧。"}], "nums": [1], "mode": "words"})
        self.assertEqual(r.status_code, 503)  # no LLM in the tests, but first Drama 3 made room for it
        self.assertFalse(self.engine.loaded)
        self.client.post("/api/tts", json={"text": "我走了。", "voice": "阿明"})
        self.assertTrue(self.engine.loaded)
        director = mock.patch.object(self.server.llm_builtin, "need_gb", lambda path=None: 6.3)  # kakapo-director-2b: 5.1 GB + 1.2
        with mock.patch("kakapo.memory.budget_gb", lambda: 33.6), director:  # the studio's small chat model fits beside it, so Drama 3 stays
            self.client.post("/api/direct", json={"lines": [{"label": "阿明", "voice": "阿明", "text": "走吧。"}], "nums": [1], "mode": "words"})
        self.assertTrue(self.engine.loaded)


if __name__ == "__main__":
    unittest.main()


class DirectorSoundsTest(unittest.TestCase):
    """With Drama 3 the director is offered only the sounds Drama 3 has a point tag for, so none it picks is dropped."""

    def test_only_sounds_with_a_tag_are_offered_and_kept(self):
        from kakapo import director

        have = director.sounds_for("drama3")
        tags = [drama3_text.POINT_TAGS[k] for k in have]
        self.assertEqual((sorted(tags), len(tags)), (sorted(set(drama3_text.POINT_TAGS.values())), len(set(tags))))  # every tag, each once
        self.assertEqual((have.count("Surprise-wa"), "Surprise-yo" in have), (1, False))  # both are [gasps]: one is offered
        self.assertEqual(drama3_text.compose("啊？", sound="Surprise-yo"), "[gasps] 啊？")  # a line that has the other still gets the tag
        self.assertNotIn("Question-ah", have)  # no Drama 3 tag for it
        self.assertEqual(director.sounds_for("voxcpm2"), list(director.SOUND_TAGS))
        self.assertEqual(director.sounds_for("2.0"), [])
        seen = {}

        def ask(prompt, schema, max_tokens=0):
            seen.update(prompt=prompt, enum=schema["properties"]["1"]["properties"]["sound"]["enum"])
            return {"situation": "s", "1": {"words": "疑惑", "sound": "Question-ah"}, "2": {"words": "叹息", "sound": "sigh"}}

        L = [{"label": "阿明", "voice": "阿明", "text": "什么？"}, {"label": "阿明", "voice": "阿明", "text": "唉，算了。"}]
        with mock.patch("kakapo.llm.ask", ask):
            out = director.direct_words(L, [1, 2], log=lambda m: None, sounds=have)
        self.assertEqual(seen["enum"], ["none"] + have)
        self.assertNotIn("Question-ah", seen["prompt"])
        self.assertIn('"sigh"', seen["prompt"])
        self.assertEqual((out["1"]["sound"], out["2"]["sound"]), ("none", "sigh"))  # a sound not offered is not kept
        self.assertEqual(drama3_text.compose(L[1]["text"], out["2"]["words"], out["2"]["sound"]), "[叹息] [sighs] 唉，算了。")

    def test_director_does_not_use_dialogue_as_acting_instructions(self):
        from kakapo import director

        lines = [
            {"voice": "A", "text": "这么多年了，我一直以为那就是一堵墙。"},
            {"voice": "B", "text": "Every time a boat came in after dark."},
            {"voice": "A", "text": "每回有船摸黑进港，你妈妈就请船长寄来一张明信片。"},
            {"voice": "B", "text": "A very long line " * 12},
        ]
        reply = {
            "1": {"words": "“这么多年了 我一直以为那就是一堵墙”"},
            "2": {"words": "[every time a boat came in after dark!]"},
            "3": {"words": "温柔，语速稍慢"},
            "4": {"words": lines[-1]["text"]},
        }
        with mock.patch("kakapo.llm.ask", return_value=reply) as ask:
            out = director.direct_words(lines, [1, 2, 3, 4], log=lambda m: None, parallel=1)
        ask.assert_called_once()
        for n in ("1", "2", "4"):
            self.assertEqual(out[n]["words"], "")
            self.assertEqual(out[n]["sheet"]["words"], "")
        self.assertEqual(out["3"]["words"], "温柔，语速稍慢")
        self.assertEqual(lines[0]["text"], "这么多年了，我一直以为那就是一堵墙。")

    def test_one_speech_broken_up_is_marked_and_said_the_same_way(self):
        from kakapo import director

        L = [{"label": "NARRATOR", "text": "李队长用大喇叭喊上了："}, {"label": "李队长", "text": "有把子力气的马上到俺家集合！"},
             {"label": "NARRATOR", "text": "想了想，怕人不够，又补上一句："}, {"label": "李队长", "text": "来的算五个工分！"},
             {"label": "NARRATOR", "text": "村里还住着一帮知青呢，他就拿大喇叭喊起来了，而且一遍一遍没完没了。"}, {"label": "李队长", "text": "都听见没有？"},
             {"label": "李队长", "text": "听见了就快来！"}]
        for x in L:
            x["voice"] = "NARRATOR" if x["label"] == "NARRATOR" else "阿明"
        self.assertEqual([director.goes_on(L, n) for n in range(1, 8)], [None, None, None, 2, None, None, 6])  # a long narration ends the speech
        seen = []
        ask = lambda prompt, schema, **kw: (seen.append(prompt), {"situation": "", **{k: {"words": "豪爽，声音洪亮", "sound": "none"} for k in schema["properties"] if k != "situation"}})[1]
        with mock.patch("kakapo.llm.ask", ask):
            director.direct_words(L, [4], log=lambda m: None)
            self.assertIn("[4] 李队长 (Chinese, goes on with line 2): 来的算五个工分！", seen[-1])
            self.assertIn('A line marked "goes on with line N" is the same speech', seen[-1])
            L[1]["words"] = "豪爽，声音洪亮，语速快"  # decided before (an earlier passage, or Direct This Line)
            director.direct_words(L, [4], log=lambda m: None)
            self.assertIn("[4] 李队长 (Chinese, goes on with line 2: 豪爽，声音洪亮，语速快): 来的算五个工分！", seen[-1])
            director.direct_words(L, [2, 4], log=lambda m: None)
            self.assertIn("[4] 李队长 (Chinese, goes on with line 2): 来的算五个工分！", seen[-1])  # line 2 decided anew in this request: its old words do not count
        # the small chat model did not keep to the rule: the later part of a speech takes the words of the part it goes on with
        L[1].pop("words")
        answers = {"2": "豪爽，声音洪亮，语速快", "4": "兴奋，语气加重，语速稍快", "6": "急切", "7": "平静"}
        ask = lambda prompt, schema, **kw: (seen.append(prompt), {"situation": "", **{k: {"words": answers.get(k, "none"), "sound": "none"} for k in schema["properties"] if k != "situation"}})[1]
        with mock.patch("kakapo.llm.ask", ask):
            out = director.direct_words(L, list(range(1, 8)), log=lambda m: None)
            self.assertEqual([out[str(n)]["words"] for n in (2, 4, 6, 7)], ["豪爽，声音洪亮，语速快"] * 2 + ["急切", "平静"])  # two lines in a row: the director's
            self.assertEqual(out["4"]["sheet"]["words"], "豪爽，声音洪亮，语速快")
        # the narration between says the manner changes: the model says so for that line, and its words stand
        L[2]["text"] = "他突然压低了声音："
        schemas = []
        ask = lambda prompt, schema, **kw: (schemas.append(schema), {"situation": "", **{k: {"words": answers.get(k, "none"), "sound": "none", **({"manner": "changes"} if k == "4" else {})}
                                                                                         for k in schema["properties"] if k != "situation"}})[1]
        with mock.patch("kakapo.llm.ask", ask):
            self.assertEqual(director.direct_words(L, [2, 4], log=lambda m: None)["4"]["words"], "兴奋，语气加重，语速稍快")
        fields = {k: v["properties"] for schema in schemas for k, v in schema["properties"].items() if k != "situation"}
        self.assertIn("manner", fields["4"])  # asked only of the line that goes on
        self.assertNotIn("manner", fields["2"])
        ask = lambda prompt, schema, **kw: (seen.append(prompt), {"situation": "", **{k: {"words": answers.get(k, "none"), "sound": "none"} for k in schema["properties"] if k != "situation"}})[1]
        with mock.patch("kakapo.llm.ask", ask):
            L[2]["text"] = "想了想，怕人不够，又补上一句："
            L[1]["words"] = "豪爽，声音洪亮"  # decided before, and only line 4 asked for
            self.assertEqual(director.direct_words(L, [4], log=lambda m: None)["4"]["words"], "豪爽，声音洪亮")
            L[1].pop("words")
            seen.clear()
            director.direct_words(L * 2, list(range(1, 15)), log=lambda m: None)
            # eight lines a passage, but line 9 goes on with line 7's speech: they stay in one passage
            self.assertEqual([p.split("Lines to decide: ")[1].split("\n")[0] for p in seen], ["1, 2, 3, 4, 5, 6, 7, 8, 9", "10, 11, 12, 13, 14"])


class EndMarkTest(unittest.TestCase):
    """A line cut before a speech made Drama 3 talk on to its length limit; it is given an end mark."""

    def test_a_line_without_an_end_mark_gets_one(self):
        E = drama3_text.ended
        self.assertEqual(E("这时一个村民大喊"), "这时一个村民大喊。")
        self.assertEqual(E("小安听见铃声就跑到了门口，"), "小安听见铃声就跑到了门口。")
        self.assertEqual(E("他说道："), "他说道。")
        self.assertEqual(E("他喊的是“快来”"), "他喊的是“快来”。")  # after the closing mark: the words in it are kept as they are
        for done in ("天亮了。", "快来！", "真的吗？", "我……", "（地方土语：行）。", "“好！”", "He left.", "——"):
            self.assertEqual(E(done), done)
        self.assertEqual(E("and then he said,"), "and then he said.")
        self.assertEqual(drama3_text.compose("村民大喊", "大声"), "[大声] 村民大喊。")
