"""services/steps.py: a step is answered by any plugin that can do the job, not by a named bundled one. Stand-in plugins
written here (a worker of the standard library, no model): bundled ones as the default rows, added ones as a third
party would add them."""
import contextlib
import io
import json
import os
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import numpy as np

from kakapo.runtime import protocol
from kakapo.runtime import registry as rg
from kakapo.runtime.pool import Pool
from kakapo.services import steps
from tests.helpers import WorkspaceCase

CAMPP = steps.VALUES["voiceprint"]["space"]

WORKER = r'''
import json, sys, threading, time, queue
out, inbox, cancelled = threading.Lock(), queue.Queue(), set()

def say(o):
    with out:
        sys.stdout.write(json.dumps(o) + "\n"); sys.stdout.flush()

def reader():
    for line in sys.stdin:
        m = json.loads(line)
        if m.get("method") == "cancel" and "id" not in m:
            cancelled.add((m.get("params") or {}).get("id"))
        else:
            inbox.put(m)
    inbox.put(None)

def answer(op, item):
    if op == "embed_speaker/1":
        return {"ok": True, "key": item["key"], "vector": [1.0, 0.0, 0.0], "dim": 3, "normalised": True}
    return {"ok": True, "key": item["key"], "op": op, "text": "heard"}

threading.Thread(target=reader, daemon=True).start()
while True:
    m = inbox.get()
    if m is None:
        break
    rid, method, params = m.get("id"), m.get("method"), m.get("params") or {}
    if method == "describe":
        say({"v": 1, "id": rid, "result": {"protocols": [1], "ops": []}})
    elif method == "load":
        say({"v": 1, "id": rid, "result": {"load_s": 0.0, "memory": {"live_mb": 1, "peak_mb": 1}, "settings": {}}})
    elif method == "run":
        items, got, stop = params.get("items") or [], [], False
        for k, item in enumerate(items):
            say({"v": 1, "method": "progress", "params": {"id": rid, "frac": 0.0, "stage": "working", "item": k}})
            end = time.time() + float(item.get("wait") or 0)
            while time.time() < end and rid not in cancelled:
                time.sleep(0.01)
            if rid in cancelled:
                stop = True
                break
            got.append(answer(params.get("op"), item))
        if stop:
            say({"v": 1, "id": rid, "error": {"code": "cancelled", "message": "stopped"}})
        else:
            say({"v": 1, "id": rid, "result": {"secs": 0.0, "memory": {"live_mb": 1, "peak_mb": 1}, "items": got}})
    elif method == "shutdown":
        say({"v": 1, "id": rid, "result": {}})
        break
'''

OPS = {
    "transcribe": '[[op]]\ncontract = "transcribe/1"\nlanguages = ["zh"]\nuntimed = true\nown_text = true\n',
    "timed": '[[op]]\ncontract = "transcribe/1"\nlanguages = ["zh"]\n',
    "voiceprint": '[[op]]\ncontract = "embed_speaker/1"\ndim = 3\nspace = "{space}"\n',
    "quality": '[[op]]\ncontract = "score_quality/1"\nmeasure = "{measure}"\nscale = {{lowest = 1, highest = 5, better = "higher"}}\n',
    "design": '[[op]]\ncontract = "design_voice/1"\nlanguages = ["zh"]\n',
    "speak": '[[op]]\ncontract = "speak/1"\nlanguages = ["zh"]\n[op.voice]\nmodes = ["clone"]\nrefs = {{min = 1, max = 1, needs_text = true}}\n',
    "chat": '[[op]]\ncontract = "chat/1"\njson_schema = "prompted"\n',
    "separate": '[[op]]\ncontract = "separate/1"\nstems = {stems}\n',
}


