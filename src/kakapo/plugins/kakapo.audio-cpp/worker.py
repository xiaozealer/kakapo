"""The worker of the audio.cpp runtime (docs/design/RUNTIMES.md): the models audio.cpp runs from their GGUF files, by
its own program (audiocpp_server, this runtime's download), on the GPU of a Mac (Metal), an NVIDIA GPU (Vulkan) or
the CPU.

Started for one model, with `--model <the model's folder>`: its model.json says which family it is, what it does
(`contract`) and where in its download the program finds it (`path`); families.toml, beside this file, says what the
family takes. At load the worker starts the program's server for that model alone, on a socket in a folder of its own
(nothing listens on the network; Windows, where the program has no such sockets, uses a free port only this computer
reaches), through a small supervisor that stops it when the worker goes, however it goes.
An item normally sends one request to /v1/tasks/run. Long conversions can fall back to overlapping windows.
Cancellation stops the server, which starts again for the next item.

- speak/1: the text; the voice clip (and its words, for a family that takes them) for a family that clones, else one
  of its own voices; the language when the family takes one.
- convert_voice/1: a source performance and one target voice. Preserve the source clock, including for a
  vocoder that rounds its output up to the next frame. A singing speech route takes lyrics as text.
- transcribe/1: the recording (16 kHz, one channel: the program does not resample); words and segments with their times when the family gives them.
- music/1, sfx/1: the description; the length (duration_sec); the lyrics to a family that sings. A family with no
  length to ask (YuE2) takes the description in an option of its own (`prompt_as`), the lyrics always ("" for none:
  it would sing the text otherwise), and what it makes is cut or padded to the length asked.
A package whose parts audio.cpp tells apart by their names (AuK, YuE2, LFM2.5-Audio, MiniMax Music 3) is given as its
folder, each part named by a session option (model.json `session`).
"""
import base64
import http.client
import io
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from _vs_worker import Worker, WorkerError, read_toml, report_units


def model_folder(argv) -> Path:
    """The folder of the model this worker runs: the one after --model (the studio starts it so)."""
    if "--model" in argv[:-1]:
        return Path(argv[argv.index("--model") + 1])
    raise SystemExit("audio.cpp runs a model of its own: start it with --model <the model's folder>.")


FACTS = json.loads((model_folder(sys.argv) / "model.json").read_text(encoding="utf-8"))
CONTRACT = FACTS.get("contract") or "speak/1"
KIND = CONTRACT.split("/")[0]
FAMILY = FACTS["family"]
ROW = read_toml(Path(__file__).parent / "families.toml").get(KIND, {}).get(FAMILY)
HEARS_AT = 16000  # the rate a recording to transcribe is sent at
STARTED_S = 180  # how long the server may take to answer /health (the Metal library alone loads in about 8 s)
# Bound raw feature extraction even when a runtime internally windows synthesis.
# This is Studio's full-request budget, not a model's claimed duration limit.
WHOLE_SONG_S = 300
WINDOW_S = 22
SILENT_SOURCE = "The selected vocal is nearly silent. Choose a section with audible singing or speech."
# runs the server as its child, and stops it when the worker's end of the pipe closes (the worker exited or was killed)
SUPERVISE = """
import os, subprocess, sys, threading
p = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL)
def stop_on_eof():
    sys.stdin.buffer.read()
    # The server can defer SIGTERM until a whole inference finishes. Escalate
    # inside the supervisor so even an abrupt worker exit leaves no GPU task.
    p.terminate()
    try:
        p.wait(timeout=0.5)
    except subprocess.TimeoutExpired:
        p.kill()
threading.Thread(target=stop_on_eof, daemon=True).start()
os._exit(p.wait())  # not sys.exit: the thread reading stdin would hold its lock as Python finalizes
"""


class Unix(http.client.HTTPConnection):
    """HTTP over the server's Unix socket."""

    def __init__(self, sock_path, timeout=None):
        super().__init__("localhost", timeout=timeout)
        self.sock_path = sock_path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        if self.timeout is not None:
            self.sock.settimeout(self.timeout)
        self.sock.connect(self.sock_path)


