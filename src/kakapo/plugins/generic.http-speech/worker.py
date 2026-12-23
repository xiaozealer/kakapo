"""speak/1 through a speech service that runs somewhere else: POST {base}/audio/speech, standard library only.

The request is the widely used shape {model, input, voice, response_format, speed, instructions?} with a bearer key;
the answer is the audio's bytes. The studio starts this worker with its own Python and gives it:

- in load's options: base_url, model, voice, speed, instructions (whether the endpoint takes them), timeout_s, from the
  manifest's defaults and <workspace>/work/remote.json;
- in its environment: the key, as VS_REMOTE_KEY (empty for a service without one).

Outside the studio (the conformance kit, a quick test) VS_REMOTE_BASE_URL stands in for a missing base_url.

What it does with each control (the lowering report says it per item):
- style_text: sent as `instructions` when the options say the endpoint takes them, otherwise dropped.
- the voice: a preset of the service, named by direction.x["generic.http-speech"].voice or the options. A clone from
  reference clips is not available: an item with clips and no preset named fails with a plain sentence.
- everything else (mood, exemplar, events, strength, takes, pitch, ...): dropped.

The key is sent only in the Authorization header of a request to the configured address: redirects are not followed
(they would carry it elsewhere), proxies are not used unless the options say use_proxy, and it never appears in a
result, a setting, an error sentence or anything printed.
"""
import json
import os
import socket
import struct
import threading
import time
import urllib.error
import urllib.request
import wave
from array import array
from http.client import HTTPException
from urllib.parse import urlsplit

from _vs_worker import Worker, WorkerError

PLUGIN_ID = "generic.http-speech"
KEY_ENV = "VS_REMOTE_KEY"
MAX_BYTES = 200 * 2**20  # an answer larger than this is not audio of one item
RETRY_WAIT_S = 0.5


def host_of(url):
    parts = urlsplit(url)
    return f"{parts.hostname}:{parts.port}" if parts.port else (parts.hostname or "")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect", headers, fp)


def _sentence_for_status(host, code):
    if code in (301, 302, 303, 307, 308):
        return f"The speech service at {host} answered with a redirect, which is not followed; give its final address."
    if code in (401, 403):
        return f"The speech service at {host} did not accept the key (HTTP {code})."
    if code == 404:
        return f"The speech service at {host} has no /audio/speech endpoint at that address (HTTP 404)."
    if code == 429:
        return f"The speech service at {host} is busy or its quota is used up (HTTP 429)."
    if 400 <= code < 500:
        return f"The speech service at {host} refused the request (HTTP {code})."
    return f"The speech service at {host} had a problem and made nothing (HTTP {code})."


