"""Qwen3.5 4B Translate (src/kakapo/plugins/qwen.qwen3.5-translate), the bundled translate/1 plugin: its manifest in
the registry, the conformance kit, and what its worker sends the model and makes of the answers. The worker is the
shipped worker.py with a stand-in for the model (tests/plugins_audio/qwen35_translate_standin.py); no model is loaded and
nothing is downloaded."""
import importlib
import json
import shutil
import sys
from pathlib import Path

import pytest

from kakapo import recipes
from kakapo.runtime import registry as rg

ROOT = Path(__file__).resolve().parent.parent
SDK = ROOT / "sdk"
PID = "qwen.qwen3.5-translate"
FOLDER = ROOT / "src" / "kakapo" / "plugins" / PID
STANDIN = ROOT / "tests" / "plugins_audio" / "qwen35_translate_standin.py"
if str(SDK / "conformance") not in sys.path:
    sys.path.insert(0, str(SDK / "conformance"))
vs = importlib.import_module("vs_conformance")
kit_schema = importlib.import_module("vs_conformance.schema")
kit_host = importlib.import_module("vs_conformance.host")


def worker_module():
    sys.path.insert(0, str(ROOT / "tests" / "plugins_audio"))
    from _common import plugin_worker

    return plugin_worker(PID)


W = worker_module()


class Worker:
    """The stand-in worker, started as the host starts a plugin's, through the kit's fake host. Every chat the model is
    given is read back from the stand-in's log."""

    def __init__(self, tmp_path, delay=0.0):
        self.log = tmp_path / "chats.jsonl"
        environ = kit_host.environment()
        environ.update(VS_STANDIN_LOG=str(self.log), VS_STANDIN_DELAY=str(delay))
        cwd = tmp_path / "cwd"
        cwd.mkdir(exist_ok=True)
        self.w = kit_host.WorkerProcess([sys.executable, str(STANDIN)], str(cwd), environ)
        reply, _, why = self.w.request("load", {"weights": {"main": str(tmp_path)}, "cache": str(tmp_path), "tmp": str(tmp_path),
                                                "options": {}}, 60)
        assert reply and "result" in reply, why or reply
        self.settings = reply["result"]["settings"]

    def run(self, items, timeout=60):
        reply, _, why = self.w.request("run", {"op": "translate/1", "options": {}, "items": items}, timeout)
        assert reply is not None and "result" in reply, why or reply
        res = reply["result"]["items"]
        for r in res:
            assert kit_schema.validate(r, kit_schema.op_schema("translate/1"), "#/$defs/result") == [], r
        return res

    def chats(self):
        if not self.log.exists():
            return []
        return [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines()]

    def close(self):
        self.w.__exit__(None, None, None)
        assert not self.w.noise, self.w.noise
        assert not self.w.envelope_errors, self.w.envelope_errors


@pytest.fixture
def worker(tmp_path):
    w = Worker(tmp_path)
    yield w
    w.close()


def item(key="t", to="zh", frm="en", segments=None, **more):
    segs = segments or [{"id": "s1", "text": "We bake every morning.", "dur_s": 2.4}]
    return {"key": key, "from": frm, "to": to, "segments": segs, **more}


# ----- the manifest and the registry -----

@pytest.mark.parametrize("backend,repo,python", [("mlx", "lmstudio-community/Qwen3.5-4B-MLX-8bit", "3.13"),
                                                 ("cuda", "Qwen/Qwen3.5-4B", "3.13")])
def test_it_is_listed_under_translate_on_both_backends_in_an_environment_of_its_own(backend, repo, python):
    reg = rg.load(backend=backend, installed=False)
    assert reg.problems == []
    p = reg.get(PID)
    assert p is not None and p.source == "bundled" and p.manifest.protocol == 1
    assert PID in {x.id for x in reg.serving("translate/1")}
    v = p.variant
    assert v.backend == backend and v.name == backend and not v.env and v.python == python
    assert (FOLDER / v.lock).is_file() and (FOLDER / Path(v.lock).with_suffix(".in")).is_file()
    assert [w.repo for w in v.weights] == [repo] and all(w.revision for w in v.weights)
    assert p.command("/env/python") == ["/env/python", str(FOLDER / "worker.py")]
    lic = p.manifest.licence
    assert (lic.weights, lic.commercial_use, lic.outputs, lic.verified) == ("Apache-2.0", "yes", "unrestricted", False)
    o = p.manifest.op("translate/1")
    assert tuple(o.languages[:2]) == ("en", "zh") and o.batch == 1
    assert set(o.languages) == set(W.LANGUAGES)  # what the worker can name is what the manifest offers
    assert not p.manifest.catalogue  # not one of the studio's own catalogue rows: set up as an added plugin is