def write_plugin(root, pid, ops, row=None, **facts):
    """A stand-in plugin folder: the worker above, serving `ops` (keys of OPS); row: its [catalogue] id (a default row)."""
    folder = Path(root) / pid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "worker.py").write_text(WORKER)
    (folder / "lock.txt").write_text("")
    cat = f'[catalogue]\nid = "{row}"\n\n' if row else ""
    body = "\n".join(OPS[o].format(space=facts.get("space", CAMPP), measure=facts.get("measure", "utmos22-strong"),
                                    stems=json.dumps(list(facts.get("stems", ("speech", "music"))))) for o in ops)
    (folder / "plugin.toml").write_text(f'''[plugin]
id = "{pid}"
name = "{pid.split(".")[-1].title()}"
version = "1.0.0"
protocol = 1
publisher = "kakapo tests"
code_licence = "Apache-2.0"

[about]
en = "A stand-in, for the tests only."
zh = "测试用的替身。"

[licence]
weights = "Apache-2.0"
commercial_use = "yes"
outputs = "unrestricted"
acceptance = false
verified = false

{cat}[[variant]]
name = "cpu"
backend = "cpu"
python = "3.11"
lock = "lock.txt"
entry = "worker.py"
memory_gb = 0.1
[[variant.weights]]
name = "main"
source = "script"
size_mb = 0

{body}''')
    return folder


class AnyPlugin(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.bundled, self.added = Path(self.ws) / "bundled", Path(self.ws) / "work" / "plugins"
        self.bundled.mkdir()
        self.added.mkdir(parents=True)
        self.env = mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "mlx"})
        self.env.start()
        self.pool = Pool(lambda plugin: sys.executable, workspace=self.ws, env=lambda: dict(os.environ))
        self.there = mock.patch.object(steps, "installed", return_value=True)
        self.there.start()
        self.load()

    def load(self):
        self.reg = rg.Registry(backend="mlx", bundled=self.bundled, installed=self.added)
        self.assertEqual(self.reg.problems, [])
        steps.refresh()
        steps.use(registry=self.reg, pool=self.pool)

    def tearDown(self):
        self.there.stop()
        self.pool.stop_all()
        steps.refresh()
        steps._state.update(registry=None, pool=None, own_pool=False, unavailable={})
        self.env.stop()
        super().tearDown()

    def said(self, fn):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got = fn()
        return got, out.getvalue()


class Which(AnyPlugin):
    def test_an_added_plugin_answers_a_step_no_bundled_plugin_answers(self):
        write_plugin(self.added, "acme.listener", ["timed"])
        self.load()
        p = steps.plugin("asr")
        self.assertEqual((p.id, p.source, steps.why_not("asr")), ("acme.listener", "installed", ""))

    def test_the_default_row_wins_and_the_setting_names_another(self):
        write_plugin(self.bundled, "test.recogniser", ["timed"], row="asr")
        write_plugin(self.added, "acme.listener", ["timed"])
        self.load()
        self.assertEqual(steps.plugin("asr").id, "test.recogniser")
        steps.choose("asr", "acme.listener")
        self.assertEqual(json.loads((Path(self.ws) / "studio/custom/settings.json").read_text())["steps"], {"asr": "acme.listener"})
        self.assertEqual((steps.chosen("asr"), steps.plugin("asr").id), ("acme.listener", "acme.listener"))
        row = next(r for r in steps.report() if r["step"] == "asr")
        self.assertEqual((row["plugin"], row["default"], row["chosen"], row["why"]), ("acme.listener", "test.recogniser", "acme.listener", ""))
        steps.choose("asr", None)
        self.assertEqual(steps.plugin("asr").id, "test.recogniser")

    def test_the_setting_keeps_the_studios_other_choices(self):
        f = Path(self.ws) / "studio/custom/settings.json"
        f.parent.mkdir(parents=True)
        f.write_text(json.dumps({"llm_path": "/models/chat", "direction": 0.5}))
        steps.choose("quality", "acme.mos")
        self.assertEqual(json.loads(f.read_text()), {"llm_path": "/models/chat", "direction": 0.5, "steps": {"quality": "acme.mos"}})
        with self.assertRaises(ValueError):
            steps.choose("nonsense", "acme.mos")

    def test_an_added_plugin_answers_when_the_default_is_not_set_up(self):
        write_plugin(self.bundled, "test.recogniser", ["timed"], row="asr")
        write_plugin(self.added, "acme.listener", ["timed"])
        self.load()
        with mock.patch.object(steps, "installed", side_effect=lambda p: p.source != "bundled"):
            self.assertEqual(steps.plugin("asr").id, "acme.listener")
        with mock.patch.object(steps, "installed", return_value=False):
            self.assertIsNone(steps.plugin("asr"))
            self.assertEqual(steps.why_not("asr"), "Recogniser is not installed")  # the default's

    def test_a_bundled_plugin_of_another_row_answers_only_when_named(self):
        write_plugin(self.bundled, "test.recogniser", ["transcribe", "voiceprint"], row="recognition")
        write_plugin(self.bundled, "test.other", ["timed"], row="other")
        self.load()
        self.assertIsNone(steps.plugin("asr"))
        steps.choose("asr", "test.recogniser")
        self.assertEqual(steps.plugin("asr").id, "test.recogniser")

    def test_a_named_plugin_that_is_not_here_or_cannot_answer_is_said_once_and_the_default_answers(self):
        write_plugin(self.bundled, "test.recogniser", ["transcribe"], row="recognition")
        write_plugin(self.added, "acme.listener", ["timed"])  # no untimed text in its own words: not a judge
        self.load()
        steps.choose("judge", "acme.gone")
        p, log = self.said(lambda: [steps.plugin("judge"), steps.plugin("judge")][0])
        self.assertEqual(p.id, "test.recogniser")
        self.assertEqual(log.count("acme.gone"), 1)
        steps.choose("judge", "acme.listener")
        p, log = self.said(lambda: [steps.plugin("judge"), steps.plugin("judge")][0])
        self.assertEqual(p.id, "test.recogniser")
        self.assertEqual(log.count("does not promise untimed"), 1, log)


