"""test.emotion: a protocol 1 worker serving emotion/1 with no model (standard library only).

Each clip (16-bit WAV) is scored from its peak level: "happy" is the peak over full scale, "neutral" the rest less a
small share for each of the other five moods, so a louder clip is heard as happier. A file that cannot be read fails
its item."""
import json
import struct
import sys
import time
import wave

V = 1
ID, OP = "test.emotion@1.0.0", "emotion/1"
LABELS = ["neutral", "happy", "sad", "angry", "fearful", "disgusted", "surprised"]
state = {"loaded": False}


def say(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def scores(path):
    with wave.open(path[len("file://"):] if path.startswith("file://") else path, "rb") as w:
        n, width = w.getnframes(), w.getsampwidth()
        frames = w.readframes(n)
    if width != 2 or not n:
        raise ValueError("not 16-bit audio")
    peak = max(abs(s) for s in struct.unpack(f"<{len(frames) // 2}h", frames)) / 32768.0
    happy = round(min(0.9, peak), 3)
    rest = round(0.02, 3)
    out = {m: rest for m in LABELS}
    out["happy"] = happy
    out["neutral"] = round(1.0 - happy - 5 * rest, 3)
    return out


def main():
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        rid, method = msg.get("id"), msg.get("method")
        if method == "describe":
            say({"v": V, "id": rid, "result": {"protocols": [1], "plugin": ID, "variant": "cpu", "ops": [OP], "loaded": state["loaded"]}})
        elif method == "load":
            state["loaded"] = True
            say({"v": V, "id": rid, "result": {"load_s": 0.0, "memory": {"live_mb": 100, "peak_mb": 100}, "settings": {}}})
        elif method == "run":
            t0, out = time.time(), []
            for item in (msg.get("params") or {}).get("items") or []:
                try:
                    out.append({"ok": True, "key": item.get("key"), "scores": scores(item["audio"])})
                except (OSError, KeyError, ValueError, wave.Error, EOFError) as ex:
                    out.append({"ok": False, "key": item.get("key"), "error": {"code": "failed", "message": f"The test model could not read the clip ({ex})."}})
            say({"v": V, "id": rid, "result": {"secs": round(time.time() - t0, 3), "memory": {"live_mb": 100, "peak_mb": 100}, "items": out}})
        elif method == "shutdown":
            say({"v": V, "id": rid, "result": {}})
            return
        elif rid is not None:
            say({"v": V, "id": rid, "error": {"code": "unsupported", "message": f"This worker has no method {method!r}."}})


if __name__ == "__main__":
    main()
