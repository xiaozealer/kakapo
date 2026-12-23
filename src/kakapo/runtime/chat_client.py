"""Isolated text and audio inference sharing the host's language-model memory slot."""
import os
import tempfile
import threading
import time
from pathlib import Path

from kakapo import cancellation, config, llm_builtin, llm_functions, model_stream, saved_prefixes
from kakapo.runtime import chat_runtimes, protocol
from kakapo.runtime.worker import WorkerClient


def start(runtime, path, python=None):
    """Start the isolated worker for a model: in `python`'s environment, else the one the runtime manager binds the
    model to (its pinned version, else the runtime's active one)."""
    import kakapo_plugin

    python = python or chat_runtimes.executable(runtime, path)
    if not python:
        raise llm_builtin.Unavailable(chat_runtimes.setup_message(runtime))
    env = config.child_env()
    env.update(PYTHONPATH=os.pathsep.join((str(config.PACKAGE_PARENT), str(Path(kakapo_plugin.__file__).resolve().parents[1]))),
               HF_HUB_OFFLINE="1", PYTHONNOUSERSITE="1", KAKAPO_CHAT_RUNTIME=runtime)
    client = WorkerClient([str(python), "-P", "-m", "kakapo.runtime.chat_worker"], protocol=1, env=env,
                          name=runtime, watch_idle=False, load_params={"weights": {"main": str(path)}, "cache": str(saved_prefixes.root())})
    try:
        client.start()
        if client.settings.get("runtime") != runtime:
            raise llm_builtin.Unavailable("The worker loaded a different runtime.")
    except BaseException:
        client.stop()
        raise
    return client


def _watch(client, deadline, stop):
    """Cancel the worker's request when the caller stops or the deadline passes; returns the event that ends it."""
    done = threading.Event()

    def watch():
        while not done.wait(0.1):
            if time.time() > deadline or (stop is not None and stop.is_set()):
                if client.cancel():
                    return

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    return done, watcher


def listen(client, samples, checks, deadline):
    """Ask the worker's model about one clip (mono float32 at 16 kHz): {key: [score per letter]}, with the route it
    listened through as `client.heard_by`. NotImplemented when this runtime version cannot listen to the model.
    The clip goes through a private temporary file, removed afterwards."""
    import numpy as np

    from kakapo.runtime import chat_listen

    cancellation.checkpoint()
    if time.time() >= deadline:
        raise TimeoutError("The listening request expired while waiting for the worker.")
    asked = chat_listen.checks(checks)
    with tempfile.TemporaryDirectory(prefix="vs-listen-") as folder:
        clip = Path(folder) / "clip.npy"
        np.save(clip, np.ascontiguousarray(samples, dtype=np.float32), allow_pickle=False)
        item = dict(key="q", audio=str(clip), checks={k: list(v) for k, v in asked.items()}, deadline=deadline)
        done, watcher = _watch(client, deadline, cancellation.current())
        try:
            got = client.run("listen/1", [item], retry_oom=False)["items"][0]
        except protocol.Cancelled:
            cancellation.checkpoint()
            if time.time() >= deadline:
                raise TimeoutError("The model did not listen in time.") from None
            raise
        finally:
            done.set()
            watcher.join()
    cancellation.checkpoint()
    if not got.get("ok"):
        raise RuntimeError((got.get("error") or {}).get("message") or "The chat worker could not listen.")
    if got.get("unsupported"):
        return NotImplemented
    if not chat_listen.valid_scores(got.get("scores"), asked):
        raise RuntimeError("The chat worker's answers were incomplete.")
    client.heard_by = got.get("route")
    return got["scores"]


def complete(client, prompt, schema, max_tokens, deadline, tools, thinking):
    from kakapo.llm import _Listener

    cancellation.checkpoint()
    if time.time() >= deadline:
        raise TimeoutError("The language request expired while waiting for the worker.")
    stop = cancellation.current()
    stream = model_stream.reply() if tools is not None else model_stream.answer(decoded=True)
    item = dict(key="q", prompt=prompt, schema=schema, tools=tools, thinking=thinking, max_tokens=max_tokens,
                deadline=deadline, stream=stream is not None, prose=stream.name if stream else None)
    done, watcher = _watch(client, deadline, stop)
    try:
        try:
            got = client.run("tool_chat/1" if tools is not None else "chat/1", [item],
                             listener=_Listener(client.name, stream, stop), retry_oom=False)["items"][0]
        except protocol.Cancelled:
            cancellation.checkpoint()
            if time.time() >= deadline:
                raise TimeoutError("The model did not answer in time.") from None
            raise
        cancellation.checkpoint()
        if not got.get("ok"):
            error = got.get("error") or {}
            kind = (error.get("data") or {}).get("type")
            exceptions = (TimeoutError, llm_functions.InvalidCall, llm_functions.Unfinished, llm_functions.RepeatedReasoning)
            exc = next((t for t in exceptions if t.__name__ == kind), RuntimeError)
            raise exc(error.get("message") or "The chat worker failed.")
        if got.get("unsupported"):
            if stream:
                stream.discard()
            return NotImplemented
        if isinstance(got.get("used_options"), list):
            from kakapo.runtime.model_options import CHAT

            llm_builtin._STATE["used_options"] = [k for k in (*CHAT, "reasoning_effort", "response_tokens")
                                                  if k in got["used_options"]]
        if tools is not None:
            message = got["message"]
            if stream:
                stream.end(message["content"], used=not message["tool_calls"])
            return message
        if stream:
            stream.settle(got["text"])
        return got["text"], got["usage"]
    except BaseException:
        if stream:
            stream.discard()
        raise
    finally:
        done.set()
        watcher.join()