class ForTheTimeline(AnyPlugin):
    """for_op: what a project's step of an operation should prefer, so the timeline uses what a book's step uses."""

    def test_the_default_row_then_the_setting(self):
        write_plugin(self.bundled, "test.separator", ["separate"], row="music-removal")
        write_plugin(self.added, "acme.split", ["separate"])
        self.load()
        both = {"test.separator", "acme.split"}
        self.assertEqual(steps.for_op("separate/1", self.reg, both), (None, "test.separator"))
        self.assertEqual(steps.for_op("separate/1", self.reg, {"acme.split"}), (None, None))  # the default is not set up
        steps.choose("separate", "acme.split")
        self.assertEqual(steps.for_op("separate/1", self.reg, both), ("acme.split", None))
        self.assertEqual(steps.for_op("separate", self.reg, both), ("acme.split", None))  # /api/capabilities asks by name
        self.assertEqual(steps.for_op("speak/1", self.reg, both), (None, None))  # no step asks for it

    def test_explicit_transcription_step_uses_the_mounted_workspace(self):
        from kakapo.settings import WorkspaceSettings

        write_plugin(self.bundled, "test.asr", ["timed"], row="asr")
        write_plugin(self.bundled, "test.recogniser", ["transcribe"], row="recognition")
        write_plugin(self.added, "acme.listener", ["timed"])
        self.load()
        steps.choose("asr", "test.recogniser")
        workspace = Path(self.ws) / "other"
        WorkspaceSettings(workspace).choose_step("asr", "acme.listener")
        self.assertEqual(steps.for_step("transcribe/1", "asr", self.reg, workspace), ("acme.listener", "test.asr"))
        self.assertEqual(steps.for_step("transcribe/1", "judge", self.reg, workspace), (None, "test.recogniser"))
        with self.assertRaises(ValueError):
            steps.for_step("embed_speaker/1", "asr", self.reg, workspace)

    def test_an_operation_of_two_steps_answered_by_different_models_keeps_the_ranking(self):
        write_plugin(self.bundled, "test.asr", ["timed"], row="asr")
        write_plugin(self.bundled, "test.recogniser", ["transcribe"], row="recognition")
        self.load()
        here = {"test.asr", "test.recogniser"}
        self.assertEqual(steps.for_op("transcribe/1", self.reg, here), (None, None))
        steps.choose("asr", "test.recogniser")  # named for one of its steps only
        self.assertEqual(steps.for_op("transcribe/1", self.reg, here), (None, None))
        steps.choose("judge", "test.recogniser")  # and for the other: both agree
        self.assertEqual(steps.for_op("transcribe/1", self.reg, here), ("test.recogniser", None))


