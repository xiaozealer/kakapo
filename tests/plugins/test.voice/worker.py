"""test.voice: a protocol 1 worker serving convert_voice/1 with no model (standard library only).

The output is the input at 0.7 of its level (the "other voice"), the same length, rate and channels; the voice's
references are only checked to exist. lowering: the voice applied, a pitch shift other than 0 dropped.
The input must be 16-bit PCM WAV. TEST_VOICE_FAIL=1 fails every item.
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
ID, OP, LEVEL = "test.voice@1.0.0", "convert_voice/1", 0.7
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
    refs = (item.get("voice") or {}).get("refs") or []
    if not refs or not all(os.path.isfile(path_of(r.get("audio") or "")) for r in refs):
        return {"ok": False, "error": {"code": "invalid", "message": "The voice to convert to has no recording."}}
    audio = scaled(path_of(item["audio"]), path_of(item["out"]), LEVEL)
    if audio is None:
        return {"ok": False, "error": {"code": "unsupported", "message": "This test model reads 16-bit recordings only."}}
    shift = item.get("pitch_shift") or 0
    return {"ok": True, "key": item.get("key"), "audio": audio,
            "lowering": {"applied": ["voice"], "approximated": {}, "dropped": ["pitch_shift"] if shift else [],
                         "native": {"level": LEVEL, "refs": len(refs)}}}

def run(rid, params):
    t0 = time.time()
    items = params.get("items") or []
    out = []
    for k, item in enumerate(items):
        if rid in cancelled:
            return error(rid, "cancelled", "stopped")
        say({"v": V, "method": "progress", "params": {"id": rid, "frac": k / max(len(items), 1), "stage": "converting", "item": k}})
        if os.environ.get("TEST_VOICE_FAIL"):
            out.append({"ok": False, "error": {"code": "failed", "message": "The test model could not change this voice."}})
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
            reply(rid, {"load_s": 0.0, "memory": {"live_mb": 300, "peak_mb": 300}, "settings": {"level": LEVEL}})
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
