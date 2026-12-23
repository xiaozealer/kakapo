"""Offline tests for the audio Reviewer on managed runtime versions: the worker's listen/1 operation, its client, the
routing from Studio's process and the capability check the runtime manager runs. Stand-ins only: no model is loaded and
nothing is downloaded (docs/design/RUNTIME_MANAGER.md, "The audio Reviewer")."""
import json
import sys
import threading
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from kakapo import cancellation, director_profile, llm, llm_builtin, moss_audio
from kakapo.runtime import chat_client, chat_listen, chat_runtimes
from kakapo.runtime import runtime_manager as rm

QUESTION = {"q": ("Does the take match the line? A = yes, B = no.", "AB")}


@pytest.fixture(autouse=True)
def listening_arrays(monkeypatch):
    """Keep the stand-in model tests runnable on hosts without Apple's MLX."""
    try:
        import mlx.core  # noqa: F401
    except ModuleNotFoundError as exc:
        if exc.name != "mlx":
            raise
        package = ModuleType("mlx")
        core = ModuleType("mlx.core")
        core.array, core.ones, core.zeros, core.float32 = np.array, np.ones, np.zeros, np.float32
        core.clear_cache = lambda: None
        core.get_cache_memory = lambda: 0
        package.core = core
        monkeypatch.setitem(sys.modules, "mlx", package)
        monkeypatch.setitem(sys.modules, "mlx.core", core)


def clip_file(tmp_path, samples):
    path = tmp_path / "clip.npy"
    np.save(path, samples, allow_pickle=False)
    return path


# ------------------------------------------------------------------------------------------------- the request

def test_the_worker_accepts_only_a_short_audible_mono_clip(tmp_path):
    good = chat_listen.probe_clip()
    assert len(good) == chat_listen.RATE and np.isfinite(good).all()
    assert np.array_equal(chat_listen.samples(clip_file(tmp_path, good)), good)
    for bad in (np.zeros(chat_listen.RATE, np.float32),                          # silent
                good[:1000],                                                     # too short
                np.tile(good, 31),                                               # longer than 30 s
                good.astype(np.float64),                                         # not float32
                np.stack([good, good], axis=1),                                  # not mono
                np.where(np.arange(len(good)) == 5, np.nan, good).astype(np.float32)):
        with pytest.raises(ValueError):
            chat_listen.samples(clip_file(tmp_path, bad))


def test_questions_are_few_short_and_answered_by_distinct_letters():
    assert chat_listen.checks({"q": ["text", "ABCD"]}) == {"q": ("text", "ABCD")}
    for bad in ({}, {"q": ("text", "A")}, {"q": ("text", "AA")}, {"q": ("", "AB")}, {"q": ("text", "A1")},
                {str(i): ("t", "AB") for i in range(7)}, {"q": ("x" * 5000, "AB")}, ["q"]):
        with pytest.raises(ValueError):
            chat_listen.checks(bad)
    assert chat_listen.valid_scores({"q": [0.1, 2.0]}, QUESTION)
    assert not chat_listen.valid_scores({"q": [0.1]}, QUESTION)
    assert not chat_listen.valid_scores({"q": [0.1, float("nan")]}, QUESTION)
    assert not chat_listen.valid_scores({}, QUESTION)


# ------------------------------------------------------------------------------------------------- routes

def folder_with(tmp_path, cfg):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    return tmp_path


def test_the_route_follows_capability_never_the_model_name(tmp_path, monkeypatch):
    import importlib.util

    have = {"mlx_vlm": True}
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: (object() if have[name] else None) if name in have else real(name, *a))
    hears = folder_with(tmp_path / "anything", {"model_type": "x", "audio_config": {"hidden_size": 8}})
    text = folder_with(tmp_path / "gemma-4-audio", {"model_type": "gemma4"})  # a name says nothing
    assert chat_listen.declares_audio(hears) and chat_listen.route(hears) == "library"
    assert not chat_listen.declares_audio(text) and chat_listen.route(text) is None
    have["mlx_vlm"] = False                                     # an environment built without MLX-VLM cannot listen
    assert chat_listen.route(hears) is None
    monkeypatch.setattr(moss_audio, "metadata", lambda folder: {"tag": 1} if Path(folder) == text else None)
    assert chat_listen.route(text) == "adapter"                 # Studio's verified export, wherever it runs


class FakeTokenizer:
    def encode(self, text, add_special_tokens=True):
        return [ord(text)] if len(text) == 1 else [1, 2]


