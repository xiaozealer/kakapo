"""Editing a line's recording: the edits -> dots.tts.edit's instruction (speech_edit.py, the plugin's lowering.py), the
service around its plugin's worker (services/edit.py, here with the plugin's own worker.py and a stand-in model,
tests/edit_standin.py) and the studio's endpoints."""
import importlib.util
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from kakapo import speech_edit as S
from tests import edit_standin
from tests.helpers import WorkspaceCase, clip, speech_engine

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
EN = "To be or not to be, that is the question."


class CompileTest(unittest.TestCase):
    def test_every_edit_becomes_the_models_tag(self):
        # the same strings as the makers' playground compiler gives (checked against it in their environment)
        c = S.compile_edit(EN, [{"kind": "emotion", "start": 0, "end": 18, "type": "sad", "level": 3},
                                {"kind": "pause", "start": 19, "end": 19, "act": "ins", "level": 2},
                                {"kind": "replace", "start": 32, "end": 40, "text": "answer"}])
        self.assertEqual(c["instruction"], '<emo type="sad" level="3">To be or not to be</emo>,<pause act="ins" level="2"/> that is the <sub targ="answer">question</sub>.')
        self.assertEqual(c["target_text"], "To be or not to be, that is the answer.")
        line = "I never said she stole my money."
        c = S.compile_edit(line, [{"kind": "rate", "start": 8, "end": 31, "factor": 0.7}, {"kind": "insert", "start": 31, "end": 31, "text": " again"},
                                  {"kind": "emotion", "start": 2, "end": 7, "desc": "tense, trembling breath"}])
        self.assertEqual(c["instruction"], 'I <emo desc="tense, trembling breath">never</emo> <rate, factor=0.61>said she stole my money</rate><ins> again</ins>.')
        self.assertEqual(c["target_text"], "I never said she stole my money again.")
        c = S.compile_edit(line, [{"kind": "delete", "start": 2, "end": 8}, {"kind": "pitch", "start": 17, "end": 22, "semitones": -5}])
        self.assertEqual(c["instruction"], "I <del>never </del>said she <pitch, semitones=-5>stole</pitch> my money.")
        self.assertEqual(c["target_text"], "I said she stole my money.")
        c = S.compile_edit("你好，我是小明。", [{"kind": "insert", "start": 0, "end": 0, "text": "嗯，"}, {"kind": "pause", "start": 3, "end": 3, "act": "red", "level": 1}])
        self.assertEqual(c["instruction"], '<ins>嗯，</ins>你好，<pause act="red" level="1"/>我是小明。')
        self.assertEqual(c["target_text"], "嗯，你好，我是小明。")

    def test_enhance_wraps_the_whole_line_and_text_is_escaped(self):
        self.assertEqual(S.compile_edit('A & "b"', [], enhance=True)["instruction"], "<enhance>A &amp; &quot;b&quot;</enhance>")
        c = S.compile_edit("Fine.", [{"kind": "emotion", "start": 0, "end": 4, "type": "happy"}], enhance=True)
        self.assertEqual(c["instruction"], '<enhance><emo type="happy" level="2">Fine</emo>.</enhance>')

    def test_impossible_edits_are_refused_with_a_reason(self):
        bad = [
            [],  # nothing to do
            [{"kind": "emotion", "start": 0, "end": 10, "type": "sad"}, {"kind": "emotion", "start": 5, "end": 12, "type": "happy"}],  # same kind
            [{"kind": "replace", "start": 0, "end": 10, "text": "a"}, {"kind": "delete", "start": 5, "end": 12}],  # two word edits
            [{"kind": "insert", "start": 5, "end": 5, "text": "x"}, {"kind": "insert", "start": 5, "end": 5, "text": "y"}],  # same place
            [{"kind": "rate", "start": 0, "end": 9, "factor": 0.8}, {"kind": "emotion", "start": 0, "end": 9, "type": "sad"},
             {"kind": "pitch", "start": 0, "end": 9, "semitones": 5}, {"kind": "replace", "start": 3, "end": 5, "text": "x"}],  # 4 passes
            [{"kind": "emotion", "start": 0, "end": 2, "type": "sleepy"}],
            [{"kind": "emotion", "start": 0, "end": 2, "type": "sad", "level": 4}],
            [{"kind": "pitch", "start": 0, "end": 2, "semitones": 3}],
            [{"kind": "rate", "start": 0, "end": 2, "factor": 1.0}],
            [{"kind": "rate", "start": 0, "end": 2, "factor": 2.5}],
            [{"kind": "rate", "start": 0, "end": 2, "factor": 0.755}],
            [{"kind": "replace", "start": 0, "end": 2, "text": "<del>x</del>"}],  # markup the model would read
            [{"kind": "insert", "start": 0, "end": 0, "text": ""}],
            [{"kind": "emotion", "start": 3, "end": 3, "type": "sad"}],  # a span with no words
            [{"kind": "pause", "start": 0, "end": 99, "act": "ins", "level": 1}],
            [{"kind": "emotion", "start": 0, "end": 2, "desc": "x" * 200}],
            [{"kind": "shout", "start": 0, "end": 2}],
        ]
        for ops in bad:
            with self.assertRaises(S.EditError, msg=ops):
                S.compile_edit(EN, ops)
        # a point edit may sit at the edge of a span edit
        S.compile_edit(EN, [{"kind": "emotion", "start": 0, "end": 10, "type": "sad"}, {"kind": "pause", "start": 10, "end": 10, "act": "ins", "level": 1},
                            {"kind": "pause", "start": 0, "end": 0, "act": "ins", "level": 1}])

    def test_overlapping_edits_are_made_in_passes(self):
        ops = [{"kind": "rate", "start": 0, "end": len(EN), "factor": 0.7}, {"kind": "emotion", "start": 0, "end": len(EN), "type": "sad", "level": 2},
               {"kind": "pause", "start": 19, "end": 19, "act": "ins", "level": 2}, {"kind": "replace", "start": 32, "end": 40, "text": "answer"}]
        c = S.compile_edit(EN, ops, enhance=True)
        self.assertEqual([p["instruction"] for p in c["passes"]], [  # the pause splits the spans; the stacked rate and emotion need 2 passes
            '<rate, factor=0.61>To be or not to be,</rate><pause act="ins" level="2"/><rate, factor=0.61> that is the question.</rate>',
            f'<emo type="sad" level="2">{EN}</emo>',
            '<enhance>To be or not to be, that is the <sub targ="answer">question</sub>.</enhance>'])
        self.assertEqual(c["instruction"].count("\n"), 2)
        self.assertEqual(c["target_text"], "To be or not to be, that is the answer.")
        one = S.compile_edit(EN, ops[1:2])  # what does not overlap stays one pass, as before
        self.assertEqual((len(one["passes"]), one["instruction"]), (1, f'<emo type="sad" level="2">{EN}</emo>'))

    def test_a_pause_insert_or_deletion_inside_an_edit_needs_no_second_pass(self):
        c = S.compile_edit(EN, [{"kind": "emotion", "start": 0, "end": len(EN), "type": "sad", "level": 2},
                                {"kind": "pause", "start": 19, "end": 19, "act": "ins", "level": 1}, {"kind": "delete", "start": 0, "end": 3}])
        self.assertEqual(len(c["passes"]), 1)
        self.assertEqual(c["instruction"], '<del>To </del><emo type="sad" level="2">be or not to be,</emo><pause act="ins" level="1"/>'
                                           '<emo type="sad" level="2"> that is the question.</emo>')

    def test_new_words_can_be_said_with_an_emotion_in_a_pass_after(self):
        c = S.compile_edit(EN, [{"kind": "replace", "start": 32, "end": 40, "text": "real answer", "emo": {"type": "sad", "level": 2}},
                                {"kind": "insert", "start": 0, "end": 0, "text": "Well,", "emo": {"desc": "a weary sigh"}}])
        self.assertEqual([p["instruction"] for p in c["passes"]], [
            '<ins>Well,</ins>To be or not to be, that is the <sub targ="real answer">question</sub>.',
            '<emo desc="a weary sigh">Well,</emo> To be or not to be, that is the <emo type="sad" level="2">real answer</emo>.'])
        self.assertEqual([p["text"] for p in c["passes"]], [EN, "Well, To be or not to be, that is the real answer."])  # what each pass reads
        back = S.compile_code(EN, c["instruction"].split("\n"))
        self.assertTrue(back["visual"])
        self.assertEqual([(o["kind"], o.get("say")) for o in back["ops"]],
                         [("insert", {"kind": "emotion", "desc": "a weary sigh"}), ("replace", {"kind": "emotion", "type": "sad", "level": 2})])
        p = S.compile_edit(EN, [{"kind": "insert", "start": 0, "end": 0, "text": "Well,", "say": {"kind": "pitch", "semitones": 5}},
                                {"kind": "replace", "start": 32, "end": 40, "text": "answer", "say": {"kind": "rate", "factor": 0.8}}])
        self.assertEqual(p["passes"][1]["instruction"], '<pitch, semitones=5>Well,</pitch> To be or not to be, that is the <rate, factor=0.73>answer</rate>.')
        self.assertTrue(S.compile_code(EN, p["instruction"].split("\n"))["visual"])  # pitch and speed on new words come back too
        odd = S.compile_code(EN, [c["passes"][0]["instruction"], '<pitch, semitones=5>Well, To</pitch> be or not to be, that is the real answer.'])
        self.assertFalse(odd["visual"])  # not exactly on new words: code only
        with self.assertRaises(S.EditError):
            S.compile_edit(EN, [{"kind": "replace", "start": 0, "end": 2, "text": "x", "emo": {"type": "sleepy"}}])

    def test_passes_are_as_few_as_the_deepest_stack(self):
        # added out of line order: A on 0-10, B on 20-30, C on 5-25 (overlaps both). By position: A,B share a pass, C another.
        ops = [{"kind": "emotion", "start": 0, "end": 10, "type": "sad"}, {"kind": "pitch", "start": 5, "end": 25, "semitones": 5},
               {"kind": "emotion", "start": 20, "end": 30, "type": "happy"}]
        self.assertEqual(len(S.compile_edit(EN, ops)["passes"]), 2)
        # stacked speed + emotion before a word edit whose new words have a manner: the speed pass moves into the new-words pass
        t = "老王哥，你刚才说的是什么意思？石头怎么会说话呢？"
        c = S.compile_edit(t, [{"kind": "rate", "start": 0, "end": 3, "factor": 0.8}, {"kind": "emotion", "start": 0, "end": 3, "type": "sad"},
                               {"kind": "replace", "start": 15, "end": 17, "text": "木头", "say": {"kind": "emotion", "type": "angry", "level": 3}}])
        self.assertEqual([p["instruction"] for p in c["passes"]], [
            '<emo type="sad" level="2">老王哥</emo>，你刚才说的是什么意思？<sub targ="木头">石头</sub>怎么会说话呢？',
            '<rate, factor=0.73>老王哥</rate>，你刚才说的是什么意思？<emo type="angry" level="3">木头</emo>怎么会说话呢？'])

    def test_instructions_written_by_hand_round_trip(self):
        ops = [{"kind": "rate", "start": 0, "end": 18, "factor": 0.8}, {"kind": "emotion", "start": 0, "end": 18, "desc": "quiet & \"heavy\""},
               {"kind": "insert", "start": 41, "end": 41, "text": " again"}]
        c = S.compile_edit(EN, ops)
        back = S.compile_code(EN, c["instruction"].split("\n"))
        self.assertEqual([p["instruction"] for p in back["passes"]], [p["instruction"] for p in c["passes"]])
        self.assertEqual(sorted(map(str, back["ops"])), sorted(map(str, c["ops"])))
        self.assertTrue(S.parse_instruction(EN, f"<enhance>{EN}</enhance>")["enhance"])
        for bad in (['<emo type="sad" level="2">To be <rate, factor=0.8>or</rate></emo> not to be, that is the question.'],  # nested
                    ["To be or not to be, <foo>that is the question."],                                                    # unknown tag
                    ["To be or not to be, that is the answer."],                                                           # other words
                    ['To be or not to be, that is the <sub targ="answer">question</sub>.', f"<rate, factor=0.8>{EN}</rate>"],  # reads the old words
                    ["\n", ""], [f'<pitch, semitones=3>{EN}</pitch>']):                                                      # empty; not a step
            with self.assertRaises(S.EditError, msg=bad):
                S.compile_code(EN, bad)

    def test_options_default_to_the_makers_and_are_bounded(self):
        o = S.options({})
        self.assertEqual(o, {"num_steps": 32, "guidance_scale": 1.0, "speaker_scale": 1.5, "use_xvector": True, "ode_method": "euler", "seed": S.DEFAULT_SEED})
        self.assertEqual(S.options({"num_steps": 10, "use_xvector": False, "ode_method": "rk4", "seed": 7})["num_steps"], 10)
        for bad in ({"num_steps": 0}, {"num_steps": 40}, {"num_steps": 2.5}, {"guidance_scale": 5}, {"use_xvector": "yes"}, {"ode_method": "heun"}):
            with self.assertRaises(S.EditError, msg=bad):
                S.options(bad)

    def test_a_slow_down_asks_the_model_for_what_reaches_it(self):
        # the model makes about 65% of the slowing it is asked for (SLOW_CURVE): 0.7 asked is 0.61 told
        self.assertEqual([S.model_rate(f) for f in (0.9, 0.8, 0.7, 0.6, 1.2)], [0.85, 0.73, 0.61, 0.55, 1.2])
        self.assertEqual([S.user_rate(S.model_rate(f)) for f in (0.95, 0.85, 0.75, 0.65)], [0.95, 0.85, 0.75, 0.65])  # code view and back
        self.assertIn("factor=0.61>", S.compile_edit(EN, [{"kind": "rate", "start": 0, "end": len(EN), "factor": 0.7}])["instruction"])
        self.assertIn("factor=0.7>", S.compile_code(EN, [f"<rate, factor=0.7>{EN}</rate>"])["instruction"])  # written by hand: as written

    def test_a_planned_edit_is_placed_on_the_quoted_words_or_reported(self):
        edits = [{"kind": "emotion", "words": "not to be", "type": "", "level": 0, "desc": "quiet, heavy and slow", "semitones": 0, "factor": 0, "act": "", "text": ""},
                 {"kind": "pause", "words": "that", "type": "", "level": 2, "desc": "", "semitones": 0, "factor": 0, "act": "ins", "text": ""},
                 {"kind": "rate", "words": "not to", "type": "", "level": 0, "desc": "", "semitones": 0, "factor": 0.8, "act": "", "text": ""},  # overlaps: a pass of its own
                 {"kind": "emotion", "words": "to be", "type": "happy", "level": 2, "desc": "", "semitones": 0, "factor": 0, "act": "", "text": ""},  # same kind: placed on free words
                 {"kind": "pitch", "words": "nowhere", "type": "", "level": 0, "desc": "", "semitones": 4, "factor": 0, "act": "", "text": ""},  # not in the line
                 {"kind": "pitch", "words": "question", "type": "", "level": 0, "desc": "", "semitones": 4, "factor": 0, "act": "", "text": ""}]
        ops, dropped = S.ops_from_plan(EN, edits)
        self.assertEqual([(o["kind"], EN[o["start"]:o["end"]] or EN[o["start"]:o["start"] + 4]) for o in ops],
                         [("emotion", "not to be"), ("pause", "that"), ("rate", "not to"), ("emotion", "To be"), ("pitch", "question")])
        self.assertEqual(ops[0]["desc"], "quiet, heavy and slow")
        self.assertEqual(ops[4]["semitones"], 5)  # the nearest step the model knows
        self.assertEqual(len(dropped), 1)  # "nowhere" is not in the line

    def test_a_plan_with_edits_that_cannot_be_made_is_asked_for_once_more(self):
        e = lambda kind, words, **kw: {"kind": kind, "words": words, "type": "", "level": 0, "desc": "", "semitones": 0, "factor": 0, "act": "", "text": "", **kw}
        first = {"edits": [e("emotion", "that is the question.", type="sad", level=2), e("emotion", "that is the question.", type="fearful", level=1)], "cannot": "", "summary": "x"}
        second = {"edits": [e("emotion", "that is the question.", desc="slow, heavy and sad")], "cannot": "", "summary": "y"}
        with mock.patch("kakapo.llm.ask", side_effect=[first, second]) as ask:
            r = S.plan_note(EN, "slower and sad at the end")
        self.assertEqual(ask.call_count, 2)
        self.assertIn("could not be made", ask.call_args[0][0])
        self.assertEqual([o.get("desc") for o in r["ops"]], ["slow, heavy and sad"])
        self.assertEqual((r["dropped"], r["summary"]), ([], "y"))

    def test_plan_note_asks_the_llm_and_checks_its_answer(self):
        answer = {"edits": [{"kind": "emotion", "words": EN, "type": "sad", "level": 2, "desc": "", "semitones": 0, "factor": 0, "act": "", "text": ""}],
                  "cannot": "", "summary": "sadder"}
        with mock.patch("kakapo.llm.ask", return_value=answer) as ask:
            r = S.plan_note(EN, "make it sadder")
        self.assertIn("make it sadder", ask.call_args[0][0])
        self.assertEqual(r["ops"], [{"kind": "emotion", "start": 0, "end": len(EN), "type": "sad", "level": 2}])
        self.assertEqual(r["summary"], "sadder")


