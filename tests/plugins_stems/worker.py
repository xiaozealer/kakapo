"""A stand-in multi-stem separator for the tests: a protocol 1 worker serving separate/1 with no model (standard library
only). Every stem asked for is the input at its own level, written 16-bit with the input's rate, channels and exact frame
count. Its load settings report the stems its plugin.toml declares (as a model reporting its own sources would).

--mode changes what it answers, for the host's checks: ok, short (the second stem is 100 frames short), missing (the
last stem asked for is left out), extra (an undeclared stem is added), elsewhere (a stem's uri is the input file)."""
import json
import struct
import sys
import threading
import tomllib
import wave
from pathlib import Path

MODE = sys.argv[sys.argv.index("--mode") + 1] if "--mode" in sys.argv else "ok"
HERE = Path(__file__).resolve().parent
MANIFEST = tomllib.loads((HERE / "plugin.toml").read_text())
PLUGIN = MANIFEST["plugin"]["id"] + "@" + MANIFEST["plugin"]["version"]
DECLARED = MANIFEST["op"][0].get("stems") or []
lock = threading.Lock()


def say(obj):
    with lock:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()


def path_of(uri):
    return uri[len("file://"):] if uri.startswith("file://") else uri


def write(dest, ch, rate, data):
    with wave.open(dest, "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data)


def split(item):
    src = path_of(item["audio"])
    with wave.open(src, "rb") as w:
        ch, rate, n = w.getnchannels(), w.getframerate(), w.getnframes()
        samples = struct.unpack(f"<{n * ch}h", w.readframes(n))
    stems = {}
    asked = list(item["stems"])
    if MODE == "missing":
        asked = asked[:-1]
    for k, name in enumerate(asked):
        dest = path_of(item["out"][name])
        level = 1.0 / (k + 2)
        frames = n - 100 if MODE == "short" and k == 1 else n
        write(dest, ch, rate, struct.pack(f"<{frames * ch}h", *(int(s * level) for s in samples[:frames * ch])))
        stems[name] = {"uri": src if MODE == "elsewhere" and k == 0 else dest, "sample_rate": rate, "channels": ch, "dur": frames / rate}
    if MODE == "extra":
        dest = str(Path(path_of(item["out"][asked[0]])).with_name("kazoo.wav"))
        write(dest, ch, rate, b"\0\0" * n * ch)
        stems["kazoo"] = {"uri": dest, "sample_rate": rate, "channels": ch, "dur": n / rate}
    return {"ok": True, "key": item.get("key"), "stems": stems}


def main():
    for line in sys.stdin:
        msg = json.loads(line)
        rid, method = msg.get("id"), msg.get("method")
        if method == "describe":
            say({"v": 1, "id": rid, "result": {"protocols": [1], "plugin": PLUGIN, "variant": "cpu", "ops": ["separate/1"], "loaded": False}})
        elif method == "load":
            say({"v": 1, "id": rid, "result": {"load_s": 0.0, "memory": {"live_mb": 10, "peak_mb": 10}, "settings": {"stems": DECLARED}}})
        elif method == "run":
            items = (msg.get("params") or {}).get("items") or []
            say({"v": 1, "id": rid, "result": {"secs": 0.0, "items": [split(it) for it in items]}})
        elif method == "shutdown":
            say({"v": 1, "id": rid, "result": {}})
            return
        elif method == "cancel":
            continue
        elif rid is not None:
            say({"v": 1, "id": rid, "error": {"code": "unsupported", "message": f"no method {method!r}"}})


if __name__ == "__main__":
    main()
