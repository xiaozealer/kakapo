"""edit_speech/1 on a project's clip (CONTRACTS.md section 8): the words a take says, changed or said another way, as a
new take; the Change the Words task that plans it, starting with what the clip says. Run through the stand-in plugins of
tests/plugins (test.transcribe, test.edit) in real worker processes."""
import json
import os
import unittest

from kakapo import recipes
from kakapo.ops import bindings
from kakapo.ops.bindings import take_words, word_edits
from kakapo.runtime.executor import PlanError
from tests.test_bindings_more import PlanCase, write_wav

SAID = "part 1 part 2 part 3"  # what test.transcribe hears in the 4.5 s recording


class WordEditsTest(unittest.TestCase):
    def test_one_edit_of_whole_words(self):
        self.assertEqual(word_edits("The street is quiet,", "The street is busy,"), [{"kind": "replace", "start": 14, "end": 19, "text": "busy"}])
        self.assertEqual(word_edits("quiet", "quieter"), [{"kind": "replace", "start": 0, "end": 5, "text": "quieter"}], "not inside a word")
        self.assertEqual(word_edits("Thanks for having me.", "Thanks so much for having me."), [{"kind": "insert", "start": 7, "end": 7, "text": "so much "}])
        self.assertEqual(word_edits("I like bread a lot.", "I like bread."), [{"kind": "delete", "start": 12, "end": 18}])
        self.assertEqual(word_edits("我很喜欢面包。", "我很喜欢米饭。"), [{"kind": "replace", "start": 4, "end": 6, "text": "米饭"}], "a character at a time")
        self.assertEqual(word_edits("same", "same"), [])


