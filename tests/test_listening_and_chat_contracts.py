"""The contracts of the three kinds of model the Models sheet has that had no plugin form: emotion/1 (the mood of a clip),
diarize/1 (who speaks when) and chat/1 (an answer in writing, as JSON when a schema is given). docs/design/CONTRACTS.md
section 8. Reads the schema files and the page only; no worker runs here (the plugins have their own tests)."""
import importlib
import json
import re
import sys
from pathlib import Path

from kakapo import recipes
from kakapo.runtime import registry as rg
from kakapo.studio.page import read_page

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "sdk" / "conformance") not in sys.path:
    sys.path.insert(0, str(ROOT / "sdk" / "conformance"))
kit_schema = importlib.import_module("vs_conformance.schema")
NAMES = ("emotion", "diarize", "chat")
FAILED = {"ok": False, "key": "k", "error": {"code": "invalid", "message": "The input audio file does not exist."}}


def check(op, value, part):
    return kit_schema.validate(value, kit_schema.op_schema(op), f"#/$defs/{part}")


def test_emotion_scores_every_label_between_0_and_1():
    assert check("emotion/1", {"key": "k", "audio": "/abs/clip.wav"}, "item") == []
    assert check("emotion/1", {"key": "k"}, "item") != []
    ok = {"ok": True, "key": "k", "scores": {"neutral": 0.62, "happy": 0.05, "sad": 0.21, "angry": 0.12}}
    assert check("emotion/1", ok, "result") == []
    assert check("emotion/1", {**ok, "flags": ["truncated"]}, "result") == []
    assert check("emotion/1", {**ok, "scores": {"neutral": 1.2, "sad": 0.0}}, "result") != [], "a number over 1"
    assert check("emotion/1", {**ok, "scores": {"neutral": 1.0}}, "result") != [], "one label is not a comparison"
    assert check("emotion/1", {**ok, "scores": {"neutral": "high", "sad": 0.1}}, "result") != []
    assert check("emotion/1", {"ok": True, "key": "k"}, "result") != []
    assert check("emotion/1", FAILED, "result") == []


def test_diarize_gives_turns_that_may_overlap_and_the_labels_used():
    assert check("diarize/1", {"key": "k", "audio": "file:///abs/in.wav"}, "item") == []
    assert check("diarize/1", {"key": "k", "audio": "/abs/in.wav", "max_speakers": None}, "item") == []
    assert check("diarize/1", {"key": "k", "audio": "/abs/in.wav", "max_speakers": 2}, "item") == []
    assert check("diarize/1", {"key": "k", "audio": "/abs/in.wav", "max_speakers": 0}, "item") != []
    ok = {"ok": True, "key": "k", "turns": [{"start": 0.0, "end": 4.12, "speaker": "0"}, {"start": 3.8, "end": 9.5, "speaker": "1"}], "speakers": ["1", "0"]}
    assert check("diarize/1", ok, "result") == []
    assert check("diarize/1", {"ok": True, "key": "k", "turns": [], "speakers": [], "flags": ["no_speech"]}, "result") == []
    assert check("diarize/1", {**ok, "speakers": ["0", "0"]}, "result") != [], "a label named twice"
    assert check("diarize/1", {**ok, "turns": [{"start": 0.0, "end": 1.0}]}, "result") != [], "a turn with no speaker"
    assert check("diarize/1", {"ok": True, "key": "k", "turns": []}, "result") != []
    assert check("diarize/1", FAILED, "result") == []