def fake_vlm(monkeypatch, tower=True, features=True, calls=None):
    """MLX-VLM's public entry points, as a stand-in: load, apply_chat_template and prepare_inputs."""
    import mlx.core as mx

    calls = [] if calls is None else calls

    class Model:
        config = SimpleNamespace(model_type="any")
        audio_tower = object() if tower else None

        def __call__(self, ids, pixel_values=None, mask=None, **inputs):
            calls.append(("forward", sorted(inputs)))
            logits = mx.zeros((1, 3, 128))
            logits[0, -1, ord("B")] = 5.0
            return SimpleNamespace(logits=logits)

    def load(path):
        calls.append(("load", path))
        return Model(), SimpleNamespace(tokenizer=FakeTokenizer())

    def prepare_inputs(processor, audio=None, prompts=None):
        calls.append(("prepare", len(audio), prompts))
        out = {"input_ids": mx.array([[1, 2, 3]]), "attention_mask": mx.array([[1, 1, 1]])}
        if features:
            out.update(input_features=mx.zeros((1, 4, 8)), input_features_mask=mx.ones((1, 4)))
        return out

    package = ModuleType("mlx_vlm")
    package.utils = SimpleNamespace(load=load, prepare_inputs=prepare_inputs)
    package.prompt_utils = SimpleNamespace(apply_chat_template=lambda p, c, text, num_audios=0: f"<audio:{num_audios}>{text}")
    monkeypatch.setitem(sys.modules, "mlx_vlm", package)
    monkeypatch.setitem(sys.modules, "mlx_vlm.utils", package.utils)
    monkeypatch.setitem(sys.modules, "mlx_vlm.prompt_utils", package.prompt_utils)
    monkeypatch.setattr(chat_listen, "route", lambda folder: "library")
    return calls


def test_the_library_route_uses_the_environments_own_audio_input(tmp_path, monkeypatch):
    calls = fake_vlm(monkeypatch)
    asked = {"q": QUESTION["q"], "r": ("Is the bed too loud? A = yes, B = no, C = unsure.", "ABC")}
    seen = []
    scores, how = chat_listen.Listening(tmp_path, {})(chat_listen.probe_clip(), asked, lambda: seen.append(1))
    assert how == "library" and set(scores) == {"q", "r"} and scores["q"][1] == 5.0 and scores["q"][0] == 0.0
    assert ("load", str(tmp_path)) in calls
    assert [c for c in calls if c[0] == "prepare"][0][2].startswith("<audio:1>")   # the model's own audio prompt
    assert all("input_features" in c[1] for c in calls if c[0] == "forward")
    assert len(seen) == 3                                                          # before loading and per question


@pytest.mark.parametrize("tower, features", [(False, True), (True, False)])
def test_the_library_route_without_audio_input_is_unsupported(tmp_path, monkeypatch, tower, features):
    fake_vlm(monkeypatch, tower=tower, features=features)
    with pytest.raises(chat_listen.Unsupported):
        chat_listen.Listening(tmp_path, {})(chat_listen.probe_clip(), QUESTION, lambda: None)


def test_listening_stops_between_questions(tmp_path, monkeypatch):
    calls = fake_vlm(monkeypatch)
    asked = {"q": QUESTION["q"], "r": QUESTION["q"]}
    ticks = iter([None, None, cancellation.Stopped()])

    def checkpoint():
        if isinstance(stop := next(ticks), Exception):
            raise stop
    with pytest.raises(cancellation.Stopped):
        chat_listen.Listening(tmp_path, {})(chat_listen.probe_clip(), asked, checkpoint)
    assert len([c for c in calls if c[0] == "forward"]) == 1


def test_the_adapter_route_needs_the_text_model_loaded_by_mlx_lm(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_listen, "route", lambda folder: "adapter")
    monkeypatch.setattr(moss_audio, "metadata", lambda folder: {"tag": 1})
    monkeypatch.setattr(moss_audio, "verify", lambda *a, **k: None)
    with pytest.raises(chat_listen.Unsupported):                   # a library-wrapped model has no embed_tokens
        chat_listen.Listening(tmp_path, {"model": object(), "tokenizer": object()})(chat_listen.probe_clip(), QUESTION,
                                                                                    lambda: None)
    model = SimpleNamespace(model=SimpleNamespace(embed_tokens=object()))
    monkeypatch.setattr(moss_audio, "Tower", lambda folder: SimpleNamespace(encode=lambda samples: "encoded"))
    monkeypatch.setattr(moss_audio, "logits", lambda m, t, text, encoded, letters: [1.0] * len(letters))
    scores, how = chat_listen.Listening(tmp_path, {"model": model, "tokenizer": object()})(
        chat_listen.probe_clip(), QUESTION, lambda: None)
    assert how == "adapter" and scores == {"q": [1.0, 1.0]}