class Values(AnyPlugin):
    """The voiceprint and quality steps need the space and the measure the host's numbers are calibrated to."""

    def test_a_voiceprint_plugin_of_the_studios_space_answers_and_one_of_another_is_refused_with_the_reason(self):
        write_plugin(self.added, "acme.voiceprint", ["voiceprint"], space="acme:ecapa-512")
        write_plugin(self.added, "other.voiceprint", ["voiceprint"], space=CAMPP)
        self.load()
        steps.choose("voiceprint", "acme.voiceprint")
        p, log = self.said(lambda: [steps.plugin("voiceprint"), steps.plugin("voiceprint")][0])
        self.assertEqual(p.id, "other.voiceprint")  # the same space as CAM++'s: the thresholds hold
        self.assertEqual(log.count("acme:ecapa-512"), 1, log)
        self.assertIn(f"set for space '{CAMPP}'", log)
        self.assertIn("space", steps.refusal(self.reg.get("acme.voiceprint"), "voiceprint"))
        self.assertEqual(steps.refusal(self.reg.get("other.voiceprint"), "voiceprint"), "")

    def test_a_quality_plugin_of_another_measure_is_refused(self):
        write_plugin(self.added, "acme.mos", ["quality"], measure="dnsmos-p835")
        self.load()
        p, log = self.said(lambda: steps.plugin("quality"))
        self.assertIsNone(p)
        self.assertNotIn("dnsmos-p835", log)  # nothing names it for the step: its refusal is not said
        self.assertIn("measure 'dnsmos-p835'", steps.refusal(self.reg.get("acme.mos"), "quality"))
        steps.choose("quality", "acme.mos")  # named: the reason is said, once
        p, log = self.said(lambda: [steps.plugin("quality"), steps.plugin("quality")][0])
        self.assertIsNone(p)
        self.assertEqual(log.count("measure 'dnsmos-p835'"), 1, log)
        self.assertIn("utmos22-strong", log)
        steps.choose("quality", None)
        write_plugin(self.added, "acme.mos", ["quality"], measure="utmos22-strong")
        self.load()
        self.assertEqual(steps.plugin("quality").id, "acme.mos")

    def test_a_separator_without_a_speech_stem_is_refused(self):
        """pipeline/addvoice.py asks for the "speech" stem: a separator that makes only others cannot answer it."""
        write_plugin(self.added, "acme.drums", ["separate"], stems=("drums", "bass", "other"))
        self.load()
        p, log = self.said(lambda: steps.plugin("separate"))
        self.assertIsNone(p)
        self.assertIn("stems", steps.refusal(self.reg.get("acme.drums"), "separate"))
        write_plugin(self.added, "acme.drums", ["separate"], stems=("speech", "other"))
        self.load()
        self.assertEqual(steps.plugin("separate").id, "acme.drums")

    def test_the_mood_labels_are_the_ones_the_host_reads(self):
        from kakapo import emotion

        self.assertEqual(list(steps.VALUES["emotion"]["labels"]), emotion.LABELS)

    def test_the_bundled_plugins_meet_their_steps_values(self):
        real = rg.Registry(backend="mlx", installed=False)
        for step, facts in steps.VALUES.items():
            p = real.get(next(x.id for x in real.plugins() if x.manifest.catalogue.get("id") == steps.STEPS[step][1]))
            self.assertEqual(steps.refusal(p, step), "", step)


