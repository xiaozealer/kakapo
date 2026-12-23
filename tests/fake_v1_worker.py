"""A stand-in for a protocol v1 worker (docs/design/CONTRACTS.md section 1), with no model (standard library only).

It answers describe at once, without loading; load reports progress and then its memory; run before load answers
"invalid". A run's items say what happens to them by their text: "fail..." fails that item (the others are made),
"slow..." takes about 3 s in small steps (so a cancel can stop it: the run then answers "cancelled"), "oom..." makes the
whole run answer "out_of_memory" in the first process that sees it (a marker file next to the item's output remembers
it). Every other item is written as a short silent wav at its "out" path (a file:// URI or an absolute path).
stdin is read on a thread, so describe and cancel are answered while a run is being made; the worker exits when stdin
closes or after shutdown.

FAKE_BASE_MB / FAKE_LEAK_MB: the live memory it reports after load, and how much more after every run.
FAKE_LOAD_S: how long load takes (default 0.3 s, in three progress steps).
FAKE_V1_LOG: a file each request's method is appended to.
"""
import json
import os
import queue
import sys
import threading
import time
import wave

V = 1
out_lock = threading.Lock()
inbox = queue.Queue()
cancelled = set()
state = {"loaded": False, "mb": int(os.environ.get("FAKE_BASE_MB", "1000")), "peak": 0}
leak = int(os.environ.get("FAKE_LEAK_MB", "0"))


def say(obj):
    with out_lock:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
        sys.stdout.flush()


def reply(rid, result):
    say({"v": V, "id": rid, "result": result})


def error(rid, code, message):
    say({"v": V, "id": rid, "error": {"code": code, "message": message}})


def progress(rid, frac, stage, item=None):
    params = {"id": rid, "frac": frac, "stage": stage}
    if item is not None:
        params["item"] = item
    say({"v": V, "method": "progress", "params": params})


def memory():
    state["peak"] = max(state["peak"], state["mb"] + 300)
    return {"live_mb": state["mb"], "peak_mb": state["peak"]}


def describe(rid):
    reply(rid, {"protocols": [1], "plugin": "test.fake@1.0.0", "variant": "fake", "ops": ["speak/1"], "loaded": state["loaded"]})


def reader():
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if os.environ.get("FAKE_V1_LOG") and "id" in msg:
            with open(os.environ["FAKE_V1_LOG"], "a") as f:
                f.write(msg.get("method", "") + "\n")
        if msg.get("method") == "cancel" and "id" not in msg:
            cancelled.add((msg.get("params") or {}).get("id"))
        elif msg.get("method") == "describe":
            describe(msg["id"])
        else:
            inbox.put(msg)
    inbox.put(None)


def path_of(uri):
    return uri[len("file://"):] if uri.startswith("file://") else uri


def write_wav(path):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(22050)
        w.writeframes(b"\0\0" * 2205)


def run(rid, params):
    t0 = time.time()
    items = params.get("items") or []
    out = []
    for k, item in enumerate(items):
        text = item.get("text", "")
        dest = path_of(item.get("out", ""))
        if text.startswith("oom") and not os.path.exists(dest + ".oom"):
            open(dest + ".oom", "w").close()
            return error(rid, "out_of_memory", "The model ran out of memory.")
        for step in range(30 if text.startswith("slow") else 1):
            if rid in cancelled:
                cancelled.discard(rid)
                return error(rid, "cancelled", "stopped")
            progress(rid, (k + (step + 1) / 30) / max(len(items), 1), "speaking", item=k)
            time.sleep(0.1 if text.startswith("slow") else 0.0)
        if rid in cancelled:
            cancelled.discard(rid)
            return error(rid, "cancelled", "stopped")
        if text.startswith("fail"):
            out.append({"ok": False, "error": {"code": "failed", "message": "The fake model could not say this line."}})
            continue
        write_wav(dest)
        out.append({"ok": True, "audio": {"uri": item.get("out"), "sample_rate": 22050, "dur": 0.1}, "flags": []})
    state["mb"] += leak
    reply(rid, {"secs": round(time.time() - t0, 2), "memory": memory(), "items": out})


def main():
    threading.Thread(target=reader, daemon=True).start()
    while True:
        msg = inbox.get()
        if msg is None:
            return
        rid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if msg.get("v") != V:
            if rid is not None:
                error(rid, "unsupported", "This worker speaks protocol version 1 only.")
            continue
        if method == "load":
            steps = 3
            for k in range(steps):
                progress(rid, k / steps, "loading the model")
                time.sleep(float(os.environ.get("FAKE_LOAD_S", "0.3")) / steps)
            state["loaded"] = True
            reply(rid, {"load_s": 0.3, "memory": memory(), "settings": {"steps": 10}})
        elif method == "run":
            if not state["loaded"]:
                error(rid, "invalid", "The model is not loaded yet.")
            else:
                run(rid, params)
        elif method == "shutdown":
            reply(rid, {})
            return
        elif rid is not None:
            error(rid, "unsupported", f"This worker has no method {method!r}.")


if __name__ == "__main__":
    main()
