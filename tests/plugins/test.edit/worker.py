"""test.edit: a protocol 1 worker serving edit_speech/1 with no model (standard library only).

The output is the input at 0.8 of its level, the same length, rate and channels; `said` is the item's text with its
word edits made. The input must be 16-bit PCM WAV; anything else fails that item. TEST_EDIT_FAIL=1 fails every item; the last item it was given is written to
TEST_EDIT_SEEN when that is set.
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
ID, OP, LEVEL = "test.edit@1.0.0", "edit_speech/1", 0.8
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
    audio = scaled(path_of(item["audio"]), path_of(item["out"]), LEVEL)
    if audio is None:
        return {"ok": False, "error": {"code": "unsupported", "message": "This test model reads 16-bit recordings only."}}
    if os.environ.get("TEST_EDIT_SEEN"):
        with open(os.environ["TEST_EDIT_SEEN"], "w") as f:
            json.dump(item, f)
    said = item["text"]
    for e in sorted(item["edits"], key=lambda e: -e["start"]):  # the words the edits make it say (replace, insert, delete)
        if e["kind"] in ("replace", "insert", "delete"):
            said = said[:e["start"]] + e.get("text", "") + said[e["end"]:]
    return {"ok": True, "key": item.get("key"), "audio": audio, "said": said}


def run(rid, params):
    t0 = time.time()
    items = params.get("items") or []
    out = []
    for k, item in enumerate(items):
        if rid in cancelled:
            return error(rid, "cancelled", "stopped")
        say({"v": V, "method": "progress", "params": {"id": rid, "frac": k / max(len(items), 1), "stage": "editing", "item": k}})
        if os.environ.get("TEST_EDIT_FAIL"):
            out.append({"ok": False, "error": {"code": "failed", "message": "The test model could not edit this recording."}})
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