class PerCall(AnyPlugin):
    def test_needs_of_one_call_pick_a_plugin_that_has_them(self):
        write_plugin(self.bundled, "test.recogniser", ["timed"], row="asr")
        write_plugin(self.added, "acme.listener", ["transcribe"])
        self.load()
        self.assertEqual(steps.plugin("asr").id, "test.recogniser")
        self.assertEqual(steps.plugin("asr", needs=("untimed", "own_text")).id, "acme.listener")
        self.assertIsNone(steps.plugin("asr", needs={"space": "x"}))

    def test_asr_asks_its_untimed_facts_of_the_step(self):
        from kakapo import asr

        write_plugin(self.bundled, "test.recogniser", ["timed"], row="asr")
        self.load()
        self.assertEqual(steps.plugin("asr", needs=asr.needs(True)).id, "test.recogniser")
        self.assertIsNone(steps.plugin("asr", needs=asr.needs(False)))


class OtherOp(AnyPlugin):
    def test_run_asks_another_operation_of_the_steps_plugin(self):
        write_plugin(self.added, "acme.designer", ["design", "speak"])
        self.load()
        p = steps.plugin("design")
        self.assertEqual(p.id, "acme.designer")
        self.assertEqual(steps.run("design", [{"key": "a"}])[0]["op"], "design_voice/1")
        self.assertEqual(steps.run("design", [{"key": "b"}], op="speak/1", plugin_=p)[0]["op"], "speak/1")
        with self.assertRaises(steps.Unavailable):
            steps.run("design", [{"key": "c"}], op="separate/1", plugin_=p)

    def test_a_designer_that_cannot_clone_its_voice_does_not_answer(self):
        write_plugin(self.added, "acme.designer", ["design"])
        self.load()
        self.assertIsNone(steps.plugin("design"))
        self.assertIn("speak/1", steps.refusal(self.reg.get("acme.designer"), "design"))

    def test_breeze_runs_both_operations_through_steps_run(self):
        from kakapo.casting.design import Breeze

        write_plugin(self.added, "acme.designer", ["design", "speak"])
        self.load()
        b = Breeze(hear_take=lambda path: "heard")
        p = b.plugin()
        self.assertEqual(b._run(p, "speak/1", {"key": "k"})["op"], "speak/1")
        self.assertEqual(b._run(p, "design_voice/1", {"key": "k"})["op"], "design_voice/1")
        steps.use(pool=Pool(workspace=self.ws))  # its environment is not set up: never started
        from kakapo.speech_models import Unready

        with self.assertRaises(Unready) as cm:  # the user's sentence (the design job's error on the page)
            b._run(p, "speak/1", {"key": "k"})
        self.assertEqual(str(cm.exception), steps.sentence("design"))
        self.assertIn("whose worker could not start here", str(cm.exception))


