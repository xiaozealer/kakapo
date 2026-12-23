"""test.tone: a protocol 1 worker serving speak/1 with no model (standard library only).

Each item becomes a 440 Hz tone, 0.2 s plus 0.05 s per character of its text, at 22050 Hz mono. `strength` in the
direction sets its level and is reported as applied; every other direction control given is reported as dropped. By the
text: "fail..." fails that item, "slow..." takes about 3 s in small steps (so a cancel can stop it).
stdin is read on a thread, so describe and cancel are answered while a run is being made."""
import json
import math
import queue
import struct
import sys
import threading
import time
import wave

V = 1
RATE = 22050
out_lock = threading.Lock()
inbox = queue.Queue()
cancelled = set()
state = {"loaded": False, "peak": 900}


def say(obj):
    with out_lock:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
        sys.stdout.flush()


def reply(rid, result):
    say({"v": V, "id": rid, "result": result})


def error(rid, code, message):
    say({"v": V, "id": rid, "error": {"code": code, "message": message}})


def reader():
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get("method") == "cancel" and "id" not in msg:
            cancelled.add((msg.get("params") or {}).get("id"))
        elif msg.get("method") == "describe":
            reply(msg["id"], {"protocols": [1], "plugin": "test.tone@1.0.0", "variant": "cpu", "ops": ["speak/1"],
                              "loaded": state["loaded"]})
        else:
            inbox.put(msg)
    inbox.put(None)


def path_of(uri):
    return uri[len("file://"):] if uri.startswith("file://") else uri


def tone(path, secs, level):
    n = int(secs * RATE)
    amp = int(32767 * 0.3 * level)
    data = struct.pack(f"<{n}h", *(int(amp * math.sin(2 * math.pi * 440 * i / RATE)) for i in range(n)))
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(data)
    return n / RATE


def speak(item):
    direction = item.get("direction") or {}
    applied, dropped = [], []
    level = 1.0
    for k, v in direction.items():
        if v is None:
            continue
        if k == "strength":
            level = max(0.0, min(1.0, float(v)))
            applied.append(k)
        else:
            dropped.append(k)
    dest = path_of(item["out"])
    dur = tone(dest, 0.2 + 0.05 * len(item.get("text") or ""), level)
    return {"ok": True, "key": item.get("key"), "audio": {"uri": dest, "sample_rate": RATE, "channels": 1, "dur": dur},
            "lowering": {"applied": applied, "approximated": {}, "dropped": dropped, "native": {"level": level}}, "flags": []}


def run(rid, params):
    t0 = time.time()
    items = params.get("items") or []
    out = []
    for k, item in enumerate(items):
        text = item.get("text") or ""
        for step in range(30 if text.startswith("slow") else 1):
            if rid in cancelled:
                cancelled.discard(rid)
                return error(rid, "cancelled", "stopped")
            say({"v": V, "method": "progress", "params": {"id": rid, "frac": (k + (step + 1) / 30) / len(items), "stage": "speaking", "item": k}})
            if text.startswith("slow"):
                time.sleep(0.1)
        if text.startswith("fail"):
            out.append({"ok": False, "error": {"code": "failed", "message": "The test model could not say this."}})
            continue
        out.append(speak(item))
    state["peak"] += 100  # a peak that grows, so the host's correction upward can be seen
    reply(rid, {"secs": round(time.time() - t0, 3), "memory": {"live_mb": 800, "peak_mb": state["peak"]}, "items": out})


def main():
    threading.Thread(target=reader, daemon=True).start()
    while True:
        msg = inbox.get()
        if msg is None:
            return
        rid, method = msg.get("id"), msg.get("method")
        if method == "load":
            state["loaded"] = True
            reply(rid, {"load_s": 0.0, "memory": {"live_mb": 800, "peak_mb": 900}, "settings": {"rate": RATE}})
        elif method == "run":
            if not state["loaded"]:
                error(rid, "invalid", "The model is not loaded yet.")
            else:
                run(rid, msg.get("params") or {})
        elif method == "shutdown":
            reply(rid, {})
            return
        elif rid is not None:
            error(rid, "unsupported", f"This worker has no method {method!r}.")


if __name__ == "__main__":
    main()