def test_chat_takes_one_message_and_an_optional_schema():
    assert check("chat/1", {"key": "k", "prompt": "Who speaks this line?"}, "item") == []
    assert check("chat/1", {"key": "k", "prompt": "Who?", "schema": {"type": "object"}, "max_tokens": 800}, "item") == []
    assert check("chat/1", {"key": "k", "prompt": "Who?", "schema": None}, "item") == []
    assert check("chat/1", {"key": "k", "prompt": ""}, "item") != []
    assert check("chat/1", {"key": "k", "prompt": "Who?", "schema": "json"}, "item") != []
    assert check("chat/1", {"key": "k", "prompt": "Who?", "max_tokens": 0}, "item") != []
    ok = {"ok": True, "key": "k", "text": '{"speaker": "Anna"}', "usage": {"prompt_tokens": 212, "completion_tokens": 9}}
    assert check("chat/1", ok, "result") == []
    assert check("chat/1", {**ok, "flags": ["cut_off"]}, "result") == []
    assert check("chat/1", {**ok, "usage": {"prompt_tokens": 212}}, "result") != []
    assert check("chat/1", {"ok": True, "key": "k", "usage": ok["usage"]}, "result") != [], "no text"
    assert check("chat/1", FAILED, "result") == []


def test_each_has_its_group_in_the_models_sheet_and_its_words():
    assert (rg.TASKS["emotion"], rg.TASKS["diarize"], rg.TASKS["chat"]) == ("listening", "listening", "llm")
    page = read_page()
    assert "PLUG_TASK" not in page, "the page's groups are the registry's: it draws the server's x.task"
    words = page[page.index("const OP_WORDS = "):page.index("async function loadPlugins")]
    for name in NAMES:
        assert re.search(rf"\b{name}: t\(", words), name
        en, zh = recipes.OP_WORDS[name]
        assert en and zh


def test_the_contracts_document_shows_each():
    doc = (ROOT / "docs/design/CONTRACTS.md").read_text(encoding="utf-8")
    for name in NAMES:
        assert f"// {name}/1:" in doc, name
    for line in re.findall(r"^\{.*\}$", doc[doc.index("// emotion/1:"):doc.index("These three read and write no audio")], re.M):
        value = json.loads(line.replace("…", "x"))
        op = "emotion/1" if "scores" in value or set(value) == {"key", "audio"} else "diarize/1" if "turns" in value or "max_speakers" in value else "chat/1"
        assert check(op, value, "result" if "ok" in value else "item") == [], line


def test_a_manifest_keeps_what_each_contract_lets_a_plugin_say():
    """labels and max_s (emotion/1), max_speakers and overlap (diarize/1), json_schema (chat/1) are read into the
    operation's record, so the host can show and use them without reading plugin.toml itself."""
    from kakapo import emotion

    reg = rg.load(backend="mlx", installed=False)
    ser = reg.get("astar.meralion-ser").op("emotion")
    assert list(ser.labels) == list(emotion.LABELS) and ser.max_s == 30
    who = reg.get("nvidia.nemotron3-diarization").op("diarize")
    assert who.max_speakers == 8 and who.overlap is True
    for pid in ("kakapo.director-0.8b", "kakapo.director-2b"):
        assert reg.get(pid).op("chat").json_schema == "constrained"
    speak = reg.get("openbmb.voxcpm2").op("speak")
    assert speak.labels == () and speak.max_speakers is None and speak.json_schema == ""


def test_a_manifest_with_another_json_schema_word_is_refused():
    from kakapo.runtime import manifest as mf

    with open(ROOT / "src" / "kakapo" / "plugins" / "kakapo.director-2b" / "plugin.toml", "rb") as f:
        data = mf.tomllib.load(f)
    assert mf.parse(data).op("chat").json_schema == "constrained"
    data["op"][0]["json_schema"] = "always"
    try:
        mf.parse(data)
    except mf.ManifestError as ex:
        assert "json_schema" in str(ex)
    else:
        raise AssertionError("a json_schema that is not constrained, prompted or none was accepted")


def test_the_chat_model_answers_freely_when_no_schema_is_given(capsys):
    """chat/1's schema may be null. The studio's chat code then makes no grammar and says nothing: before, null went
    to the grammar compiler, failed there, and was answered freely with a line in the log each time."""
    from kakapo import llm_builtin

    assert llm_builtin._grammar(None) is None
    assert capsys.readouterr().out == ""
