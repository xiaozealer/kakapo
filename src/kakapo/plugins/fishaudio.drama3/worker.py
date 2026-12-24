"""Drama 3 on a user-managed SGLang-Omni server on the same computer.

Only the port crosses the worker boundary. HTTPConnection talks directly to a
numeric loopback address, without proxies, redirects or remote credentials.
See https://sgl-project.github.io/sglang-omni/cookbook/fishaudio_drama3.html.
"""
import base64
import io
import json
import threading
from http.client import HTTPConnection, HTTPException

import drama3_text
import lowering
from _vs_worker import Worker, WorkerError

MAX_RESPONSE = 64 * 1024 * 1024


class DramaServer(Worker):
    def load(self, weights, cache, tmp, options, progress):
        port = options.get("port")
        if type(port) is not int or not 1024 <= port <= 65535:
            raise WorkerError("invalid", "Connect the local Drama 3 server under Models.")
        self.port = port
        return {"port": port}

    def reference(self, ref):
        """Supply a WAV data URL. No filesystem paths or external URLs are passed to the server."""
        import soundfile as sf

        path = self.input_path(ref, "ref")
        try:
            with sf.SoundFile(path) as clip:
                if not 0 < clip.frames <= clip.samplerate * 60 or clip.channels > 2 or clip.samplerate > 192000:
                    raise WorkerError("invalid", "Use a mono or stereo reference of at most 60 seconds.")
                data = io.BytesIO()
                sf.write(data, clip.read(dtype="float32"), clip.samplerate, format="WAV", subtype="PCM_16")
        except (OSError, RuntimeError, ValueError):
            raise WorkerError("invalid", "The reference recording could not be read.") from None
        encoded = base64.b64encode(data.getvalue()).decode("ascii")
        return {"audio_path": "data:audio/wav;base64," + encoded, "text": ref["ref_text"]}

    def post(self, body, progress):
        """Keep the cancellation loop responsive even during a long inference."""
        conn = HTTPConnection("127.0.0.1", self.port, timeout=180)
        result = {}

        def request():
            try:
                conn.request("POST", "/v1/audio/speech", body, {"Content-Type": "application/json", "Accept": "audio/wav"})
                with conn.getresponse() as response:
                    result["status"] = response.status
                    if response.status == 200:
                        result["data"] = response.read(MAX_RESPONSE + 1)
            except (OSError, HTTPException):
                pass
            finally:
                conn.close()

        thread = threading.Thread(target=request, daemon=True)
        thread.start()
        while thread.is_alive():
            thread.join(0.1)
            progress()
        if "data" not in result:
            status = f"HTTP {result['status']}" if "status" in result else "connection failed"
            raise WorkerError("failed", f"Drama 3 on port {self.port} returned no audio ({status}). Check your local SGLang-Omni server.")
        data = result["data"]
        if len(data) > MAX_RESPONSE or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
            raise WorkerError("failed", "The local Drama 3 server did not return a usable WAV file.")
        return data

    def run_item(self, op, item, options, progress):
        import numpy as np
        import soundfile as sf

        try:
            request, report = lowering.lower(item, options)
        except ValueError as ex:
            raise WorkerError("invalid", str(ex)) from None
        refs = [self.reference(ref) for ref in [request, *request.get("more_refs", [])]]
        body = json.dumps({"input": request["text"], "references": refs, "response_format": "wav"}).encode()
        # Drama 3 rejects the shared API's seed and instructions fields. Delivery
        # cues live in the text, and different takes are sampled by the server.
        native = report["native"]
        native.pop("seeds")
        limit = drama3_text.too_long(request["text"])
        chosen = None
        flags = report.pop("flags")
        for take in range(native["takes"]):
            for attempt in range(3):
                progress(take / native["takes"], "generating")
                data = self.post(body, progress)
                try:
                    with sf.SoundFile(io.BytesIO(data)) as clip:
                        if clip.channels != 1 or clip.samplerate != 44100 or not 0 < clip.frames <= MAX_RESPONSE // 2:
                            raise ValueError
                        samples = clip.read(dtype="float32")
                        if len(samples) != clip.frames or not np.isfinite(samples).all():
                            raise ValueError
                except (OSError, RuntimeError, ValueError):
                    raise WorkerError("failed", "Expected mono 44.1 kHz WAV audio from the Drama 3 server.") from None
                if chosen is None or (len(chosen) / 44100 > limit and len(samples) < len(chosen)):
                    chosen = samples
                    native["chosen"] = take
                if len(samples) / 44100 <= limit:
                    break
                if attempt < 2 and "retried_runaway" not in flags:
                    flags.append("retried_runaway")
        progress(1.0, "saving")
        return {"audio": self.write_audio(item, chosen, 44100), "lowering": report, "flags": flags}


if __name__ == "__main__":
    DramaServer().serve()