class HttpSpeech(Worker):
    def load(self, weights, cache, tmp, options, progress):
        base = options.get("base_url") or os.environ.get("VS_REMOTE_BASE_URL") or ""
        parts = urlsplit(base) if isinstance(base, str) else None
        if not parts or parts.scheme not in ("http", "https") or not parts.hostname:
            raise WorkerError("failed", "This plugin is not set up: it has no address of a speech service to send to.")
        self.base = base.rstrip("/")
        self.host = host_of(self.base)
        self.key = os.environ.get(KEY_ENV, "")
        self.model = str(options.get("model") or "tts-1")
        self.voice = str(options.get("voice", "alloy") or "")  # the manifest's default, also when run outside the studio
        self.speed = float(options.get("speed") or 1.0)
        self.instructions = bool(options.get("instructions", True))
        self.timeout = max(0.1, float(options.get("timeout_s") or 60))
        handlers = [_NoRedirect()]
        if not options.get("use_proxy"):
            handlers.append(urllib.request.ProxyHandler({}))
        self.opener = urllib.request.build_opener(*handlers)
        progress(1.0, "ready")  # nothing is sent until there is something to say
        return {"host": self.host, "model": self.model, "voice": self.voice, "speed": self.speed,
                "instructions": self.instructions, "timeout_s": self.timeout}

    def run_item(self, op, item, options, progress):
        text = item["text"].strip()
        if not text:
            raise WorkerError("invalid", "There is no text to speak.")
        direction = item.get("direction") if isinstance(item.get("direction"), dict) else {}
        x = direction.get("x") if isinstance(direction.get("x"), dict) else {}
        mine = x.get(PLUGIN_ID) if isinstance(x.get(PLUGIN_ID), dict) else {}
        voice = item.get("voice") if isinstance(item.get("voice"), dict) else {}
        refs = voice.get("refs") or []
        preset = mine.get("voice")
        if refs and not preset:
            raise WorkerError("unsupported", "This speech service speaks only in its own preset voices; it cannot clone a voice from a clip.")
        preset = str(preset or self.voice)
        if not preset:
            raise WorkerError("invalid", "No preset voice is named for this speech service.")
        try:
            speed = min(4.0, max(0.25, float(mine.get("speed", self.speed))))
        except (TypeError, ValueError):
            raise WorkerError("invalid", "The speed for this speech service must be a number.") from None

        body = {"model": self.model, "input": text, "voice": preset, "response_format": "wav", "speed": speed}
        applied, dropped = [], []
        style = direction.get("style_text")
        if style:
            if self.instructions:
                body["instructions"] = str(style)
                applied.append("style_text")
            else:
                dropped.append("style_text")
        if mine:
            applied.append("x")
        elif "x" in direction:
            dropped.append("x")
        dropped += [k for k, v in direction.items() if v is not None and k not in ("style_text", "x")]
        if refs:
            dropped.append("voice.refs")

        out = self.path(item["out"])
        if not os.path.isdir(os.path.dirname(out) or "."):  # checked before the call, so a paid request is not wasted
            raise WorkerError("failed", "The folder this item's audio should go into does not exist.")
        data = self._post(body, progress)
        with self.output(item) as part:  # written under a temporary name and renamed when complete
            self._write_wav(data, part)
        native = {"host": self.host, "model": self.model, "voice": preset, "speed": speed}
        if "instructions" in body:
            native["instructions"] = body["instructions"]
        return {"audio": part.facts,
                "lowering": {"applied": applied, "approximated": {}, "dropped": dropped, "native": native},
                "flags": ["remote"]}

    # ---------------- the call
    def _post(self, body, progress):
        url = self.base + "/audio/speech"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "audio/wav"}
        if self.key:
            headers["Authorization"] = "Bearer " + self.key
        progress(0.05, f"sending to {self.host}")
        for attempt in (1, 2):
            box = {}

            def call():
                try:
                    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
                    with self.opener.open(req, timeout=self.timeout) as r:
                        box["data"] = r.read(MAX_BYTES + 1)
                except BaseException as ex:  # handed to the main thread, which says what it means
                    box["error"] = ex

            t = threading.Thread(target=call, name="vs-http", daemon=True)
            t.start()
            t0 = time.time()
            while t.is_alive():  # the main thread waits here, so a cancel is answered at once (the call is abandoned)
                t.join(0.05)
                progress(min(0.9, 0.05 + 0.85 * (time.time() - t0) / self.timeout), f"waiting for {self.host}")
            if "data" in box:
                if len(box["data"]) > MAX_BYTES:
                    raise WorkerError("failed", f"The speech service at {self.host} sent more than {MAX_BYTES // 2**20} MB for one item.")
                return box["data"]
            ex = box.get("error")
            if isinstance(ex, urllib.error.HTTPError):
                code = ex.code
                try:
                    ex.close()
                except Exception:
                    pass
                raise WorkerError("failed", _sentence_for_status(self.host, code), {"status": code})
            reason = getattr(ex, "reason", ex)
            if isinstance(ex, (socket.timeout, TimeoutError)) or isinstance(reason, (socket.timeout, TimeoutError)):
                raise WorkerError("failed", f"The speech service at {self.host} did not answer within {self.timeout:g} seconds.")
            if isinstance(ex, (urllib.error.URLError, ConnectionError, HTTPException, OSError)) and attempt == 1:
                end = time.time() + RETRY_WAIT_S
                while time.time() < end:
                    time.sleep(0.05)
                    progress(None)  # raises Cancelled if the studio cancelled
                continue
            if isinstance(ex, (urllib.error.URLError, ConnectionError, HTTPException, OSError)):
                raise WorkerError("failed", f"The speech service at {self.host} could not be reached.")
            raise WorkerError("failed", f"The call to the speech service at {self.host} failed.")
        raise WorkerError("failed", f"The speech service at {self.host} could not be reached.")

    # ---------------- the answer
    def _write_wav(self, data, file):
        """The answer as a clean WAV file: a streamed WAV's unknown lengths are measured, 32-bit float becomes 16-bit."""
        bad = WorkerError("failed", f"The speech service at {self.host} did not send WAV audio.")
        if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
            raise bad
        fmt, pcm, pos = None, None, 12
        while pos + 8 <= len(data):
            cid, size = data[pos:pos + 4], struct.unpack("<I", data[pos + 4:pos + 8])[0]
            start = pos + 8
            if cid == b"data":
                end = len(data) if size in (0, 0xFFFFFFFF) or start + size > len(data) else start + size
                pcm = data[start:end]
                break
            if cid == b"fmt " and size >= 16:
                fmt = struct.unpack("<HHIIHH", data[start:start + 16])
            pos = start + size + (size & 1)
        if fmt is None or pcm is None:
            raise bad
        tag, channels, rate, _, _, bits = fmt
        if tag == 0xFFFE:  # WAVE_FORMAT_EXTENSIBLE: the sub-format decides; PCM and float are read
            tag = 3 if bits == 32 and self._is_float_ext(data) else 1
        if channels < 1 or rate < 1:
            raise bad
        if tag == 3 and bits == 32:
            floats = array("f")
            floats.frombytes(pcm[:len(pcm) - len(pcm) % 4])
            pcm = array("h", (int(max(-1.0, min(1.0, v)) * 32767) for v in floats)).tobytes()
            bits = 16
        elif tag != 1 or bits not in (8, 16, 24, 32):
            raise WorkerError("failed", f"The speech service at {self.host} sent a kind of WAV this plugin cannot read.")
        width = bits // 8
        frame = width * channels
        pcm = pcm[:len(pcm) - len(pcm) % frame]
        if not pcm:
            raise WorkerError("failed", f"The speech service at {self.host} sent no audio.")
        with wave.open(file, "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(width)
            w.setframerate(rate)
            w.writeframes(pcm)

    @staticmethod
    def _is_float_ext(data):
        i = data.find(b"fmt ")
        if i < 0 or len(data) < i + 8 + 40:
            return False
        return data[i + 8 + 24:i + 8 + 26] == b"\x03\x00"


if __name__ == "__main__":
    HttpSpeech().serve()