def test_the_model_licence_is_the_publishers_apache_text():
    text = (FOLDER / "MODEL_LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in text and "Version 2.0, January 2004" in text and "Copyright 2026 Alibaba Cloud" in text


def test_the_dub_task_and_template_find_a_model_that_translates():
    reg = rg.load(backend="mlx", installed=False)
    dub = next(i for i in recipes.load() if i["id"] == "dub")
    v = recipes.view(dub, registry=reg)
    assert v["missing"] != recipes.missing_words("translate/1")
    assert v["available"] is True, v["missing"]


# ----- the conformance kit -----

def test_the_kit_passes_with_a_stand_in_for_the_model(tmp_path, monkeypatch):
    folder = tmp_path / PID
    shutil.copytree(FOLDER, folder)
    (folder / "worker.py").write_text(f"import runpy\nrunpy.run_path({str(STANDIN)!r}, run_name='__main__')\n", encoding="utf-8")
    monkeypatch.setenv("VS_STANDIN_DELAY", "0.05")  # so that a cancel lands in mid-run
    report = vs.run(folder, python=sys.executable, timeout=60)
    assert report.ok, report.text()
    for name in ("manifest", "describe", "describe_matches_manifest", "run_before_load", "load", "golden", "outputs", "invalid",
                 "unsupported_op", "item_failure", "cancel", "serves_after_cancel", "shutdown", "exits_on_stdin_close", "stdout_clean", "schema"):
        assert report.checks[name].ok is True, (name, report.text())


# ----- translate/1 -----

def test_each_segment_comes_back_cleaned_with_its_id_in_order(worker):
    segs = [{"id": "a", "text": "We bake every morning.", "dur_s": 2.4}, {"id": "b", "text": "   ", "dur_s": 1.0},
            {"id": "c", "text": "The ovens are hot by five.", "dur_s": None}]
    r = worker.run([item(segments=segs)])[0]
    assert r["ok"] and r["flags"] == []
    # the stand-in wraps "<to>: <line>" in a thinking block, a label, quotation marks and a note: all taken away
    assert r["segments"] == [{"id": "a", "text": "Simplified Chinese: We bake every morning."}, {"id": "b", "text": ""},
                             {"id": "c", "text": "Simplified Chinese: The ovens are hot by five."}]
    assert len(worker.chats()) == 2  # a segment with no words is not sent
    assert worker.settings == {"engine": "stand-in", "folder": worker.settings["folder"]}


def test_the_prompt_carries_the_languages_context_time_and_the_lines_around(worker):
    segs = [{"id": f"s{i}", "text": f"Line {i}.", "dur_s": 2.0} for i in range(1, 6)]
    worker.run([item(segments=segs, context="an interview about bread")])
    chats = [c["chat"] for c in worker.chats()]
    fourth = chats[3]
    system = fourth[0]["content"]
    assert system.startswith("You translate the lines of a recording from English into Simplified Chinese for a dub")
    assert "What the recording is about: an interview about bread" in system
    # the line said after it, in the system message, never in a turn of its own (only one is left after the fourth)
    assert system.endswith("(never translate it): Line 5.")
    # the three lines before it as earlier turns with their translations, then the line with its length
    assert [(m["role"], m["content"]) for m in fourth[1:]] == [
        ("user", "Line 1."), ("assistant", "Simplified Chinese: Line 1."), ("user", "Line 2."), ("assistant", "Simplified Chinese: Line 2."),
        ("user", "Line 3."), ("assistant", "Simplified Chinese: Line 3."),
        ("user", "Line 4.\n\n(About 9 characters at most: it is said in 2.0 seconds.)")]
    assert [m["content"] for m in chats[4][1::2]][0] == "Line 2."  # no more than three before
    first = chats[0]
    assert len(first) == 2 and first[0]["content"].endswith("(never translate it): Line 2. Line 3.")


def test_no_language_and_no_time_ask_for_a_plain_translation(worker):
    worker.run([item(frm=None, to="en", segments=[{"id": "s1", "text": "我们每天早上烤面包。"}])])
    chat = worker.chats()[0]["chat"]
    assert chat[0]["content"].startswith("You translate the lines of a recording into English for a dub")
    assert chat[1:] == [{"role": "user", "content": "我们每天早上烤面包。"}]
    assert "What the recording is about" not in chat[0]["content"] and "never translate" not in chat[0]["content"]


def test_traditional_chinese_and_the_same_language(worker):
    r = worker.run([item(to="zh-TW", frm="zh"), item(key="same", to="zh-Hans", frm="zh"), item(key="en", to="en-GB", frm="en-US")])
    assert r[0]["segments"][0]["text"] == "Traditional Chinese: We bake every morning."
    for x in r[1:]:
        assert x["ok"] and x["flags"] == ["same_language"] and x["segments"] == [{"id": "s1", "text": "We bake every morning."}]
    assert len(worker.chats()) == 1


def test_bad_items_fail_alone_with_what_is_wrong(worker):
    r = worker.run([item(key="no-to", to=""), {"key": "no-segs", "to": "zh", "segments": []},
                    item(key="no-id", segments=[{"text": "Hi."}]), item(key="xx", to="xx"), item(key="yy", frm="tlh"),
                    item(key="fine")])
    codes = {x["key"]: (x.get("error") or {}).get("code") for x in r}
    assert codes == {"no-to": "invalid", "no-segs": "invalid", "no-id": "invalid", "xx": "unsupported", "yy": "unsupported", "fine": None}
    assert r[3]["error"]["message"] == "This model does not translate into xx." and r[3]["error"]["data"] == {"lang": "xx"}


def test_an_answer_that_ran_into_its_budget_is_flagged(worker):
    r = worker.run([item(segments=[{"id": "s1", "text": "A LONG line."}, {"id": "s2", "text": "Another LONG line."}])])[0]
    assert r["ok"] and r["flags"] == ["cut_off"]
    assert [c["limit"] for c in worker.chats()] == [W.max_tokens("A LONG line."), W.max_tokens("Another LONG line.")]


def test_a_cancel_lands_between_segments(tmp_path):
    w = Worker(tmp_path, delay=0.1)
    try:
        rid = w.w.next_id

        def cancel_once(p):
            if p.get("frac", 0) > 0 and not getattr(cancel_once, "sent", False):
                cancel_once.sent = True
                w.w.send({"method": "cancel", "params": {"id": rid}})

        segs = [{"id": f"s{i}", "text": f"Line {i}."} for i in range(20)]
        reply, _, why = w.w.request("run", {"op": "translate/1", "options": {}, "items": [item(segments=segs)]}, 30, cancel_once)
        assert reply is not None and reply.get("error", {}).get("code") == "cancelled", why or reply
        assert len(w.chats()) < 20
    finally:
        w.close()


# ----- the worker's own helpers -----

@pytest.mark.parametrize("answer,source,want", [
    ("<think>\nhmm\n</think>\n\n我们每天早上烤面包。", "We bake every morning.", "我们每天早上烤面包。"),
    ("</think>我们烤面包。", "We bake.", "我们烤面包。"),
    ("Translation: “We bake.”", "我们烤面包。", "We bake."),
    ("译文：「我们烤面包。」", "We bake.", "我们烤面包。"),
    ("We bake.\n\n(Note: literal.)", "我们烤面包。", "We bake."),
    ('"We bake," she said.', "“我们烤面包，”她说。", '"We bake," she said.'),  # quotes inside: kept
    ('"Bake!"', '"烤！"', '"Bake!"'),  # the line itself is quoted: kept
    ("Line one.\nLine two.", "第一行。\n第二行。", "Line one.\nLine two."),  # a line of two lines keeps both
    ("", "Hi.", ""),
])
def test_clean(answer, source, want):
    assert W.clean(answer, source) == want


def test_languages_budgets_and_token_limits():
    assert W.language("zh") == W.language("zh-Hans") == W.language("zh_CN") == "Simplified Chinese"
    assert W.language("zh-Hant") == W.language("zh-TW") == W.language("zh-hk") == "Traditional Chinese"
    assert W.language("en-GB") == "English" and W.language("xx") is None and W.language(None) is None and W.language("") is None
    assert W.budget(2.0, "zh") == (9, "characters") and W.budget(2.0, "ja-JP") == (14, "characters")
    assert W.budget(2.0, "en") == (5, "words") and W.budget(0.1, "fr") == (1, "words")
    assert W.budget(None, "en") is None and W.budget(0, "en") is None and W.budget(True, "en") is None
    assert W.max_tokens("Hi.") == 48 and W.max_tokens("x" * 100) == 400 and W.max_tokens("x" * 1000) == 1024