# ------------------------------------------------------------------------------------------------- worker and client

def test_the_worker_operation_answers_scores_or_unsupported(tmp_path, monkeypatch):
    from kakapo_plugin._vs_worker import Cancelled

    from kakapo.runtime import chat_worker

    path = clip_file(tmp_path, chat_listen.probe_clip())
    item = {"audio": str(path), "checks": {"q": list(QUESTION["q"])}}
    monkeypatch.setattr(llm_builtin, "_STATE", {"path": tmp_path})
    answers = iter([({"q": [0.0, 1.0]}, "library"), chat_listen.Unsupported("no audio input"),
                    ({"q": [0.0]}, "library"), cancellation.Stopped()])

    def listening(root, state):
        def hear(clip, asked, checkpoint):
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer
        return hear
    monkeypatch.setattr(chat_listen, "Listening", listening)
    stop = threading.Event()
    assert chat_worker.ChatWorker.listen(stop, item) == {"scores": {"q": [0.0, 1.0]}, "route": "library"}
    assert chat_worker.ChatWorker.listen(stop, item)["unsupported"]
    with pytest.raises(ValueError):
        chat_worker.ChatWorker.listen(stop, item)                  # incomplete answers are an error, never a verdict
    with pytest.raises(Cancelled):
        chat_worker.ChatWorker.listen(stop, item)
    monkeypatch.setattr(llm_builtin, "_STATE", {})
    with pytest.raises(ValueError, match="No model"):
        chat_worker.ChatWorker.listen(stop, item)
    assert "listen/1" in chat_worker.ChatWorker.ops


def test_the_client_sends_a_private_clip_and_removes_it(monkeypatch):
    sent = []

    def run(op, items, **kwargs):
        item = items[0]
        sent.append((op, Path(item["audio"]), Path(item["audio"]).exists()))
        assert np.load(item["audio"]).dtype == np.float32
        return {"items": [next(replies)]}
    replies = iter([{"ok": True, "scores": {"q": [0.5, 1.5]}, "route": "adapter"}, {"ok": True, "unsupported": True},
                    {"ok": True, "scores": {"q": [0.5]}}, {"ok": False, "error": {"message": "out of memory"}}])
    client = SimpleNamespace(run=run, cancel=lambda: True)
    clip = chat_listen.probe_clip()
    assert chat_client.listen(client, clip, QUESTION, time.time() + 60) == {"q": [0.5, 1.5]}
    assert client.heard_by == "adapter"
    assert chat_client.listen(client, clip, QUESTION, time.time() + 60) is NotImplemented
    with pytest.raises(RuntimeError, match="incomplete"):
        chat_client.listen(client, clip, QUESTION, time.time() + 60)
    with pytest.raises(RuntimeError, match="out of memory"):
        chat_client.listen(client, clip, QUESTION, time.time() + 60)
    assert all(op == "listen/1" and existed and not path.exists() and not path.parent.exists()
               for op, path, existed in sent)
    with pytest.raises(TimeoutError):
        chat_client.listen(client, clip, QUESTION, time.time() - 1)


def test_the_client_cancels_the_worker_when_the_review_stops():
    from kakapo.runtime import protocol

    stop, interrupted = threading.Event(), threading.Event()

    def run(op, items, **kwargs):
        stop.set()
        assert interrupted.wait(2)
        raise protocol.Cancelled("stopped")
    client = SimpleNamespace(run=run, cancel=lambda: interrupted.set() or True)
    with pytest.raises(cancellation.Stopped), cancellation.using(stop):
        chat_client.listen(client, chat_listen.probe_clip(), QUESTION, time.time() + 60)
    assert interrupted.is_set()


# ------------------------------------------------------------------------------------------------- Studio's side