class EditSpeechTest(PlanCase):
    def transcribe(self):
        st = self.run_plan([{"op": "transcribe/1", "clip": self.clip}])
        self.assertEqual(st["state"], "done", st)
        return self.project().clip(self.clip)

    def edit(self, **args):
        seen = os.path.join(self.ws, "seen.json")
        os.environ["TEST_EDIT_SEEN"] = seen
        try:
            st = self.run_plan([{"op": "edit_speech/1", "clip": self.clip, "args": args}])
        finally:
            del os.environ["TEST_EDIT_SEEN"]
        with open(seen) as f:
            return st, json.load(f)

    def test_new_words_become_a_new_take_that_knows_what_it_says(self):
        self.assertEqual(take_words(self.transcribe()), SAID)
        st, item = self.edit(words="part 1 part two part 3")
        self.assertEqual(st["state"], "done", st)
        self.assertEqual(st["steps"][0]["plugin"]["id"], "test.edit")
        self.assertEqual((item["text"], item["edits"]), (SAID, [{"kind": "replace", "start": 12, "end": 13, "text": "two"}]))
        c = self.project().clip(self.clip)
        self.assertEqual((len(c.takes), c.chosen, c.status), (2, 1, "ok"))
        self.assertEqual(self.artifacts.record(c.take)["op"], "edit_speech/1")
        self.assertEqual(self.samples(c.take).shape, self.samples(self.source_key).shape)
        self.assertEqual(c.payload["said"], {c.take: "part 1 part two part 3"})
        self.assertEqual(take_words(c), "part 1 part two part 3", "the next edit starts from it, not the old transcript")
        st, item = self.edit(words="part one part two part 3")
        self.assertEqual(st["state"], "done", st)
        self.assertEqual((item["text"], item["edits"]), ("part 1 part two part 3", [{"kind": "replace", "start": 5, "end": 6, "text": "one"}]))
        self.store.choose_take(self.p.id, self.clip, 0)
        self.assertEqual(take_words(self.project().clip(self.clip)), SAID, "the first take still says what it said")

    def test_how_it_is_said_goes_over_all_of_it(self):
        self.transcribe()
        st, item = self.edit(words=SAID, how="  warmer and   slower ")
        self.assertEqual(st["state"], "done", st)
        self.assertEqual(item["edits"], [{"kind": "emotion", "start": 0, "end": len(SAID), "desc": "warmer and slower"}])
        st, item = self.edit(words="part 1 part 2", how="sad")
        self.assertEqual([e["kind"] for e in item["edits"]], ["emotion", "delete"], "both, in passes")

    def test_what_cannot_be_edited_says_why_before_anything_runs(self):
        with self.assertRaises(PlanError) as cm:
            self.ex.start(self.p.id, [{"op": "edit_speech/1", "clip": self.clip, "args": {"words": "new words"}}])
        self.assertIn("transcribe the clip first", cm.exception.message)
        self.transcribe()
        for args, words in (({}, "Say what it should say"), ({"words": SAID}, "The words are the same"),
                            ({"edits": [{"kind": "pitch", "start": 0, "end": 4, "semitones": 3}]}, "Pitch must be")):
            with self.assertRaises(PlanError, msg=args) as cm:
                self.ex.start(self.p.id, [{"op": "edit_speech/1", "clip": self.clip, "args": args}])
            self.assertIn(words, cm.exception.message)
        long_key = self.artifacts.put(write_wav(os.path.join(self.ws, "long.wav"), secs=41, channels=1), name="long.wav")
        _, c = self.store.add_clip(self.p.id, self.track, [long_key], name="long", start_s=30.0, payload={"text": "a long talk"})
        with self.assertRaises(PlanError) as cm:
            self.ex.start(self.p.id, [{"op": "edit_speech/1", "clip": c.id, "args": {"words": "a short talk"}}])
        self.assertIn("at most 40 s at once", cm.exception.message)

    def test_the_word_editor_s_edits_go_through_and_are_refused_once_the_words_changed(self):
        """The line editor on a clip sends its marks with the words it marked; another take since then is refused."""
        self.transcribe()
        marks = [{"kind": "emotion", "start": 0, "end": 4, "type": "happy", "level": 2}]
        st, item = self.edit(edits=marks, text=SAID)
        self.assertEqual(st["state"], "done", st)
        self.assertEqual((item["text"], item["edits"]), (SAID, marks))
        with self.assertRaises(PlanError) as cm:
            self.ex.start(self.p.id, [{"op": "edit_speech/1", "clip": self.clip, "args": {"edits": marks, "text": "other words"}}])
        self.assertIn("says something else now", cm.exception.message)
        with self.assertRaises(PlanError):
            self.ex.start(self.p.id, [{"op": "edit_speech/1", "clip": self.clip, "args": {"edits": marks, "text": 3}}])

    def test_transcribing_with_no_language_asks_for_a_model_that_finds_it_out(self):
        tr = bindings.BINDINGS["transcribe/1"]
        step = {"op": "transcribe/1", "clip": self.clip}
        self.assertEqual(tr.needs(step, self.project()), ["lang:detect"], "nothing known: never a one-language model")
        self.assertEqual(tr.needs({**step, "args": {"lang": "zh"}}, self.project()), ["lang:zh"])
        self.assertEqual(tr.needs({**step, "clip": {"step": 0}}, self.project()), ["lang:detect"])
        self.transcribe()
        self.assertEqual(tr.needs(step, self.project()), [f"lang:{self.project().clip(self.clip).checks['transcript']['lang']}"],
                         "the language an earlier transcript found")

    def test_the_task_starts_with_what_the_clip_says_and_plans_the_step(self):
        def task():
            return next(i for i in recipes.for_project(self.project(), self.clip, self.reg, self.ex) if i["id"] == "edit-words")

        it = task()
        self.assertTrue(it["available"], it)
        self.assertEqual([(p["name"], p.get("value")) for p in it["params"]], [("words", ""), ("how", None)], "nothing known yet")
        self.transcribe()
        self.assertEqual(task()["params"][0]["value"], SAID)
        got = recipes.plan("edit-words", self.project(), self.clip, {"words": "part 1 part 2", "how": ""}, self.ex)
        self.assertTrue(got["runnable"], got)
        self.assertEqual(got["plan"], [{"op": "edit_speech/1", "clip": self.clip, "args": {"words": "part 1 part 2"}}])
        self.assertEqual(got["preview"][0]["model"]["id"], "test.edit")
        self.assertIn("edit_speech", bindings.BINDINGS["edit_speech/1"].op)
