"""test.music: a protocol 1 worker serving music/1 with no model (standard library only).

Each item becomes a 220 Hz tone of exactly dur_s seconds at 22050 Hz mono. lowering: the prompt and the length
applied, lyrics (when given) dropped. TEST_MUSIC_FAIL=1 fails every item.
stdin is read on a thread, so describe and cancel are answered while a run is being made."""
import json
import math
import os
import queue
import struct
import sys
import threading
import time
import wave

V = 1
ID, OP = "test.music@1.0.0", "music/1"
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
            reply(msg["id"], {"protocols": [1], "plugin": ID, "variant": "cpu", "ops": [OP], "loaded": state["loaded"]})
        else:
            inbox.put(msg)
    inbox.put(None)


def path_of(uri):
    return uri[len("file://"):] if uri.startswith("file://") else uri


def tone(dest, secs, freq, rate=22050, level=0.3):
    n = int(secs * rate)
    amp = int(32767 * level)
    data = struct.pack(f"<{n}h", *(int(amp * math.sin(2 * math.pi * freq * i / rate)) for i in range(n)))
    with wave.open(dest, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data)
    return {"uri": dest, "sample_rate": rate, "channels": 1, "dur": n / rate}


def scaled(src, dest, level):
    """The 16-bit WAV at src written to dest at `level`; its audio description, or None when it is not 16-bit."""
    with wave.open(src, "rb") as w:
        ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        frames = w.readframes(n)
    if width != 2:
        return None
    count = len(frames) // 2
    data = struct.pack(f"<{count}h", *(int(s * level) for s in struct.unpack(f"<{count}h", frames)))
    with wave.open(dest, "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data)
    return {"uri": dest, "sample_rate": rate, "channels": ch, "dur": n / rate}


def make(item):
    audio = tone(path_of(item["out"]), float(item["dur_s"]), 220)
    return {"ok": True, "key": item.get("key"), "audio": audio,
            "lowering": {"applied": ["prompt", "dur_s"], "approximated": {}, "dropped": ["lyrics"] if item.get("lyrics") else [],
                         "native": {"freq": 220}}}

def run(rid, params):
    t0 = time.time()
    items = params.get("items") or []
    out = []
    for k, item in enumerate(items):
        if rid in cancelled:
            return error(rid, "cancelled", "stopped")
        say({"v": V, "method": "progress", "params": {"id": rid, "frac": k / max(len(items), 1), "stage": "composing", "item": k}})
        if os.environ.get("TEST_MUSIC_FAIL"):
            out.append({"ok": False, "error": {"code": "failed", "message": "The test model could not make this music."}})
            continue
        try:
            out.append(make(item))
        except (OSError, wave.Error, KeyError) as ex:
            out.append({"ok": False, "error": {"code": "failed", "message": f"The test model could not read the recording ({ex})."}})
    reply(rid, {"secs": round(time.time() - t0, 3), "memory": {"live_mb": 300, "peak_mb": 350}, "items": out})


def main():
    threading.Thread(target=reader, daemon=True).start()
    while True:
        msg = inbox.get()
        if msg is None:
            return
        rid, method = msg.get("id"), msg.get("method")
        if method == "load":
            state["loaded"] = True
            reply(rid, {"load_s": 0.0, "memory": {"live_mb": 300, "peak_mb": 300}, "settings": {"freq": 220}})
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
