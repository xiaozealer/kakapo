"""Templates (templates/*.toml): ready starts beside opening a book, made by the server, listed by the page; and the
script format their scripts are written in ("Name: what they say"), split by its names."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from kakapo import script, templates
from kakapo.studio.page import read_page
from tests.helpers import WorkspaceCase, clip, speech_engine
from tests.studio_sources import frontend

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
PAGE = read_page()


class TemplateFilesTest(unittest.TestCase):
    def test_the_templates_here_load_in_their_order(self):
        xs = templates.load()
        self.assertEqual([x["id"] for x in xs], ["podcast", "drama", "voiceover", "recording"])
        self.assertEqual({x["start"] for x in xs}, {"script", "timeline"})

    def test_every_icon_is_one_the_page_has(self):
        for x in templates.load():
            self.assertIn(f'<symbol id="i-{x["icon"]}"', PAGE, x["id"])

    def test_the_scripts_split_by_their_names_in_both_languages(self):
        xs = {x["id"]: x for x in templates.load()}
        for tid, names in (("podcast", ({"Maya", "Leo"}, {"小雨", "阿杰"})), ("drama", ({"NARRATOR", "Ada", "Tom"}, {"NARRATOR", "阿兰", "小汤"}))):
            for lang, want in zip(("en", "zh"), names):
                lines, method = script.split_text(xs[tid]["script"][lang], ["NARRATOR"], use_llm=False)
                self.assertEqual(method, "script", (tid, lang))
                self.assertEqual({x["label"] for x in lines}, want, (tid, lang))
                self.assertFalse(any(x["text"].startswith(("[", "［")) for x in lines))  # directions are not spoken
        lines, method = script.split_text(xs["voiceover"]["script"]["en"], ["NARRATOR"], use_llm=False)
        self.assertNotEqual(method, "script")  # prose: split like a book
        self.assertEqual({x["label"] for x in lines}, {"NARRATOR"})

    def test_each_script_template_sets_up_its_own_music_and_sounds(self):
        xs = {x["id"]: x for x in templates.load()}
        self.assertEqual([(m["task"], m["at"]) for m in xs["podcast"]["make"]], [("add-music", "start"), ("add-music", "end")])
        self.assertEqual([(m["task"], m["at"]) for m in xs["drama"]["make"]], [("add-effect", "cues")])
        self.assertEqual([(m["task"], m["at"]) for m in xs["voiceover"]["make"]], [("add-music", "under")])
        for lang in ("en", "zh"):
            todo = templates.todo(xs["drama"], lang)
            self.assertEqual(len(todo), 3, lang)  # rain, knocks, the door: one sound for each cue in brackets
            lines, _ = script.split_text(xs["drama"]["script"][lang], ["NARRATOR"], use_llm=False)  # as Split into Lines splits it
            for x in todo:
                self.assertEqual(x["task"], "add-effect")
                self.assertTrue(lines[x["line"]]["text"].startswith(x["quote"]), (lang, x))
            self.assertEqual([x["at"] for x in todo], ["line", "line", "after"])
            self.assertEqual(todo[0]["line"], 0)
            self.assertEqual(lines[todo[1]["line"]]["label"], "Ada" if lang == "en" else "阿兰")  # the knocks: before Ada answers
            self.assertEqual(todo[2]["line"], len(lines) - 1)  # the door shuts after the last line
            self.assertTrue(all(x["prompt"] and x["prompt"][0] not in "[［" for x in todo))
        self.assertEqual(templates.todo(xs["podcast"], "zh")[0]["prompt"], xs["podcast"]["make"][0]["prompt"]["zh"])

    def test_cues_of_prose_and_a_script_without_them(self):
        self.assertEqual(templates.cues("A story.\n[Rain]\nIt went on."), [])  # prose: no script, no cues
        self.assertEqual(templates.cues("Anna: Hi.\nBen: Hello."), [])
        self.assertEqual(templates.cues("[Rain]\n[Wind]\nAnna: Hi.\nBen: Hello.\n[Door]"), [("Rain", 0, False), ("Wind", 0, False), ("Door", 1, True)])

    def test_the_podcast_says_who_its_hosts_are(self):
        x = next(y for y in templates.load() if y["id"] == "podcast")
        self.assertEqual(templates.cast(x, "en"), {"Maya": {"gender": "female", "age": "young"}, "Leo": {"gender": "male", "age": "young"}})
        self.assertEqual(set(templates.cast(x, "zh")), {"小雨", "阿杰"})
        drama = next(y for y in templates.load() if y["id"] == "drama")  # and the drama its two characters
        self.assertEqual(templates.cast(drama, "en"), {"Ada": {"gender": "female", "age": "middle-aged"}, "Tom": {"gender": "male", "age": "young"}})
        self.assertEqual(set(templates.cast(drama, "zh")), {"阿兰", "小汤"})

    def test_every_script_template_says_generate_all_is_the_one_button(self):
        for x in templates.load():
            if x["start"] == "script":
                self.assertIn("ress Generate All", x["next"]["en"], x["id"])
                self.assertIn("全部生成", x["next"]["zh"], x["id"])

    def test_the_voiceover_is_a_30_second_piece_and_its_copy_is_about_that_long(self):
        from kakapo.studio import chapter_strip

        x = next(y for y in templates.load() if y["id"] == "voiceover")
        self.assertEqual(x["target_s"], 30.0)
        for lang in ("en", "zh"):
            lines, _ = script.split_text(x["script"][lang], ["NARRATOR"], use_llm=False)
            read = chapter_strip.layout("/nowhere", [{"text": l["text"], "voice": "NARRATOR"} for l in lines], lang=lang)["duration_s"]
            self.assertLess(abs(read - 30), 4, lang)  # Fit has little to do on the copy as it comes
        self.assertEqual({y["id"]: y.get("target_s") for y in templates.load() if y["start"] == "script"}, {"podcast": None, "drama": None, "voiceover": 30.0})

    def test_a_faster_line_without_audio_is_drawn_shorter(self):
        from kakapo.studio import chapter_strip

        one = lambda **more: chapter_strip.layout("/nowhere", [{"text": "A line of some length to read.", "voice": "NARRATOR", **more}], lang="en")["duration_s"]  # noqa: E731
        self.assertAlmostEqual(one(speed=1.25), one() / 1.25, places=4)
        self.assertAlmostEqual(one(req={"speed": 0.8}), one() / 0.8, places=4)

    def test_a_broken_template_names_its_file(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "x.toml").write_text('id = "x"\nstart = "script"\nicon = "mic"\ntitle = {en = "X"}\n', encoding="utf-8")
            with self.assertRaisesRegex(templates.TemplateError, "title must give en and zh"):
                templates.load(d)
            (Path(d) / "x.toml").write_text('id = "x"\nstart = "radio"\n', encoding="utf-8")
            with self.assertRaisesRegex(templates.TemplateError, "start must be one of"):
                templates.load(d)
            head = 'id = "x"\nstart = "script"\nicon = "mic"\n' + "".join(f'{k} = {{en = "X", zh = "X"}}\n' for k in ("title", "about", "next", "script"))
            for make, why in (('task = "add-speech"\nat = "start"', "one of the tasks"), ('task = "add-music"\nat = "middle"', "where a add-music goes"),
                              ('task = "add-music"\nat = "start"\ndur_s = 12', "prompt must give en and zh"),
                              ('task = "add-music"\nat = "start"\nprompt = {en = "a", zh = "b"}', "dur_s of a add-music"),
                              ('task = "add-effect"\nat = "cues"\nprompt = {en = "a", zh = "b"}', "no prompt")):
                (Path(d) / "x.toml").write_text(head + "[[make]]\n" + make + "\n", encoding="utf-8")
                with self.assertRaisesRegex(templates.TemplateError, why):
                    templates.load(d)
            for target in ("2", "601", '"30"'):
                (Path(d) / "x.toml").write_text(head + f"target_s = {target}\n", encoding="utf-8")
                with self.assertRaisesRegex(templates.TemplateError, "target_s is the length"):
                    templates.load(d)
            for who, why in (('name = {en = "X", zh = "X"}\ngender = "other"\nage = "young"', "gender is one of"),
                             ('name = {en = "Zed", zh = "Zed"}\ngender = "male"\nage = "young"', "has no lines of Zed")):
                (Path(d) / "x.toml").write_text(head.replace('script = {en = "X", zh = "X"}', 'script = {en = "X: hi", zh = "X：你好"}') + "[[cast]]\n" + who + "\n", encoding="utf-8")
                with self.assertRaisesRegex(templates.TemplateError, why):
                    templates.load(d)


class CastByProfileTest(unittest.TestCase):
    CARDS = {"Ana": {"profile": {"gender": "女", "age": "青年"}}, "Bea": {"profile": {"gender": "女", "age": "中年"}},
             "Cal": {"profile": {"gender": "男", "age": "中年"}}, "Dan": {"profile": {"gender": "男", "age": "青年"}},
             "Old": {"profile": {"gender": "男", "age": "老年"}}, "Kid": {"profile": {"gender": "女", "age": "儿童"}}}

    def test_each_speaker_gets_a_free_voice_of_their_gender_and_age(self):
        from kakapo.casting import cast

        hosts = {"Maya": {"gender": "female", "age": "young"}, "Leo": {"gender": "male", "age": "young"}}
        got, left = cast.by_profile(hosts, self.CARDS)
        self.assertEqual(({c: m["voice"] for c, m in got.items()}, left), ({"Maya": "Ana", "Leo": "Dan"}, []))
        self.assertIn("young female", got["Maya"]["reason"])
        got, left = cast.by_profile(hosts, self.CARDS, taken={"Ana", "Dan"})  # speaking for someone else: the next band that fits
        self.assertEqual(({c: m["voice"] for c, m in got.items()}, left), ({"Maya": "Bea", "Leo": "Cal"}, []))
        got, left = cast.by_profile({"A": {"gender": "female", "age": "young"}, "B": {"gender": "female", "age": "young"}}, self.CARDS,
                                    counts={"B": 9, "A": 2})  # more lines choose first; two people never share a voice
        self.assertEqual({c: m["voice"] for c, m in got.items()}, {"B": "Ana", "A": "Bea"})
        got, left = cast.by_profile({"Leo": {"gender": "male", "age": "young"}}, {"Kid": self.CARDS["Kid"], "Old": self.CARDS["Old"]})
        self.assertEqual((got, left), ({}, ["Leo"]))  # nothing fits: no voice rather than a wrong one


class ScriptFormatTest(unittest.TestCase):
    def test_a_script_is_split_by_its_names(self):
        rows = script.script_lines("[Rain]\nAnna: Hello there. How are you?\nBen: Fine.\nNarrator: They sat down.\n")
        self.assertEqual(rows, [("Anna", "Hello there. How are you?"), ("Ben", "Fine."), ("Narrator", "They sat down.")])
        lines, method = script.split_text("Anna: Hello.\nBen: Hi.\n旁白：他们坐下了。", ["NARRATOR", "Anna"], use_llm=False, narrator="NARRATOR")
        self.assertEqual(method, "script")
        self.assertEqual([(x["label"], x["voice"], x["mood"]) for x in lines], [("Anna", "Anna", "auto"), ("Ben", "NARRATOR", "auto"), ("NARRATOR", "NARRATOR", "auto")])

    def test_prose_with_a_colon_is_not_a_script(self):
        self.assertIsNone(script.script_lines("He said one thing: no.\nThen he left, and the door shut behind him.\nIt rained."))
        self.assertIsNone(script.script_lines("Note: only one line like this."))
        self.assertIsNone(script.script_lines('"Wait," she said. "Who: you?"\nAnna: yes.'))

    def test_a_long_speech_is_cut_at_its_sentences(self):
        long = " ".join(f"This is sentence number {k} of a long speech." for k in range(12))
        lines, _ = script.split_text(f"Anna: {long}\nBen: Short.", ["NARRATOR"], use_llm=False)
        self.assertGreater(sum(x["label"] == "Anna" for x in lines), 1)
        self.assertTrue(all(len(x["text"]) <= script.MAX_LINE[True] for x in lines))


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class TemplateApiTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")]})
        self.engine = speech_engine(self, start=True)
        self.no_llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        self.no_llm.start()
        self.client = TestClient(server.create_app(self.engine))

    def tearDown(self):
        self.client.close()
        self.no_llm.stop()
        self.engine.close()
        super().tearDown()

    def test_the_list_has_no_script_text(self):
        xs = self.client.get("/api/templates").json()["templates"]
        self.assertEqual(xs[0]["id"], "podcast")
        self.assertEqual(set(xs[0]), {"id", "icon", "start", "title", "about", "next", "needs"})

    def test_a_script_template_is_a_chapter_of_your_own_with_its_script(self):
        r = self.client.post("/api/templates/podcast?lang=zh")
        self.assertEqual(r.status_code, 200, r.text)
        r = r.json()
        self.assertEqual(r["start"], "script")
        c = next(c for c in r["chapters"] if c["n"] == r["chapter"])
        self.assertEqual(c["title"], "播客")
        got = self.client.get(f"/api/books/000000000000/chapters/{r['chapter']}").json()
        self.assertIn("小雨：", got["text"])
        parsed = self.client.post("/api/parse", json={"text": got["text"]}).json()  # no LLM needed: the names say who speaks
        self.assertEqual(parsed["method"], "script")
        self.assertEqual(set(parsed["unknown"]), {"小雨", "阿杰"})

    def test_a_script_template_sets_up_its_sounds_until_each_is_made(self):
        r = self.client.post("/api/templates/drama").json()
        url = f"/api/books/000000000000/chapters/{r['chapter']}"
        todo = self.client.get(url).json()["chapter"]["todo"]
        self.assertEqual([x["prompt"] for x in todo], ["Rain on a tin roof. A clock ticks.", "Three slow knocks.", "The door shuts. The rain is quieter."])
        left = self.client.delete(url + "/todo/1").json()["todo"]  # made (or not wanted): no longer offered
        self.assertEqual([x["prompt"] for x in left], ["Rain on a tin roof. A clock ticks.", "The door shuts. The rain is quieter."])
        self.assertEqual(self.client.delete(url + "/todo/5").status_code, 404)
        self.client.delete(url + "/todo/0"), self.client.delete(url + "/todo/0")
        self.assertNotIn("todo", self.client.get(url).json()["chapter"])
        self.assertEqual(self.client.delete("/api/books/" + "a" * 12 + "/chapters/1/todo/0").status_code, 400)  # only chapters of your own

    def test_the_podcast_hosts_are_cast_with_no_llm(self):
        self.write_json("clone/bank/bank.json", {v: [clip(v.lower())] for v in ("NARRATOR", "Ana", "Bea", "Dan")})
        self.write_json("clone/bank/voice_cards.json", {v: {**c, "sound": {}} for v, c in CastByProfileTest.CARDS.items() if v in ("Ana", "Bea", "Dan")})
        self.engine.load_bank()
        r = self.client.post("/api/templates/podcast").json()
        cast = self.client.get(f"/api/books/000000000000/chapters/{r['chapter']}").json()["chapter"]["cast"]
        self.assertEqual(cast, {"Maya": {"gender": "female", "age": "young"}, "Leo": {"gender": "male", "age": "young"}})
        text = self.client.get(f"/api/books/000000000000/chapters/{r['chapter']}").json()["text"]
        parsed = self.client.post("/api/parse", json={"text": text}).json()
        self.assertEqual(set(parsed["unknown"]), {"Maya", "Leo"})
        lines = [{"label": x["label"], "voice": x["voice"], "text": x["text"]} for x in parsed["lines"]]
        got = self.client.post("/api/cast", json={"lines": lines, "profiles": cast, "only": ["Maya", "Leo"]})  # the LLM is not there
        self.assertEqual(got.status_code, 200, got.text)
        got = got.json()
        self.assertEqual(({c: m["voice"] for c, m in got["cast"].items()}, got["unknown"]), ({"Maya": "Ana", "Leo": "Dan"}, []))
        self.assertEqual({(x["label"], v) for x, v in zip(lines, got["voices"]) if x["label"] != "NARRATOR"}, {("Maya", "Ana"), ("Leo", "Dan")})
        lines[0]["voice"], lines[0]["label"] = "Ana", "Guest"  # Ana already speaks for someone else here: Maya gets the other woman's voice
        got = self.client.post("/api/cast", json={"lines": lines, "profiles": cast, "only": ["Maya", "Leo"]}).json()
        self.assertEqual(got["cast"]["Maya"]["voice"], "Bea")
        self.assertEqual(self.client.post("/api/cast", json={"lines": lines, "profiles": {}}).status_code, 503)  # the others: the LLM, as before

    def test_the_voiceover_keeps_its_length_target_which_can_be_changed(self):
        r = self.client.post("/api/templates/voiceover").json()
        url = f"/api/books/000000000000/chapters/{r['chapter']}"
        self.assertEqual(self.client.get(url).json()["chapter"]["target_s"], 30.0)
        self.assertEqual(self.client.put(url + "/target", json={"target_s": 15}).json(), {"target_s": 15.0})
        self.assertEqual(self.client.put(url + "/target", json={"target_s": 0.2}).status_code, 400)
        self.assertEqual(self.client.put(url + "/target", json={"target_s": None}).json(), {"target_s": None})
        self.assertNotIn("target_s", self.client.get(url).json()["chapter"])
        self.assertEqual(self.client.put("/api/books/0123456789ab/chapters/1/target", json={"target_s": 9}).status_code, 400)

    def test_a_timeline_template_is_a_project_that_says_its_first_step(self):
        r = self.client.post("/api/templates/recording").json()
        self.assertEqual(r["start"], "timeline")
        p = self.client.get(f"/api/projects/{r['project']}").json()
        self.assertEqual(p["name"], "From a Recording or Video")
        self.assertEqual(p["tracks"], [])  # importing the file makes its own track
        self.assertEqual(p["template"]["id"], "recording")
        self.assertIn("Import the file", p["template"]["next"]["en"])

    def test_no_such_template(self):
        self.assertEqual(self.client.post("/api/templates/nope").status_code, 404)


class TemplatePageTest(unittest.TestCase):
    def test_the_new_menu_starts_from_a_template(self):
        self.assertIn('id="new-tpl"', PAGE)
        self.assertIn('<dialog id="tplsheet"', PAGE)
        self.assertIn('$("new-tpl").onclick = () => { newShut(); openTemplates(); };', PAGE)
        self.assertIn('tile(":book", "book", t("Audiobook")', PAGE)  # the audiobook is one of the starts
        self.assertIn("/api/templates/${encodeURIComponent(id)}?lang=", PAGE)

    def test_the_chapter_strip_offers_what_a_template_set_up(self):
        self.assertIn('<div class="ab-todo" id="abtodo"', PAGE)
        self.assertIn("todo: (r.chapter || {}).todo || []", PAGE)  # kept with the chapter on screen
        self.assertIn('pjIntent(x.task, {track, todo: {n: ch.chapter.n, i}, values: {prompt: x.prompt, dur_s: dur, start_s: r3(at)}});', PAGE)
        self.assertIn("await pjRunPlan(r.plan, rows); if (todo) abTodoDone(todo.n, todo.i, true);", PAGE)  # made: no longer offered
        self.assertIn("/api/books/${OWN_BOOK}/chapters/${n}/todo/${i}", PAGE)

    def test_the_strip_shows_the_reading_against_a_length_target_and_fits_it(self):
        self.assertIn('id="abtarget"', PAGE)
        self.assertIn(".ab-target[hidden], .ab-todo[hidden] { display: none; }", PAGE)  # a chapter without a target shows none
        self.assertIn("target_s: (r.chapter || {}).target_s || null};", PAGE)
        self.assertIn("abTodoRender(); abTargetRender(); abTime();", PAGE)
        self.assertIn("speed: l.speed || 1, res:", PAGE)  # the estimate of a line not made yet follows its speed
        self.assertIn("/api/books/${OWN_BOOK}/chapters/${ch.chapter.n}/target", PAGE)
        self.assertIn("f = speech / want", PAGE)  # the pauses between lines stay; only the speech is made faster or slower
        self.assertIn("dur: OWNCH && OWNCH.target_s ? Math.ceil(OWNCH.target_s)", PAGE)  # a bed under the whole piece: as long as the target

    def test_the_music_bed_follows_the_target(self):
        self.assertIn("if (OWNCH === ch && was && r.target_s && Math.abs(was - r.target_s) >= 0.05) abBedFollow(was, r.target_s);", PAGE)
        self.assertIn("pjStart(c) < 0.5 && Math.abs(pjDur(c) - was) < 1", PAGE)  # the bed: from the top, as long as the old target
        self.assertIn("await pjClipSet(bed.id, {trim: {start_s: r3(from), end_s: r3(from + Math.min(now, has)), fade_out_s: fade}});", PAGE)  # shorter: trimmed
        self.assertIn("fade = cut ? r3(Math.min(BED_FADE, now / 4)) : 0;", PAGE)  # cut short of its own ending: it fades out
        self.assertIn("await pjClipSet(bed.id, {trim: {start_s: 0, end_s: null, fade_out_s: 0}});", PAGE)  # made again: its own ending
        self.assertIn("g.gain.linearRampToValueAtTime(0, t1);", PAGE)  # and the page plays the fade as the mixdown makes it
        self.assertIn('class="pj-fade"', frontend("features/timeline/Timeline.vue"))
        self.assertIn("fade: fade * pps", frontend("features/timeline/controller.ts"))  # and draws it on the clip
        self.assertIn('pjRunPlan([{op: "music/1", clip: bed.id, args: {dur_s: Math.ceil(now)}}]', PAGE)  # longer: a new take of the same clip

    def test_generate_all_is_one_button_and_never_claims_what_it_did_not_make(self):
        self.assertIn('if (MODE === "own" && !lines().length) {', PAGE)  # text not split yet: split first
        self.assertIn("if (!(await split()) || !here() || !lines().length) return;", PAGE)  # stay on the same chapter
        self.assertIn("stuck = !STOP && part.every(i => !L[i].res);", PAGE)  # no model: it stops at once, not after every line
        self.assertIn("if (left) return genFailed(left);", PAGE)  # before the toast that says all were made
        self.assertIn('t("Open Models"))) openSetup();', PAGE)
        self.assertIn('if (MODE === "own" && abTodo().length) abTodoMakeAll();', PAGE)  # then the music and sounds, as one plan

    def test_set_up_makes_everything_as_one_plan(self):
        self.assertIn("data-todoall", PAGE)
        self.assertIn("steps.push(...(r.plan || [])); rows.push(...pjPlanRows(r));", PAGE)
        self.assertIn("for (let i = list.length - 1; i >= 0; i--) await abTodoDone(ch.chapter.n, i, true);", PAGE)

    def test_a_split_casts_the_speakers_a_template_describes(self):
        self.assertIn("cast: (r.chapter || {}).cast || null,", PAGE)
        self.assertIn("const hosts = ownProfiles() ? (r.unknown || []).filter(c => c in OWNCH.cast) : [];", PAGE)
        self.assertIn("const cast = hosts.length ? await recast(false, hosts) : null;", PAGE)
        self.assertIn("...(profiles && !everyone ? {profiles} : {}), ...(only ? {only} : {})", PAGE)

    def test_an_empty_template_project_shows_its_first_step(self):
        self.assertIn("message: local(project.template?.next)", frontend("features/timeline/controller.ts"))
        self.assertIn('r.method === "script" ? t("speakers from the script\'s names")', PAGE)