class Cancel(AnyPlugin):
    """Two steps of one plugin share its worker; cancel and unload act on the step."""

    def setUp(self):
        super().setUp()
        write_plugin(self.bundled, "test.recogniser", ["transcribe", "voiceprint"], row="recognition")
        self.load()
        self.assertEqual(steps.plugin("judge").id, steps.plugin("voiceprint").id)
        steps.run("judge", [{"key": "warm"}])  # started and loaded

    def background(self, step, wait):
        box = {}

        def go():
            try:
                box["got"] = steps.run(step, [{"key": "x", "wait": wait}])
            except Exception as ex:
                box["error"] = ex

        t = threading.Thread(target=go)
        t.start()
        return t, box

    def until(self, cond, secs=5.0):
        end = time.time() + secs
        while not cond() and time.time() < end:
            time.sleep(0.01)
        self.assertTrue(cond())

    def on_worker(self):
        c = self.pool.clients.get("test.recogniser/cpu")
        return c is not None and c.progress is not None and self.pool._on_worker.get("test.recogniser/cpu") is not None

    def test_cancelling_one_step_does_not_stop_the_other_steps_run(self):
        t, box = self.background("voiceprint", 0.5)
        self.until(self.on_worker)
        self.assertFalse(steps.cancel("judge"))  # nothing is being made for the judge
        t.join(5)
        self.assertEqual(box.get("got", [{}])[0].get("vector"), [1.0, 0.0, 0.0], box)

    def test_cancelling_a_step_stops_its_run_being_made_and_one_waiting(self):
        t1, b1 = self.background("judge", 1.0)
        self.until(self.on_worker)
        t2, b2 = self.background("voiceprint", 0.0)  # waits for the lane
        self.until(lambda: len(self.pool.runs(steps.plugin("judge"))) == 2)
        self.assertTrue(steps.cancel("voiceprint"))
        t2.join(5)
        self.assertIsInstance(b2.get("error"), protocol.Cancelled)
        self.assertTrue(steps.cancel("judge"))
        t1.join(5)
        self.assertIsInstance(b1.get("error"), protocol.Cancelled)
        self.assertEqual(steps.run("voiceprint", [{"key": "y"}])[0]["ok"], True)  # the worker goes on

    def test_a_follow_up_on_the_same_variant_reuses_the_loaded_model(self):
        other = steps.plugin("voiceprint")
        self.assertFalse(steps.unload("judge", keep_for=other))
        steps.run("voiceprint", [{"key": "next"}])
        self.assertEqual(self.pool.stats(other)["loads"], 1)
        from types import SimpleNamespace

        different = SimpleNamespace(id=other.id, variant=SimpleNamespace(name="other"))
        self.assertTrue(steps.unload("judge", keep_for=different))

    def test_unloading_a_step_leaves_a_worker_another_step_is_using(self):
        t, box = self.background("voiceprint", 0.5)
        self.until(self.on_worker)
        self.assertFalse(steps.unload("judge"))
        t.join(5)
        self.assertTrue(box.get("got", [{}])[0].get("ok"), box)
        self.assertTrue(steps.loaded("judge"))
        self.assertTrue(steps.unload("judge"))
        self.assertFalse(steps.loaded("voiceprint"))


class Chat(AnyPlugin):
    def test_an_added_chat_plugin_answers_only_when_named(self):
        write_plugin(self.added, "acme.chat", ["chat"])
        self.load()
        from kakapo import config

        with mock.patch.object(config, "llm_path", return_value=None):
            self.assertIsNone(steps.plugin("chat"))  # the chat model is the one chosen under Models
            steps.choose("chat", "acme.chat")
            self.assertEqual(steps.plugin("chat").id, "acme.chat")
            from kakapo import llm

            with mock.patch("kakapo.llm_builtin.problem", return_value="no chat model folder"):
                self.assertEqual(llm._problem(steps.plugin("chat")), "")  # the chosen folder's problems are not its own
            self.assertEqual(steps.run("chat", [{"key": "q", "prompt": "hi"}])[0]["ok"], True)


class SavedVoiceprints(WorkspaceCase):
    def emb(self, name, space=None):
        prefix = Path(self.ws) / name
        np.save(f"{prefix}_emb.npy", np.ones((2, 3), np.float32))
        if space is not None:
            (Path(f"{prefix}_report.json")).write_text(json.dumps({"space": space}))
        return f"{prefix}_emb.npy"

    def test_vectors_of_two_spaces_are_never_compared(self):
        from kakapo.pipeline import voices

        old, same, other = self.emb("ep1"), self.emb("ep2", CAMPP), self.emb("ep3", "acme:ecapa-512")
        self.assertEqual(voices.space_of(old), CAMPP)  # written before the space was recorded: CAM++'s
        self.assertEqual(voices.one_space([old, same]), CAMPP)
        with self.assertRaises(RuntimeError) as cm:
            voices.one_space([old, same, other])
        self.assertIn("cannot be compared", str(cm.exception))
        self.assertIn("acme:ecapa-512", str(cm.exception))

    def test_the_transcribers_vectors_record_their_space(self):
        from kakapo.pipeline import transcribe as tr

        self.assertEqual(tr.SPACE, CAMPP)
        vp = tr.Voiceprints()
        self.assertEqual(vp.space(), CAMPP)
        vp.made_in = {CAMPP, "acme:ecapa-512"}
        with self.assertRaises(RuntimeError):
            vp.space()