def serial(monkeypatch, folder, engine, managed=True, tag=None, known=None):
    """Studio's serial model thread, run inline, with a stand-in load: `engine` is where an ordinary load lands (the
    worker, or Studio's process when the worker would not start); a bundled load always lands in Studio's process."""
    monkeypatch.setattr(llm_builtin, "_run", lambda fn, timeout=None: fn())
    monkeypatch.setattr(director_profile, "identity", lambda path: "id")
    monkeypatch.setattr(moss_audio, "metadata", lambda folder: tag)
    monkeypatch.setattr(moss_audio, "verify", lambda *a, **k: None)
    monkeypatch.setattr(chat_runtimes, "label", lambda folder: "mlx-lm")
    monkeypatch.setattr(chat_runtimes, "isolated", lambda runtime, folder: managed)
    monkeypatch.setattr(rm, "listening_result", lambda runtime, folder: known)
    monkeypatch.setattr(rm, "in_process_listens", lambda path: bool(tag))
    loads = []

    def load(path, expected=None, bundled=False):
        loads.append("bundled" if bundled else engine)
        where = "mlx" if bundled else engine
        llm_builtin._STATE.update(engine=where, model="worker-client" if where == "worker" else "model",
                                  tokenizer="tokenizer", path=folder, bundled=bundled)
    monkeypatch.setattr(llm_builtin, "_load", load)
    monkeypatch.setattr(llm_builtin, "_STATE", {"engine": None, "model": None, "audio_encoder": None})
    monkeypatch.setattr(moss_audio, "Tower", lambda folder: SimpleNamespace(encode=lambda samples: "encoded"))
    monkeypatch.setattr(moss_audio, "logits", lambda m, t, text, encoded, letters: [9.0] * len(letters))
    return loads


def worker_answers(monkeypatch, *answers):
    answers = iter(answers)

    def listen(client, samples, checks, deadline):
        answer = next(answers)
        if isinstance(answer, BaseException):
            raise answer
        return answer
    monkeypatch.setattr(chat_client, "listen", listen)


def hear(tmp_path):
    return llm_builtin.listen(tmp_path, "id", chat_listen.probe_clip(), QUESTION)


def test_moss_on_a_managed_version_listens_in_its_worker_first(tmp_path, monkeypatch):
    loads = serial(monkeypatch, tmp_path, "worker", tag={"tag": 1})
    worker_answers(monkeypatch, {"q": [0.0, 1.0]})
    assert hear(tmp_path) == {"q": [0.0, 1.0]} and loads == ["worker"]


@pytest.mark.parametrize("answer", [NotImplemented, RuntimeError("worker exited"), ValueError("bad checkpoint")])
def test_moss_falls_back_to_studios_bundled_path_when_the_worker_cannot_listen(tmp_path, monkeypatch, answer):
    loads = serial(monkeypatch, tmp_path, "worker", tag={"tag": 1})
    worker_answers(monkeypatch, answer)
    assert hear(tmp_path) == {"q": [9.0, 9.0]}                       # Studio's own adapter, unchanged
    assert loads == ["worker", "bundled"] and llm_builtin._STATE["bundled"]


def test_a_version_known_not_to_listen_goes_straight_to_the_bundled_path(tmp_path, monkeypatch):
    loads = serial(monkeypatch, tmp_path, "worker", tag={"tag": 1}, known="unsupported")
    worker_answers(monkeypatch)                                       # the worker is never asked
    assert hear(tmp_path) == {"q": [9.0, 9.0]} and loads == ["bundled"]


@pytest.mark.parametrize("stop", [cancellation.Stopped(), TimeoutError("late")])
def test_a_stopped_or_late_review_is_never_retried_on_the_fallback(tmp_path, monkeypatch, stop):
    loads = serial(monkeypatch, tmp_path, "worker", tag={"tag": 1})
    worker_answers(monkeypatch, stop)
    with pytest.raises(type(stop)):
        hear(tmp_path)
    assert loads == ["worker"]


@pytest.mark.parametrize("known", [None, "unsupported"])
def test_no_bundled_retry_without_a_host_runtime(tmp_path, monkeypatch, known):
    loads = serial(monkeypatch, tmp_path, "worker", tag={"tag": 1}, known=known)
    monkeypatch.setattr(rm, "in_process_listens", lambda path: False)
    worker_answers(monkeypatch, NotImplemented)
    with pytest.raises(llm_builtin.Unavailable, match="cannot listen"):
        hear(tmp_path)
    assert loads == (["worker"] if known is None else [])


