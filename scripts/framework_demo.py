#!/usr/bin/env python3
"""See the plugin framework work without any model: the studio on a throwaway workspace, with stand-in plugins.

    .venv/bin/python scripts/framework_demo.py [--port 8791] [--keep DIR]

It makes a temporary workspace (or uses DIR), installs the stand-in plugins from tests/plugins/ into it (each answers
its operation with tones and marked-up text, in well under a second), puts a small project of three clips in it, and
serves the studio on http://127.0.0.1:<port>/ . Open Projects > "Interview clean-up", select the first clip, and try
Improve > Dub into Another Language… .

It also puts in one small book, "The Selfish Giant (demo)", whose first chapter has four lines: three with stand-in
audio (tones) and one not made yet, and a music bed on the chapter's own Music track. Open the book's chapter and press
"Timeline" under the lines to see the chapter in time.

Nothing of yours is read or written: not your workspace, not your models. No model is loaded and nothing is
downloaded; the Models sheet opens because this workspace has none (close it, and do not press Download there, which
would fetch into the throwaway workspace). The speech plugins' models are the tests' stand-ins, so the audiobook screens
make tones too."""
import argparse
import io
import json
import math
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
import wave
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def tone(freq, secs, rate=44100, amp=0.3) -> bytes:
    buf = io.BytesIO()
    n = int(secs * rate)
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(32767 * amp * math.sin(2 * math.pi * freq * i / rate) * min(1, i / 2000, (n - i) / 2000)))
                               for i in range(n)))
    return buf.getvalue()


def install_stand_ins(ws: Path):
    """The tests' stand-in plugins, each with an 'environment' that is this interpreter (they need nothing else)."""
    from kakapo.runtime.setup import DONE

    for folder in sorted((REPO / "tests" / "plugins").iterdir()):
        if not (folder / "plugin.toml").is_file():
            continue
        dest = ws / "work" / "plugins" / folder.name
        shutil.rmtree(dest, ignore_errors=True)
        shutil.copytree(folder, dest)
        env = ws / "work" / "envs" / f"{folder.name}-cpu" / "bin"
        env.mkdir(parents=True, exist_ok=True)
        py = env / "python"
        if py.is_symlink() or py.exists():
            py.unlink()
        py.symlink_to(sys.executable)
        (env.parent / DONE).touch()  # the mark a finished set-up leaves, so the Models sheet shows them as ready


DEMO_BOOK = "0de0b00c0de0"  # the demo book's id (12 hex digits, as a book's id is)
DEMO_LINES = [  # (label, voice, text, tone in Hz or None for a line not made yet, seconds)
    ("NARRATOR", "Narrator", "Every afternoon, as they were coming from school, the children used to go and play in the Giant's garden.", 196, 3.2),
    ("Giant", "Giant", "What are you doing here?", 147, 1.4),
    ("NARRATOR", "Narrator", "He cried in a very gruff voice, and the children ran away.", None, 0),
    ("Giant", "Giant", "My own garden is my own garden.", 147, 1.8),
]


