"""A stand-in for a legacy (protocol 0) editing worker, as the retired edit/dots_worker.py spoke it: no model (standard library only).

It copies the source recording to the output and answers with the words the instruction asks for (tags removed,
<sub> and <ins> words kept, <del> words dropped). An instruction containing "slow" takes about 3 s in small steps (so it
can be stopped); one containing "fail" raises.
"""
import html
import json
import re
import shutil
import signal
import sys
import time

state = {"busy": False}


def say(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def on_sigint(signum, frame):
    if state["busy"]:
        raise KeyboardInterrupt


def target(ins):
    ins = re.sub(r'<sub targ="([^"]*)">.*?</sub>', r"\1", ins)
    ins = re.sub(r"<del>.*?</del>", "", ins)
    return html.unescape(re.sub(r"<[^>]+>", "", ins)).strip()


signal.signal(signal.SIGINT, on_sigint)
say({"progress": 0.0, "stage": "loading the editing model"})
say({"ready": True, "load_s": 0.0, "settings": {"model": "fake"}, "live_mb": 9000, "gpu_mb": 9500})
for line in sys.stdin:
    if not line.strip():
        continue
    try:
        r = json.loads(line)
        t0 = time.time()
        state["busy"] = True
        if "fail" in r["instruction"]:
            raise RuntimeError("the fake model failed")
        if "slow" in r["instruction"]:
            for k in range(30):
                time.sleep(0.1)
                say({"progress": k / 30, "stage": "editing"})
        shutil.copyfile(r["source"], r["out"])
        state["busy"] = False
        auto_off = r.get("use_xvector") == "auto" and not re.search(r"<(sub|ins|del|pitch|rate|pause)\b", r["instruction"])
        say({"ok": True, "dur": 1.0, "secs": round(time.time() - t0, 2), "target_text": target(r["instruction"]),
             "use_xvector": False if r.get("use_xvector") is False or auto_off else True, "live_mb": 9000, "gpu_mb": 9500, "echo": r})
    except KeyboardInterrupt:
        state["busy"] = False
        say({"ok": False, "cancelled": True})
    except Exception as ex:
        state["busy"] = False
        say({"ok": False, "error": f"{type(ex).__name__}: {ex}"})