def stand_in_editor(case, gpu_lock=None, variant="mlx"):
    """An EditService on the stand-in dots.tts-edit plugin, with a pool of its own (GPU lane: gpu_lock); the passes the
    stand-in model was given are in case.asked()."""
    from kakapo.services.edit import EditService

    folder = tempfile.mkdtemp(dir=case.ws)
    case.log = os.path.join(folder, "asked.jsonl")
    pool = edit_standin.make_pool(case.ws, folder, variant=variant, log=case.log, gpu_lock=gpu_lock, held=("speech",) if gpu_lock else ())
    case.addCleanup(pool.stop_all)
    case.asked = lambda: [json.loads(x) for x in open(case.log, encoding="utf-8")] if os.path.exists(case.log) else []
    return EditService(case.ws, pool=pool, registry=edit_standin.registry(folder, variant), installed=lambda p: True, idle_unload_s=0)


class EngineCase(WorkspaceCase):
    def setUp(self):
        super().setUp()
        import numpy as np
        import soundfile as sf

        self.src = os.path.join(self.ws, "studio/cache/take.wav")
        os.makedirs(os.path.dirname(self.src), exist_ok=True)
        sf.write(self.src, np.zeros(16000, dtype=np.float32), 16000)
        self.ed = stand_in_editor(self)

    def tearDown(self):
        self.ed.close()
        super().tearDown()


