"""test.split: a protocol 1 worker serving separate/1 with no model (standard library only).

Each stem keeps the input's exact length: "speech" is the input at half level (--level changes it), every other stem
is silence. The input must be 16-bit PCM WAV; anything else fails that item. TEST_SPLIT_FAIL=1 fails every item.
stdin is read on a thread, so describe and cancel are answered while a run is being made."""
import json
import os
import queue
import struct
import sys
import threading
import time
import wave

V = 1
LEVEL = float(sys.argv[sys.argv.index("--level") + 1]) if "--level" in sys.argv else 0.5
out_lock = threading.Lock()
inbox = queue.Queue()
cancelled = set()
state = {"loaded": False}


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
            reply(msg["id"], {"protocols": [1], "plugin": "test.split@1.0.0", "variant": "cpu", "ops": ["separate/1"],
                              "loaded": state["loaded"]})
        else:
            inbox.put(msg)
    inbox.put(None)


def path_of(uri):
    return uri[len("file://"):] if uri.startswith("file://") else uri


def split(item):
    src = path_of(item["audio"])
    with wave.open(src, "rb") as w:
        ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        frames = w.readframes(n)
    if width != 2:
        return {"ok": False, "error": {"code": "unsupported", "message": "This test model reads 16-bit recordings only."}}
    count = len(frames) // 2
    samples = struct.unpack(f"<{count}h", frames)
    stems = {}
    for name in item.get("stems") or ["speech", "music"]:
        dest = path_of(item["out"][name])
        if name == "speech":
            data = struct.pack(f"<{count}h", *(int(s * LEVEL) for s in samples))
        else:
            data = b"\0\0" * count
        with wave.open(dest, "wb") as w:
            w.setnchannels(ch)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(data)
        stems[name] = {"uri": dest, "sample_rate": rate, "channels": ch, "dur": n / rate}
    return {"ok": True, "key": item.get("key"), "stems": stems}


def run(rid, params):
    t0 = time.time()
    items = params.get("items") or []
    out = []
    for k, item in enumerate(items):
        if rid in cancelled:
            return error(rid, "cancelled", "stopped")
        say({"v": V, "method": "progress", "params": {"id": rid, "frac": k / max(len(items), 1), "stage": "separating", "item": k}})
        if os.environ.get("TEST_SPLIT_FAIL"):
            out.append({"ok": False, "error": {"code": "failed", "message": "The test model could not separate this recording."}})
            continue
        try:
            out.append(split(item))
        except (OSError, wave.Error, KeyError) as ex:
            out.append({"ok": False, "error": {"code": "failed", "message": f"The test model could not read the recording ({ex})."}})
    reply(rid, {"secs": round(time.time() - t0, 3), "memory": {"live_mb": 600, "peak_mb": 700}, "items": out})


def main():
    threading.Thread(target=reader, daemon=True).start()
    while True:
        msg = inbox.get()
        if msg is None:
            return
        rid, method = msg.get("id"), msg.get("method")
        if method == "load":
            state["loaded"] = True
            reply(rid, {"load_s": 0.0, "memory": {"live_mb": 500, "peak_mb": 500}, "settings": {"level": LEVEL}})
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
