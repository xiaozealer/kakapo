"""A stand-in for the IndexTTS worker that follows the same protocol without any model (standard library only).

The text of a request controls it: "slow..." takes about 3 s (in small steps, so it can be stopped), "fail..." raises.
FAKE_BASE_MB / FAKE_LEAK_MB: the live GPU memory it claims to hold after load, and how much more after every line.
FAKE_CONVERT: report a conversion step before it is ready, as the real worker does on the first start of a version.
A text starting with "oom" fails with an out-of-memory error in the first process that sees it (a marker file next to the
output remembers it) and succeeds after a restart.
"""
import json
import os
import signal
import sys
import time
import wave

state = {"busy": False, "mb": int(os.environ.get("FAKE_BASE_MB", "1000")), "pool": 500}
leak = int(os.environ.get("FAKE_LEAK_MB", "0"))


def say(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def on_sigint(signum, frame):
    if state["busy"]:
        raise KeyboardInterrupt


signal.signal(signal.SIGINT, on_sigint)
if os.environ.get("FAKE_CONVERT"):
    say({"progress": 0.0, "stage": "converting the model (first run only)"})
say({"progress": 0.0, "stage": "loading the model"})
say({"ready": True, "load_s": 0.0, "settings": {"version": os.environ.get("KAKAPO_INDEXTTS_VERSION", "2.5")}, "live_mb": state["mb"], "gpu_mb": state["mb"] + state["pool"]})
for line in sys.stdin:
    if not line.strip():
        continue
    try:
        r = json.loads(line)
        t0 = time.time()
        state["busy"] = True
        say({"progress": 0.0, "stage": "starting inference..."})
        if "lines" in r:  # several lines in one request
            if any(x["text"].startswith("fail") for x in r["lines"]):
                raise RuntimeError("model exploded")
            for x in r["lines"]:
                with wave.open(x["out"], "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(22050)
                    w.writeframes(b"\0\0" * 2205)
            if os.environ.get("FAKE_WORKER_LOG"):  # each line of the request, as a single request is logged
                with open(os.environ["FAKE_WORKER_LOG"], "a") as f:
                    for x in r["lines"]:
                        f.write(json.dumps({k: v for k, v in x.items() if k != "offset"} | {"offset": bool(x.get("offset"))}
                                           | ({"batch": r["batch"]} if "batch" in r else {}), ensure_ascii=False) + "\n")
            state["busy"] = False
            state["mb"] += leak
            say({"ok": True, "durs": [0.1] * len(r["lines"]), "dur": 0.1 * len(r["lines"]), "secs": round(time.time() - t0, 2), "live_mb": state["mb"], "gpu_mb": state["mb"] + state["pool"]})
            continue
        if r["text"].startswith("fail"):
            raise RuntimeError("model exploded")
        if r["text"].startswith("oom") and not os.path.exists(r["out"] + ".oom"):
            open(r["out"] + ".oom", "w").close()
            raise RuntimeError("[metal::malloc] Unable to allocate 8912896000 bytes for buffer.")
        for step in range(30 if r["text"].startswith("slow") else 1):
            say({"progress": 0.2 + 0.02 * step, "stage": "speech synthesis 1/1..."})
            time.sleep(0.1 if r["text"].startswith("slow") else 0.0)
        with wave.open(r["out"], "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(22050)
            w.writeframes(b"\0\0" * 2205)
        if os.environ.get("FAKE_WORKER_LOG"):  # a test reads back what the worker was asked
            with open(os.environ["FAKE_WORKER_LOG"], "a") as f:
                f.write(json.dumps({k: v for k, v in r.items() if k != "offset"} | {"offset": bool(r.get("offset"))}, ensure_ascii=False) + "\n")
        state["busy"] = False
        state["mb"] += leak
        say({"ok": True, "dur": 0.1, "secs": round(time.time() - t0, 2), "live_mb": state["mb"], "gpu_mb": state["mb"] + state["pool"]})
    except KeyboardInterrupt:
        state["busy"] = False
        say({"ok": False, "cancelled": True, "live_mb": state["mb"], "gpu_mb": state["mb"] + state["pool"]})
    except Exception as ex:
        state["busy"] = False
        say({"ok": False, "error": f"{type(ex).__name__}: {ex}", "live_mb": state["mb"], "gpu_mb": state["mb"] + state["pool"]})