def seed_book(ws: Path):
    """A book of one chapter written straight into the throwaway workspace (as a split and partly generated chapter is
    kept: book.json, the chapter's text, its lines and the audio of three of them)."""
    book = ws / "studio" / "books" / DEMO_BOOK
    if (book / "book.json").exists():
        return
    (book / "text").mkdir(parents=True, exist_ok=True)
    (book / "state").mkdir(parents=True, exist_ok=True)
    cache = ws / "studio" / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    text = " ".join(x[2] for x in DEMO_LINES)
    (book / "text" / "1.txt").write_text(text, encoding="utf-8")
    meta = {"id": DEMO_BOOK, "title": "The Selfish Giant (demo)", "author": "Oscar Wilde", "format": "txt", "lang": "en", "file": "demo.txt",
            "sha256": "0" * 64, "added": time.time(), "traditional": False, "simplify": False, "cover": None, "characters": {"Giant": "Giant"},
            "chapters": [{"n": 1, "title": "The Garden", "chars": len(text), "kind": "body", "include": True}]}
    (book / "book.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    lines, results = [], {}
    for i, (label, voice, words, freq, secs) in enumerate(DEMO_LINES, 1):
        key = f"demo{i:012d}"
        req = {"text": words, "voice": voice, "ref_id": None, "mood": "auto", "volume": 0.0, "gain_db": 0.0, "take": 0}
        lines.append({"label": label, "voice": voice, "text": words, "mood": "auto", "req": req, "key": key})
        if freq:
            rel = f"studio/cache/demo_line{i}.wav"
            (ws / rel).write_bytes(tone(freq, secs, amp=0.25))
            results[key] = {"path": rel, "dur": secs, "secs": 0.1, "ref_id": f"demo-{voice.lower()}", "ref_mood": "neutral"}  # as a made line is kept: the page names its clip
    state = {"lines": lines, "results": results, "failures": {}, "checks": {}, "split": None}
    (book / "state" / "1.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def seed(base: str):
    def call(method, path, body=None, raw=None, ctype="application/json"):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": ctype} if data else {})
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read())

    def upload(pid, name, data, start=None, track=None):
        b = uuid.uuid4().hex
        parts = []
        if track is not None:
            parts.append(f'--{b}\r\nContent-Disposition: form-data; name="track"\r\n\r\n{track}\r\n'.encode())
        if start is not None:
            parts.append(f'--{b}\r\nContent-Disposition: form-data; name="start_s"\r\n\r\n{start}\r\n'.encode())
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\nContent-Type: audio/wav\r\n\r\n'.encode() + data + b"\r\n")
        parts.append(f"--{b}--\r\n".encode())
        return call("POST", f"/api/projects/{pid}/import", raw=b"".join(parts), ctype=f"multipart/form-data; boundary={b}")

    for _ in range(100):  # the server is starting on another thread
        try:
            projects = call("GET", "/api/projects")
            break
        except OSError:
            time.sleep(0.1)
    else:
        return
    if not projects:
        pid = call("POST", "/api/projects", {"name": "Interview clean-up"})["id"]
        upload(pid, "interview.wav", tone(220, 6.0))
        upload(pid, "music bed.wav", tone(330, 9.0, amp=0.15))
        upload(pid, "door.wav", tone(660, 1.2), start=4.0)
    extras = call("POST", f"/api/books/{DEMO_BOOK}/chapters/1/extras", {"music": "Music", "sounds": "Sounds"})  # the chapter's own tracks
    if extras.get("made"):
        upload(extras["id"], "music bed.wav", tone(262, 8.0, amp=0.08), start=0.5, track=extras["tracks"][0]["id"])
    print(f"\n  The studio, with stand-in models only:  {base}/\n  Projects > Interview clean-up > select a clip > Improve\n"
          f"  Books > The Selfish Giant (demo) > The Garden > Timeline (under the lines)\n", flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--keep", metavar="DIR", help="use this folder as the workspace and keep it (default: a temporary one, deleted at exit)")
    args = ap.parse_args(argv)
    ws = Path(args.keep).expanduser().resolve() if args.keep else Path(tempfile.mkdtemp(prefix="kakapo-demo-"))
    for sub in ("work", "studio"):
        (ws / sub).mkdir(parents=True, exist_ok=True)
    os.environ["KAKAPO_WORKSPACE"] = str(ws)  # before anything of kakapo is imported
    os.environ["KAKAPO_MODELS"] = str(ws / "work" / "models")
    os.chdir(ws)
    sys.path[:0] = [str(REPO / "src"), str(REPO)]
    install_stand_ins(ws)
    seed_book(ws)

    import uvicorn

    from kakapo.studio import server
    from kakapo.tts.engine import SpeechEngine
    from tests.plugins_speech.host import attach

    engine = SpeechEngine(idle_unload_s=0, start=False, version="2.0")
    attach(engine, ws / "work" / "speech-stand-ins")  # the bundled speech plugins, their models replaced by the tests' stand-ins
    app = server.create_app(engine)  # not `kakapo studio`: that also gathers models into the workspace
    threading.Thread(target=seed, args=(f"http://127.0.0.1:{args.port}",), daemon=True).start()
    try:
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    finally:
        if not args.keep:
            shutil.rmtree(ws, ignore_errors=True)


if __name__ == "__main__":
    main()