class AudioCpp(Worker):
    proc = None
    spec = None  # the family's spec in the runtime's download (family_spec)
    chosen = {}  # this run's settings (settings())

    def load(self, weights, cache, tmp, options, progress):
        if ROW is None:
            raise WorkerError("failed", f"audio.cpp {KIND} has no family {FAMILY!r} here.")
        self.program = Path(self.weights_dir("program")) / "audio.cpp" / ("audiocpp_server.exe" if os.name == "nt" else "audiocpp_server")
        if not os.access(self.program, os.X_OK):
            raise WorkerError("failed", "audio.cpp's program is not in its download: set the model up again under Models.")
        root = Path(self.weights_dir("main"))
        self.model = root / FACTS["path"] if FACTS.get("path") else root
        if not self.model.exists():
            raise WorkerError("failed", f"The model's file ({FACTS.get('path')}) is not in its download: set it up again under Models.")
        self.tmp = Path(tmp) if tmp else Path(tempfile.mkdtemp(prefix="vs-acpp-"))
        self.spec = family_spec(Path(self.weights_dir("program")))
        progress(0.05, "loading")
        self.start(progress)
        return {"family": FAMILY, "device": backend(self.variant), "program": str(self.program), "model": str(self.model)}

    # ----- the server

    def start(self, progress=None):
        """Start the server for the model and wait until it answers. Its socket is in a new folder (a short path: a
        Unix socket's path has a limit of about 100 bytes)."""
        self.stop()
        self.here = Path(tempfile.mkdtemp(prefix="vs-acpp-", dir="/tmp" if os.path.isdir("/tmp") else None))
        if os.name == "nt":
            with socket.socket() as free:
                free.bind(("127.0.0.1", 0))
                self.port = free.getsockname()[1]
            listen = ["--host", "127.0.0.1", "--port", str(self.port)]
        else:
            self.sock = str(self.here / "s")
            listen = ["--host", f"unix:{self.sock}"]
        self.log = self.tmp / "audiocpp_server.log"
        cmd = [str(self.program), *listen, "--backend", backend(self.variant), "--no-ui",
               "--model", str(self.model), "--family", ROW.get("family") or FAMILY, "--task", ROW["task"], "--model-id", "m", "--log"]
        for k, v in (FACTS.get("session") or {}).items():  # the parts of its package, as audio.cpp names them (yue2.vae_gguf=...)
            cmd += ["--session-option", f"{k}={v}"]
        with open(self.log, "ab") as out:
            self.proc = subprocess.Popen([sys.executable, "-c", SUPERVISE, *cmd], stdin=subprocess.PIPE, stdout=out,
                                         stderr=subprocess.STDOUT, cwd=self.here, env={**os.environ, **espeak(self.here)})
        t0 = time.monotonic()
        while time.monotonic() - t0 < STARTED_S:
            if self.proc.poll() is not None:
                raise WorkerError("failed", "audio.cpp's server stopped as it started: " + self.tail())
            try:
                if self.call("GET", "/health", timeout=2)[0] == 200:
                    return
            except OSError:
                pass
            if progress:
                progress(None, "loading")
            time.sleep(0.25)
        self.stop()
        raise WorkerError("failed", "audio.cpp's server did not answer in time: " + self.tail())

    def stop(self):
        if self.proc is not None:
            try:
                self.proc.stdin.close()  # the supervisor stops the server
                self.proc.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()
                self.proc.wait()
            self.proc = None
        if getattr(self, "here", None):
            shutil.rmtree(self.here, ignore_errors=True)

    def tail(self) -> str:
        try:
            lines = [x for x in self.log.read_text(errors="replace").splitlines() if x.strip()]
        except OSError:
            return "no log"
        return " | ".join(lines[-3:])[-400:] or "no log"

    def call(self, method, route, body=None, timeout=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout) if os.name == "nt" else Unix(self.sock, timeout=timeout)
        try:
            c.request(method, route, body=None if body is None else json.dumps(body).encode(),
                      headers={"Content-Type": "application/json"} if body is not None else {})
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def run(self, request, progress):
        """POST /v1/tasks/run in a thread, the item's progress (and a cancel) checked while it works: a cancel stops
        the server (it cannot be told to stop one request), started again for the next item."""
        got = {}

        def go():
            try:
                got["answer"] = self.call("POST", "/v1/tasks/run", {"model": "m", "request": request})
            except Exception as e:  # noqa: BLE001 - said below, in one sentence
                got["error"] = e

        try:
            if self.proc is None or self.proc.poll() is not None:
                self.start(progress)
            progress()  # cancellation during startup must not submit an inference
            t = threading.Thread(target=go, daemon=True)
            t.start()
            while t.is_alive():
                progress()  # raises Cancelled when the run was cancelled
                t.join(0.25)
        except BaseException:
            self.stop()
            raise
        if "error" in got:
            raise WorkerError("failed", f"audio.cpp could not be reached ({got['error']}): " + self.tail())
        status, body = got["answer"]
        try:
            answer = json.loads(body.decode("utf-8"))
        except ValueError:
            answer = {}
        if status != 200:
            err = answer.get("error") if isinstance(answer, dict) else None
            msg = (err.get("message") if isinstance(err, dict) else err) or body[:300].decode("utf-8", "replace")
            raise WorkerError("invalid" if status == 400 else "failed", f"audio.cpp: {msg}")
        return answer.get("result", answer)

    # ----- the operations

    def run_item(self, op, item, options, progress):
        self.chosen = self.settings(options)
        if op == "convert_voice/1":
            return self.convert(item, progress)
        if op.startswith("transcribe"):
            return self.transcribe(item, progress)
        if op.startswith(("music", "sfx")):
            return self.generate(op, item, progress)
        return self.speak(item, options, progress)

    def options(self, **kw) -> dict:
        """The request options the family takes, of those given (an option it does not take is refused)."""
        takes = set(ROW.get("options") or [])
        return {k: v for k, v in kw.items() if k in takes and v is not None}

    def request_fields(self):
        fields = ((self.spec or {}).get("options") or {}).get("request")
        return {o["name"]: o for o in fields or [] if isinstance(o, dict) and isinstance(o.get("name"), str)}

    def settings(self, options) -> dict:
        """The model's settings the studio chose for this run (validated there against the same spec,
        runtime/runtime_settings.py): only scalars its request takes, in their range. They go under what the item owns
        (the route, the pitch shift, the item's own seed), which is set after them."""
        takes = self.request_fields()
        owned = {"route", ROW.get("pitch_as"), ROW.get("prompt_as")}
        out = {}
        for k, v in (options or {}).items():
            o = takes.get(k)
            if o is None or k in owned:
                continue  # not a request setting (a speak voice, say): the operation reads it itself
            kind = o.get("type")
            if kind not in ("bool", "int", "float"):
                continue  # never a path, text or route from a run's settings
            ok = (type(v) is bool if kind == "bool" else type(v) is int if kind == "int"
                  else type(v) in (int, float) and math.isfinite(v) if kind == "float" else False)
            if not ok or (kind != "bool" and not (o.get("min", -math.inf) <= v <= o.get("max", math.inf))):
                raise WorkerError("invalid", f"Invalid value for {k}. Check the model's allowed values.")
            out[k] = float(v) if kind == "float" else v
        return out

    def reference(self, refs):
        if not refs:
            raise WorkerError("invalid", "Choose a recording of the target voice.")
        if len(refs) != 1:
            raise WorkerError("invalid", "Choose just one recording of the target voice.")
        path = self.input_path(refs[0], "audio")
        return {"type": "path", "path": str(Path(path).resolve())}

    @staticmethod
    def activity(x, hop):
        """Return active 20 ms windows, or None for a rest. This is a level check, not a pitch detector."""
        import numpy as np

        # Separated rests can contain isolated low-level clicks. Keep a single window
        # above -60 dBFS or adjacent quiet ones above -80 dBFS. Count a partial last
        # window as padded with silence so a single trailing sample cannot dominate.
        power = np.add.reduceat(np.mean(x * x, axis=1), np.arange(0, len(x), hop)) / hop
        active = power > 1e-8
        if power.max() > 1e-6 or np.any(active[:-1] & active[1:]):
            return active
        return None

    def convert(self, item, progress):
        import soundfile as sf

        src = Path(self.input_path(item)).resolve()
        info = sf.info(src)
        if info.frames <= 0:
            raise WorkerError("invalid", "Choose a nonempty source vocal.")
        refs = (item.get("voice") or {}).get("refs") or []
        req = {"audio": str(src), "voice_ref": self.reference(refs)}
        # Studio resolves a single transposition before slicing or previewing a song.
        # An old saved auto-align switch must never transpose the individual windows again.
        opts = {**self.chosen, **self.options(use_pitch_shift=False, auto_pitch_shift=False, auto_f0_adjust=False),
                **self.options(route=ROW.get("route") or None)}
        shift = float(item.get("pitch_shift") or 0)
        pitch = ROW.get("pitch_as")
        applied = ["voice.refs"]
        if shift:
            if not pitch:
                raise WorkerError("unsupported", "This model cannot change pitch. Choose Preserve original key.")
            if not math.isfinite(shift) or (ROW.get("pitch_integer") and not shift.is_integer()):
                raise WorkerError("invalid", "Choose a finite pitch shift in the increments this model supports.")
            if shift < ROW.get("pitch_min", -math.inf) or shift > ROW.get("pitch_max", math.inf):
                raise WorkerError("invalid", "The pitch shift is outside this model's supported range.")
            opts[pitch] = int(shift) if ROW.get("pitch_integer") else shift
            if pitch == "source_shift_steps":
                opts.update(self.options(use_pitch_shift=True))  # enable the fixed, non-zero source shift
            applied.append("pitch_shift")
        if opts:
            req["options"] = opts
        progress(0.1, "converting")
        long = info.duration > WINDOW_S
        fallback = long and not self.whole_request(info.duration)
        retries = []
        if not fallback:
            x = sf.read(src, dtype="float32", always_2d=True)[0]
            hop = max(1, round(.02 * info.samplerate))
            active = self.activity(x, hop)
            if active is None:
                raise WorkerError("invalid", SILENT_SOURCE)
            native = self.window_options() if long else {}
            try:
                got = self.run({**req, "options": {**opts, **native}} if native else req, progress)
                progress()
                if long:
                    y, rate = self.decode(got, source=info, clock=x)
            except WorkerError as exc:
                if not long or not self.capacity_error(exc):
                    raise
                progress()  # respect cancellation before a more expensive retry
                fallback = True
            else:
                if long:
                    self.check_level(x, y)
                    retries = self.recover_phrases(req, x, info.samplerate, y, rate, progress)
                    self.gate(y, active, hop, info.samplerate, rate)
                    self.check_level(x, y)
                    audio = self.write_audio(item, y[:, 0] if y.shape[1] == 1 else y, rate, subtype="FLOAT")
                else:
                    audio = self.write(item, got, source=info, samples=x)
                opts.update(native)
        if fallback:
            audio = self.convert_long(item, req, info, progress)
        lowering = {"applied": applied, "approximated": {}, "dropped": [], "native": opts,
                    "processing": "studio_windows" if fallback else "single_request"}
        if retries:
            lowering.update(processing="whole_with_retries", phrase_retries=retries)
        return {"audio": audio, "lowering": lowering, "flags": []}

    def window_options(self):
        """Let a runtime with explicit source window controls split and crossfade internally."""
        key = "audio_chunk_duration_sec"
        field = self.request_fields().get(key, {})
        if field.get("type") not in ("int", "float"):
            return {}
        lo, hi = field.get("min", 0), field.get("max", WINDOW_S)
        if not all(type(v) in (float, int) and math.isfinite(v) for v in (lo, hi)):
            return {}
        size = min(WINDOW_S, math.floor(hi))
        return {key: size} if size > 1 and size >= lo else {}

    def whole_request(self, seconds):
        # Try one bounded request for an installed offline SVC runtime. Old
        # catalogs without a current spec keep the proven streaming fallback.
        spec = self.spec or {}
        if seconds > WHOLE_SONG_S:
            return False
        return bool(self.window_options()) or (
            ROW.get("task") == "svc" and "svc" in (spec.get("tasks") or []) and "offline" in (spec.get("modes") or [])
        )

    @staticmethod
    def capacity_error(exc):
        if exc.code not in ("out_of_memory", "invalid", "failed"):
            return False
        return exc.code == "out_of_memory" or bool(re.search(
            r"out of memory|(?:exceeds?|exceeded|too (?:long|large) for) (?:the )?context (window|length|limit)|"
            r"(?:source|input|audio|sequence) (?:is )?too long|"
            r"exceeds? (?:the )?(?:maximum|max) (?:length|duration)|does not match the source duration",
            exc.message, re.I))

    @staticmethod
    def gate(y, active, hop, sr, rate):
        """Apply the same rest mask to native and Studio-managed windows."""
        import numpy as np

        mask = np.convolve(active.astype(float), np.ones(7), "same").clip(0, 1)
        # Bound scratch space even for a whole song.
        for lo in range(0, len(y), rate * 10):
            block = y[lo:lo + rate * 10]
            gain = np.interp((lo + np.arange(len(block))) * sr / (rate * hop), np.arange(len(mask)) + .5, mask)
            block *= gain if y.ndim == 1 else gain[:, None]

    def convert_long(self, item, req, info, progress):
        """Bound context on all long SVC requests. Use one clock for cuts, overlaps and output length."""
        import numpy as np
        import soundfile as sf

        sr = info.samplerate
        want = int(FACTS.get("sample_rate") or sr)
        total = info.frames
        hop = max(1, round(.02 * sr))
        overlap = 5 * hop
        cuts = [0]
        with sf.SoundFile(req["audio"]) as src:
            # Keep whole phrases when possible. Bias ties (including silence) toward the longer span.
            while total - cuts[-1] > WINDOW_S * sr:
                progress()
                start = cuts[-1] + 15 * sr
                src.seek(start)
                probe = src.read(300 * hop, dtype="float32", always_2d=True)
                energy = np.mean(probe.reshape(300, -1) ** 2, axis=1)
                smoothed = np.convolve(energy, np.ones(11), "valid")
                cuts.append(start + (len(smoothed) + 4 - int(smoothed[::-1].argmin())) * hop)
            cuts.append(total)
            count = len(cuts) - 1
            converted = False
            out = np.zeros(round(total * want / sr), np.float32)
            report_units(progress, 0, count, "chunks", "converting")
            with tempfile.TemporaryDirectory(dir=self.tmp) as tmp:
                path = str(Path(tmp) / "vocal.wav")
                for i, (left, right) in enumerate(zip(cuts, cuts[1:])):
                    start, end = max(0, left - overlap), min(total, right + overlap)
                    lo, hi = round(start * want / sr), round(end * want / sr)
                    src.seek(start)
                    x = src.read(end - start, dtype="float32", always_2d=True)
                    active = self.activity(x, hop)
                    if active is not None:
                        sf.write(path, x, sr, subtype="FLOAT")
                        got = self.run({**req, "audio": path}, progress)
                        y, rate = self.decode(got, source=sf.info(path), target_rate=want)
                        y = y.mean(axis=1)
                        if len(y) < hi - lo:
                            y = np.pad(y, (0, hi - lo - len(y)))
                        y = y[:hi - lo]
                        # Don't synthesize noise across silent intros or instrumental breaks.
                        self.gate(y, active, hop, sr, want)
                        self.check_level(x, y)
                        converted = True
                    else:
                        y = np.zeros(hi - lo, np.float32)
                    if i:
                        n = round((left + overlap) * want / sr) - lo
                        ramp = np.linspace(0, 1, n, dtype=np.float32)
                        y[:n] = out[lo:lo + n] * (1 - ramp) + y[:n] * ramp
                    out[lo:hi] = y
                    report_units(progress, i + 1, count, "chunks", "converting")
        if not converted:
            raise WorkerError("invalid", SILENT_SOURCE)
        # Keep transient headroom until Studio has matched the converted performance.
        return self.write_audio(item, out, want, subtype="FLOAT")

    @staticmethod
    def check_level(x, y):
        import numpy as np

        # A vocal with ordinary level should never come back as just low-level background noise.
        power = np.mean(x ** 2)
        if power > 1e-4 and np.mean(y ** 2) < min(1e-4, power * .004):
            raise WorkerError("failed", "The converted vocal is nearly silent. Try another reference or conversion model.")

    def speak(self, item, options, progress):
        text = (item.get("text") or "").strip()
        if not text:
            raise WorkerError("invalid", "There is no text to speak.")
        req, applied, dropped, native = {"text": text}, [], [], {}
        refs = (item.get("voice") or {}).get("refs") or []
        if ROW.get("sings") or (refs and ROW.get("clone")):
            req["voice_ref"] = self.reference(refs)
            if ROW.get("ref_text") and (refs[0].get("text") or "").strip():
                req["reference_text"] = refs[0]["text"].strip()
        else:
            if refs:
                dropped.append("voice.refs")
            voice = (item.get("voice") or {}).get("preset") or (options or {}).get("voice") or own_voice(item.get("lang"))
            if voice and ROW.get("voices"):
                req["voice_id"] = native["voice"] = voice
        lang = language(item.get("lang"))
        if lang and not (ROW.get("voice_langs") and "voice_id" in req):  # a voice's own language comes with it (Kokoro's)
            req["language"] = native["language"] = lang
        words = ((item.get("direction") or {}).get("style_text") or "").strip()
        opts = {**self.chosen, **self.options(seed=int(item.get("seed") or 0), instruct=words or None, route=ROW.get("route") or None)}
        if "route" in opts:
            native["route"] = opts["route"]
        if "instruct" in opts:
            applied.append("style_text")
        if opts:
            req["options"] = opts
        progress(0.1, "generating")
        got = self.run(req, progress)
        return {"audio": self.write(item, got), "lowering": {"applied": applied, "approximated": {}, "dropped": dropped, "native": native},
                "flags": []}

    def generate(self, op, item, progress):
        prompt = (item.get("prompt") or "").strip()
        if not prompt:
            raise WorkerError("invalid", "There is no description.")
        dur = float(item.get("dur_s") or 10.0)
        lyrics = (item.get("lyrics") or "").strip() if op.startswith("music") else ""
        sung = bool(lyrics) and bool(ROW.get("lyrics"))
        want = dur
        dur = min(max(dur, float(ROW.get("least_s") or 0.5)), float(ROW.get("most_s") or 30))
        own = ROW.get("prompt_as")  # a family that takes the description in an option of its own (YuE2's style), and the text as lyrics
        req = {"text": prompt, "options": {**self.chosen, **self.options(
            duration_sec=dur, seed=int(item.get("seed") or 0), route=ROW.get("route") or None, lyrics=lyrics if sung else "" if own else None,
            language=language(written_in(lyrics) or item.get("lang")) if sung else None)}}
        if own:
            req["options"][own] = prompt
        progress(0.1, "generating")
        got = self.run(req, progress)
        audio = self.write(item, got, dur)
        return {"audio": audio, "flags": ["shortened"] if dur < want else [],
                "lowering": {"applied": ["prompt", "dur_s"] + (["lyrics"] if sung else []), "approximated": {"dur_s": dur} if dur != want else {},
                             "dropped": ["lyrics"] if lyrics and not sung else [], "native": {}}}

    def transcribe(self, item, progress):
        import soundfile as sf

        y, _ = self.read_audio(item, sr=HEARS_AT)  # the program does not resample what it is given: 16 kHz mono, as ASR models hear
        src = str(self.tmp / f"heard-{os.getpid()}.wav")
        sf.write(src, y, HEARS_AT, subtype="PCM_16")
        req = {"audio": src}
        if language(item.get("lang")):
            req["language"] = language(item["lang"])
        if self.chosen:
            req["options"] = dict(self.chosen)
        progress(0.1, "listening")
        try:
            got = self.run(req, progress)
        finally:
            Path(src).unlink(missing_ok=True)
        text = (got.get("text") or "").strip()
        rate = int(got.get("sample_rate") or HEARS_AT)
        words = [{"start": round(w["start_sample"] / rate, 3), "end": round(w["end_sample"] / rate, 3), "text": str(w.get("word", "")).strip()}
                 for w in got.get("words") or [] if "start_sample" in w and str(w.get("word", "")).strip()]
        segs = [{"start": round(s["start_sample"] / rate, 3), "end": round(s["end_sample"] / rate, 3), "text": (s.get("text") or "").strip(), "words": []}
                for s in got.get("segments") or [] if "start_sample" in s]
        flags = []
        if segs and words:
            for s in segs:
                s["words"] = [w for w in words if s["start"] <= w["start"] < s["end"] + 1e-6]
        elif words:
            segs = sentences(words)
        if not segs and text:
            segs = [{"start": 0.0, "end": round(len(y) / HEARS_AT, 3), "text": text, "words": []}]
        if not any(s["words"] for s in segs):
            flags.append("no_word_times")
        if item.get("times") is False:
            flags, segs = ["untimed"], []
        segs = [{"id": f"s{i + 1}", "speaker": None, **s} for i, s in enumerate(segs)]
        lang = got.get("language")
        lang = lang if isinstance(lang, str) and 2 <= len(lang) <= 3 and lang.isalpha() else item.get("lang")
        return {"lang": lang, "segments": segs, "text": text, "flags": flags}

    def write(self, item, got, dur_s=None, *, source=None, samples=None):
        a, want = self.decode(got, dur_s, source=source)
        if source is not None:
            self.check_level(samples, a)
        return self.write_audio(item, a[:, 0] if a.shape[1] == 1 else a, want,
                                subtype="FLOAT" if source is not None else "PCM_16")

    @staticmethod
    def envelope(x, hz, fps):
        """Use the same clock even at fractional frame sizes (e.g. 22050 Hz)."""
        import numpy as np

        edges = np.rint(np.arange(len(x) * fps // hz + 1) * (hz / fps)).astype(int)
        power = np.mean(x[:edges[-1]] ** 2, axis=1)
        return np.sqrt(np.add.reduceat(power, edges[:-1]) / np.diff(edges))

    def recover_phrases(self, req, x, sr, y, rate, progress):
        """Retry at most two sustained losses, preserving the voice, settings and fixed pitch."""
        import numpy as np
        import soundfile as sf

        a, b = self.envelope(x, sr, 10), self.envelope(y, rate, 10)
        n = min(len(a), len(b))
        active = a[:n] > .018  # strong source, above -35 dBFS
        if active.sum() < 100:
            return []
        # Allow a different overall level. Require 14 of 20 consecutive 100 ms
        # frames to be at least 20 dB below the take's typical relative level.
        scale = np.median(b[:n][active] / a[:n][active])
        lost = active & (b[:n] < a[:n] * min(.08, .1 * scale))
        hits = np.flatnonzero(np.convolve(lost, np.ones(20), "valid") >= 14)
        if not len(hits):
            return []
        groups = np.split(hits, np.flatnonzero(np.diff(hits) > 50) + 1)
        retries = []
        for group in sorted(groups, key=len, reverse=True)[:2]:
            first, last = int(group[0]), int(group[-1]) + 20
            start, stop = max(0, first // 10 - 2), math.ceil(last / 10) + 2
            if stop - start > WINDOW_S or stop - start > .25 * len(x) / sr:
                continue
            progress()
            row = {"start_s": first / 10, "end_s": last / 10, "used": False}
            retries.append(row)
            with tempfile.TemporaryDirectory(dir=self.tmp) as tmp:
                path = str(Path(tmp) / "phrase.wav")
                sf.write(path, x[start * sr:stop * sr], sr, subtype="FLOAT")
                try:
                    got = self.run({**req, "audio": path}, progress)
                    retry, _ = self.decode(got, source=sf.info(path), target_rate=rate)
                except WorkerError as exc:
                    if exc.code in ("cancelled", "out_of_memory"):
                        raise
                    continue  # keep the complete take if a local retry fails
            progress()
            lo, hi = round(first * rate / 10), round(last * rate / 10)
            patch = retry[lo - start * rate:hi - start * rate]
            old = y[lo:hi]
            if patch.shape != old.shape:
                continue
            # Accept only if the missing frames recover close to their expected
            # level. Crossfade the edges without touching neighbouring phrases.
            new = self.envelope(patch, rate, 10)
            missing = lost[first:last]
            expected = a[first:last] * scale
            if len(new) != len(missing) or np.mean((new[missing] > .25 * expected[missing])
                                                   & (new[missing] < 4 * expected[missing])) < .8:
                continue
            fade = np.minimum(1, np.arange(len(patch)) / (.08 * rate))
            blend = np.minimum(fade, fade[::-1])[:, None]
            old += blend * (patch - old)
            row["used"] = True
        return retries

    @staticmethod
    def align_clock(clock, sr, audio, rate):
        """Correct accumulated window rounding only when the vocal envelopes agree across the song."""
        from fractions import Fraction

        import numpy as np
        from scipy.signal import resample_poly

        a, b = AudioCpp.envelope(clock, sr, 100), AudioCpp.envelope(audio, rate, 100)
        anchors = []
        for start in range(50, min(len(a), len(b)) - 1050, 1000):
            # Compare 10 s phrases within half a second of the expected location.
            phrase = a[start:start + 1000]
            if phrase.std() < .005:
                continue
            windows = np.lib.stride_tricks.sliding_window_view(b[start - 50:start + 1050], len(phrase))
            score = windows @ (phrase - phrase.mean()) / (len(phrase) * phrase.std() * np.maximum(windows.std(1), 1e-8))
            best = int(score.argmax())
            if 0 < best < 100 and score[best] > .6:
                anchors.append((start + 500, best - 50))
        if len(anchors) < 4:
            return audio
        # Median pairwise slope resists spurious matches in repeated choruses.
        t, lag = np.array(anchors).T
        i, j = np.triu_indices(len(t), 1)
        slope = float(np.median((lag[j] - lag[i]) / (t[j] - t[i])))
        offset = float(np.median(lag - slope * t))
        good = np.abs(lag - slope * t - offset) <= 3
        if (good.sum() < max(4, .7 * len(t)) or np.ptp(t[good]) < .5 * len(a)
                or abs(slope) > .003 or abs(slope) * len(a) < 5):
            return audio
        ratio = Fraction(1 / (1 + slope)).limit_denominator(20000)
        fixed = resample_poly(audio, ratio.numerator, ratio.denominator, axis=0)
        skip = round(offset * rate / (100 * (1 + slope)))
        return fixed[skip:] if skip >= 0 else np.pad(fixed, ((-skip, 0), (0, 0)))

    @staticmethod
    def decode(got, dur_s=None, *, source=None, target_rate=None, clock=None):
        """The result's audio (a WAV, base64) at the rate the manifest names, frames x channels; cut or padded to dur_s
        when given."""
        import numpy as np
        import soundfile as sf

        b64 = got.get("audio")
        if not b64:
            raise WorkerError("failed", "audio.cpp made no audio for this item.")
        a, rate = sf.read(io.BytesIO(base64.b64decode(b64.split(",", 1)[-1])), dtype="float32", always_2d=True)
        if not len(a) or not np.isfinite(a).all():
            raise WorkerError("failed", "audio.cpp returned empty or invalid audio.")
        want = int(target_rate or FACTS.get("sample_rate") or rate)
        if rate != want:
            from math import gcd

            from scipy.signal import resample_poly

            g = gcd(rate, want)
            a = resample_poly(a, want // g, rate // g, axis=0).astype(np.float32)
        if source is not None or dur_s is not None:
            n = round(source.frames * want / source.samplerate) if source is not None else round(dur_s * want)
            if source is not None and abs(n - len(a)) > max(want // 4, n // 100):
                raise WorkerError("failed", "The converted vocal does not match the source duration.")
            if clock is not None:
                a = AudioCpp.align_clock(clock, source.samplerate, a, want)
            a = a[:n] if len(a) >= n else np.pad(a, ((0, n - len(a)), (0, 0)))
        if not len(a):
            raise WorkerError("failed", "audio.cpp made no audio for this item.")
        return a, want


def family_spec(program) -> dict | None:
    """The family's own spec in the runtime's download (families.toml's `specs`), None when there is none: the settings
    a run may carry are checked against it."""
    folder = read_toml(Path(__file__).parent / "families.toml").get("specs")
    if not isinstance(folder, str):
        return None
    try:
        spec = json.loads((program / folder / f"{ROW.get('family') or FAMILY}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return spec if isinstance(spec, dict) else None


def own_voice(lang):
    """The family's default voice, or, when its voices say their language (Kokoro's zf_xiaobei: Chinese) and the
    default's is not the line's, its first voice in the line's language."""
    default, vl = ROW.get("default_voice"), ROW.get("voice_langs") or {}
    if not lang or not vl or not default or vl.get(default[:1]) == lang:
        return default
    return next((v for v in ROW.get("voices") or [] if vl.get(v[:1]) == lang), default)


def language(lang):
    """The family's name for a language, when it takes one and knows that one ("en" is "en-us" to Kokoro), else None."""
    if not lang or "language" not in (ROW.get("options") or []):
        return None
    codes = ROW.get("lang_codes") or {}
    known = ROW.get("langs") or []
    return codes.get(lang) or (lang if lang in known or not known else None)  # a family that lists none takes what it is given


def written_in(text):
    """zh, ja or ko for lyrics written in that script, else None (the item's language is used)."""
    if any("\u3040" <= ch <= "\u30ff" for ch in text):
        return "ja"
    if any("\uac00" <= ch <= "\ud7a3" for ch in text):
        return "ko"
    if any("\u4e00" <= ch <= "\u9fff" for ch in text):
        return "zh"
    return None


def espeak(here) -> dict:
    """Where the program finds eSpeak-ng (the phonemizer of Kokoro's English, Piper and others): the library and data
    espeakng-loader carries in this runtime's environment, unless they are set already. {} without it."""
    try:
        import espeakng_loader
    except ImportError:
        return {}
    try:
        found = {"AUDIOCPP_ESPEAK_LIBRARY": espeakng_loader.get_library_path(), "AUDIOCPP_ESPEAK_DATA": espeakng_loader.get_data_path()}
    except RuntimeError:
        return {}
    env = {k: v for k, v in found.items() if not os.environ.get(k) and os.path.exists(v)}
    if data := env.get("AUDIOCPP_ESPEAK_DATA"):
        # eSpeak fails to open its dictionaries under long venv paths. The
        # server already has a short, private socket directory for its lifetime.
        alias = here / "espeak-ng-data"
        if os.name == "nt":  # a link needs a privilege there
            shutil.copytree(data, alias)
        else:
            alias.symlink_to(data, target_is_directory=True)
        env["AUDIOCPP_ESPEAK_DATA"] = str(alias)
    return env


def backend(variant) -> str:
    """The program's backend: what the runtime's build is named for (metal, vulkan, cpu)."""
    return os.environ.get("VS_AUDIOCPP_BACKEND") or (variant or "metal").split("-")[0]


def sentences(words) -> list:
    """Timed words made into segments, one per sentence (a word that ends in . ? ! 。 ？ ！ ends one)."""
    out, cur = [], []
    for w in words:
        cur.append(w)
        if w["text"][-1:] in ".?!。？！…":
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    cjk = lambda s: any("぀" <= ch <= "鿿" for ch in s)  # noqa: E731
    return [{"start": s[0]["start"], "end": max(s[-1]["end"], s[0]["start"]),
             "text": ("" if cjk("".join(x["text"] for x in s)) else " ").join(x["text"] for x in s), "words": s} for s in out]


if __name__ == "__main__":
    AudioCpp().serve()