def test_a_library_listener_has_no_fallback(tmp_path, monkeypatch):
    loads = serial(monkeypatch, tmp_path, "worker")
    worker_answers(monkeypatch, {"q": [0.0, 1.0]}, NotImplemented, RuntimeError("worker exited"))
    assert hear(tmp_path) == {"q": [0.0, 1.0]}
    with pytest.raises(llm_builtin.Unavailable, match="cannot listen"):
        hear(tmp_path)
    with pytest.raises(RuntimeError):
        hear(tmp_path)
    assert "bundled" not in loads


def test_studios_own_process_still_needs_its_adapter(tmp_path, monkeypatch):
    loads = serial(monkeypatch, tmp_path, "mlx", managed=False)
    with pytest.raises(llm_builtin.Unavailable, match="audio encoder"):
        hear(tmp_path)
    assert loads == []                                              # refused before loading anything
    loads = serial(monkeypatch, tmp_path, "mlx", managed=False, tag={"tag": 1})
    assert hear(tmp_path) == {"q": [9.0, 9.0]} and loads == ["mlx"]  # the in-process path, unchanged
    loads = serial(monkeypatch, tmp_path, "mlx")                     # its version would not start: Studio's process
    with pytest.raises(llm_builtin.Unavailable, match="audio encoder"):
        hear(tmp_path)


def test_can_listen_on_a_managed_version(tmp_path, monkeypatch):
    monkeypatch.setattr(llm_builtin, "engine", lambda: "mlx")
    monkeypatch.setattr(llm_builtin, "problem", lambda folder: "")
    monkeypatch.setattr(chat_runtimes, "label", lambda folder: "mlx-lm")
    monkeypatch.setattr(chat_runtimes, "isolated", lambda runtime, folder: True)
    tag, heard = {"value": None}, {"value": False}
    monkeypatch.setattr(moss_audio, "metadata", lambda folder: tag["value"])
    monkeypatch.setattr(rm, "listens", lambda runtime, folder: heard["value"])
    assert not llm.can_listen(tmp_path)              # no adapter and no passed check: it does not listen
    heard["value"] = True
    assert llm.can_listen(tmp_path)                  # the environment's own audio input passed its check
    heard["value"], tag["value"] = False, {"tag": 1}
    assert llm.can_listen(tmp_path)                  # Studio's adapter: the worker, else the bundled path
    monkeypatch.setattr(llm_builtin, "problem", lambda folder: "missing weights")
    assert not llm.can_listen(tmp_path)


def test_the_capability_check_loads_the_candidate_and_asks_one_question(monkeypatch):
    stopped = []
    started = []

    def start(runtime, folder, python=None):
        client = SimpleNamespace(stop=lambda: stopped.append(folder), heard_by="library")
        started.append((runtime, folder, python))
        return client
    answers = iter([{"probe": [1.0, 0.0]}, NotImplemented, cancellation.Stopped()])

    def listen(client, samples, checks, deadline):
        assert checks == chat_listen.PROBE_CHECK and len(samples) == chat_listen.RATE
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(chat_client, "start", start)
    monkeypatch.setattr(chat_client, "listen", listen)
    assert rm.default_hear("mlx-lm", "/py", "/m", lambda: False) == {"listening": "passed", "route": "library"}
    assert rm.default_hear("mlx-lm", "/py", "/m", lambda: False) == {"listening": "unsupported"}
    with pytest.raises(rm.Stopped):
        rm.default_hear("mlx-lm", "/py", "/m", lambda: False)
    assert len(stopped) == 3 and started[0] == ("mlx-lm", Path("/m"), "/py")   # the worker is always stopped


def test_the_report_names_the_model_that_listened(tmp_path, monkeypatch):
    import soundfile as sf

    from kakapo.reviewer import Review, listener

    folder = tmp_path / "gemma-4-e4b-it-4bit"
    folder.mkdir()
    provider = SimpleNamespace(folder=folder, listen=lambda samples, checks: {"background": [0, 1, 4, 3]})
    monkeypatch.setattr(llm, "reviewer_completion", lambda project: provider)
    monkeypatch.setattr(llm, "can_listen", lambda path: path == folder)
    audio = tmp_path / "take.wav"
    sf.write(audio, .1 * np.sin(np.arange(16000) * 200 * np.pi / 8000), 16000)
    result = Review("podcast", {}).result()
    listener.attach(result, SimpleNamespace(policy="personal"), audio, background=True)
    assert result["models"]["listening"] == "gemma-4-e4b-it-4bit"
    line = listener.summary(result, lambda en, zh: en)
    assert line.startswith("gemma-4-e4b-it-4bit listening estimate") and "MOSS" not in line