class EditEngineTest(EngineCase):
    OPS = [{"kind": "replace", "start": 32, "end": 40, "text": "answer"}]

    def test_an_edit_makes_a_new_take_and_is_cached(self):
        self.assertFalse(self.ed.loaded)  # nothing loaded until the first edit
        a = self.ed.edit(self.src, EN, self.OPS, opts={"num_steps": 10})
        self.assertTrue(os.path.exists(a["path"]) and a["path"] != self.src)
        self.assertFalse(a["cached"])
        self.assertEqual(a["target_text"], "To be or not to be, that is the answer.")
        self.assertEqual(a["options"]["num_steps"], 10)
        b = self.ed.edit(self.src, EN, self.OPS, opts={"num_steps": 10})
        self.assertTrue(b["cached"])
        self.assertEqual((b["path"], b["target_text"]), (a["path"], a["target_text"]))
        self.assertFalse(self.ed.edit(self.src, EN, self.OPS, opts={"num_steps": 10, "seed": 1})["cached"])  # another seed: another take
        self.assertEqual(self.ed.status()["edits"], 2)

    def test_overlapping_edits_run_as_passes_each_on_the_last(self):
        ops = [{"kind": "rate", "start": 0, "end": len(EN), "factor": 0.7}, {"kind": "emotion", "start": 0, "end": len(EN), "type": "sad"}]
        r = self.ed.edit(self.src, EN, ops, opts={"num_steps": 10})
        self.assertEqual((r["passes"], r["instruction"].count("\n")), (2, 1))
        first, second = [x["req"] for x in self.asked() if "req" in x]
        self.assertEqual((first["source"], second["source"], second["out"]), (self.src, first["out"], r["path"]))  # the second edits the first's result
        self.assertEqual([first["instruction"], second["instruction"]], r["instruction"].split("\n"))
        self.assertFalse(os.path.exists(first["out"]))  # the pass between is the worker's own, not kept
        self.assertTrue(self.ed.edit(self.src, EN, ops, opts={"num_steps": 10})["cached"])
        code = self.ed.edit(self.src, EN, [], instructions=r["instruction"].split("\n"), opts={"num_steps": 10})
        self.assertEqual((code["path"], code["cached"]), (r["path"], True))  # the same instructions written by hand: the same take

    def test_a_failed_edit_is_reported_and_the_worker_keeps_serving(self):
        with self.assertRaises(RuntimeError):
            self.ed.edit(self.src, "fail now.", [{"kind": "emotion", "start": 0, "end": 4, "type": "sad"}])
        self.assertTrue(self.ed.edit(self.src, EN, self.OPS)["path"])

    def test_an_edit_can_be_stopped(self):
        from kakapo.services.edit import Cancelled

        err = []

        def run():
            try:
                self.ed.edit(self.src, "slow line.", [{"kind": "emotion", "start": 0, "end": 4, "type": "sad"}])
            except Cancelled as ex:
                err.append(ex)

        t = threading.Thread(target=run)
        t.start()
        for _ in range(100):
            if self.ed.progress and self.ed.progress["frac"] > 0:
                break
            time.sleep(0.05)
        self.assertTrue(self.ed.cancel())
        t.join(10)
        self.assertEqual(len(err), 1)
        self.assertTrue(self.ed.loaded)  # the model stays loaded
        self.assertFalse(self.ed.cancel())  # nothing to stop now

    def test_the_gpu_lock_is_held_while_editing(self):
        lock = threading.Lock()
        self.ed = stand_in_editor(self, gpu_lock=lock)
        lock.acquire()
        t = threading.Thread(target=lambda: self.ed.edit(self.src, EN, self.OPS))
        t.start()
        time.sleep(0.3)
        self.assertEqual(self.ed.status()["edits"], 0)  # waits for the line being generated
        lock.release()
        t.join(10)
        self.assertEqual(self.ed.status()["edits"], 1)

    def test_a_missing_or_too_long_recording_is_refused(self):
        import numpy as np
        import soundfile as sf

        with self.assertRaises(S.EditError):
            self.ed.edit(os.path.join(self.ws, "nope.wav"), EN, self.OPS)
        sf.write(self.src, np.zeros(16000 * 41, dtype=np.float32), 16000)
        with self.assertRaises(S.EditError):
            self.ed.edit(self.src, EN, self.OPS)


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class EditApiTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": [clip("m1")]})
        self.server = server
        self.engine = speech_engine(self)
        self.ed = stand_in_editor(self, gpu_lock=self.engine.lock)
        self.no_llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        self.no_llm.start()
        self.client = TestClient(server.create_app(self.engine, editor=self.ed))

    def tearDown(self):
        self.client.close()
        self.no_llm.stop()
        self.engine.close()
        self.ed.close()
        super().tearDown()

    def test_info_lists_every_edit_and_option(self):
        info = self.client.get("/api/edit/info").json()
        self.assertTrue(info["available"])
        self.assertEqual(len(info["emotions"]), 8)
        self.assertEqual(info["pitch"], [-9, -7, -5, 5, 7, 9])
        self.assertEqual(info["options"]["num_steps"]["default"], 32)

    def test_compile_shows_the_instruction_or_why_not(self):
        r = self.client.post("/api/edit/compile", json={"path": "", "text": "你好。", "ops": [{"kind": "emotion", "start": 0, "end": 2, "type": "happy", "level": 1}]})
        self.assertEqual(r.json()["instruction"], '<emo type="happy" level="1">你好</emo>。')
        r = self.client.post("/api/edit/compile", json={"path": "", "text": "你好。", "ops": [{"kind": "pitch", "start": 0, "end": 2, "semitones": 2}]})
        self.assertEqual(r.status_code, 400)
        self.assertIn("semitones", r.json()["detail"])

    def test_a_generated_line_is_edited_into_a_new_take(self):
        take = self.client.post("/api/tts", json={"text": "你好，我是阿明。", "voice": "阿明"}).json()
        self.assertFalse(self.ed.loaded)  # generating a line does not load the editing model
        r = self.client.post("/api/edit", json={"path": take["path"], "text": "你好，我是阿明。", "ops": [{"kind": "replace", "start": 5, "end": 7, "text": "小明"}],
                                                "options": {"num_steps": 8}})
        self.assertEqual(r.status_code, 200, r.text)
        e = r.json()
        self.assertNotEqual(e["path"], take["path"])
        self.assertEqual(e["target_text"], "你好，我是小明。")
        self.assertTrue(self.client.get(e["url"]).content)
        self.assertEqual(self.client.post("/api/edit", json={"path": e["path"], "text": e["target_text"], "enhance": True}).status_code, 200)  # an edit of an edit
        st = self.client.get("/api/progress").json()
        self.assertEqual((st["progress"], st["edit"]["edits"]), (None, 2))
        self.client.post("/api/unload")
        self.assertFalse(self.ed.loaded)

    def test_code_view_compiles_and_edits(self):
        r = self.client.post("/api/edit/compile", json={"path": "", "text": "你好。", "instructions": ['<emo type="happy" level="1">你好</emo>。', "<rate, factor=0.8>你好。</rate>"]})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual([o["kind"] for o in r.json()["ops"]], ["emotion", "rate"])
        bad = self.client.post("/api/edit/compile", json={"path": "", "text": "你好。", "instructions": ["<emo>你好</emo>。"]})
        self.assertEqual(bad.status_code, 400)
        take = self.client.post("/api/tts", json={"text": "你好，我是阿明。", "voice": "阿明"}).json()
        e = self.client.post("/api/edit", json={"path": take["path"], "text": "你好，我是阿明。", "instructions": ['你好，我是<sub targ="小明">阿明</sub>。']})
        self.assertEqual((e.status_code, e.json()["target_text"]), (200, "你好，我是小明。"))

    def test_a_line_edit_keeps_the_voice_of_its_real_clips(self):
        import numpy as np
        import soundfile as sf

        clips = []
        for k, sim in enumerate([0.5, 0.9, 0.7, 0.95, 0.6, 0.8, 0.85, 0.75, 0.65, 0.92]):
            path = f"work/sel/clean/m{k}.wav"
            os.makedirs(os.path.join(self.ws, "work/sel/clean"), exist_ok=True)
            sf.write(os.path.join(self.ws, path), np.zeros(1600, dtype=np.float32), 16000)
            clips.append(clip(f"m{k}", audio=path, own_sim=sim))
        clips.append(clip("gone", audio="work/sel/clean/gone.wav", own_sim=0.99))  # a clip whose file is missing is skipped
        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": clips})
        self.engine.load_bank()
        take = self.client.post("/api/tts", json={"text": "你好，我是阿明。", "voice": "阿明"}).json()
        body = {"path": take["path"], "text": "你好，我是阿明。", "ops": [{"kind": "emotion", "start": 0, "end": 2, "type": "sad"}]}
        r = self.client.post("/api/edit", json={**body, "voice": "阿明", "ref_id": "m0"}).json()
        self.assertEqual(r["anchor_clips"], 8)
        with mock.patch.object(self.ed, "edit", wraps=self.ed.edit) as spy:
            self.client.post("/api/edit", json={**body, "voice": "阿明", "ref_id": "m0", "options": {"seed": 3}})
        names = [os.path.basename(p) for p in spy.call_args.kwargs["speaker_audio"]]
        self.assertEqual(names, ["m0.wav", "m3.wav", "m9.wav", "m1.wav", "m6.wav", "m5.wav", "m7.wav", "m2.wav"])  # its clip, then the most typical
        self.assertEqual(self.client.post("/api/edit", json={**body, "options": {"seed": 4}}).json()["anchor_clips"], 0)  # no voice: the take's own

    def test_only_recordings_of_the_workspace_are_edited(self):
        for path in ("../outside.wav", "/etc/hosts", "studio/cache/none.wav"):
            r = self.client.post("/api/edit", json={"path": path, "text": "hello.", "enhance": True})
            self.assertEqual(r.status_code, 400, path)

    def test_plan_needs_the_llm_and_returns_checked_edits(self):
        self.assertEqual(self.client.post("/api/edit/plan", json={"text": EN, "note": "sadder"}).status_code, 503)
        answer = {"edits": [{"kind": "pause", "words": "that", "type": "", "level": 2, "desc": "", "semitones": 0, "factor": 0, "act": "ins", "text": ""}],
                  "cannot": "a cough", "summary": "a pause"}
        with mock.patch.object(self.server.llm, "ready", lambda: True), mock.patch.object(self.server.llm, "ask", return_value=answer):
            r = self.client.post("/api/edit/plan", json={"text": EN, "note": "pause before that, and a cough"}).json()
        self.assertEqual(r["ops"], [{"kind": "pause", "start": 20, "end": 20, "act": "ins", "level": 2}])
        self.assertEqual(r["cannot"], "a cough")

    def test_an_edit_shows_progress_and_can_be_stopped(self):
        take = self.client.post("/api/tts", json={"text": "slow line.", "voice": "阿明"}).json()
        out = {}
        t = threading.Thread(target=lambda: out.update(r=self.client.post("/api/edit", json={"path": take["path"], "text": "slow line.", "job": "j1",
                                                                                             "ops": [{"kind": "emotion", "start": 0, "end": 4, "type": "sad"}]})))
        t.start()
        for _ in range(100):
            p = self.client.get("/api/progress").json()["progress"]
            if p and p["job"] == "j1" and p["frac"] > 0:
                break
            time.sleep(0.05)
        self.assertEqual(p["job"], "j1")
        self.assertTrue(self.client.post("/api/cancel").json()["cancelled"])
        t.join(10)
        self.assertEqual(out["r"].status_code, 409)


if __name__ == "__main__":
    unittest.main()
