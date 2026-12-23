"""indexteam.indextts2's worker (vs_indextts.speak_worker, in the optional worker package) with a stand-in model
(standin.py): started by the tests as the studio starts the plugin. Only the model calls are replaced (load_model, speak,
speak_many, release, measure); the lowering, the batching, the steering loop, files and the protocol are the plugin's.

A text starting "fail", "oom" or "slow" acts as standin.act says (made alone). Beside standin.py's variables:
VS_STANDIN_FAIL_MANY=1 makes the shared token loop fail (each line is then made alone); VS_STANDIN_FAKE_MODEL=1
measures each take with fake_model (tests/test_indextts_plugin.py's, the same formula: pitch and level as known
functions of the native request) instead of a constant; VS_STANDIN_ADAPTER: the trained adapter's file.
"""
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(Path(os.environ["KAKAPO_PACKAGES"]) / "kakapo-indextts" / "src")]

from standin import SECONDS_PER_CHAR, act, record, tone  # noqa: E402

from vs_indextts import speak_worker  # noqa: E402

RATE = 22050


def fake_model(req, gain=0.0):
    """tests/test_indextts_plugin.py's fake_model (a test keeps them equal)."""
    import math

    e = req.get("energy", 0.0)
    f = (req.get("features") or [0.0, 0.0])[0]
    v = sum(req.get("emo_vector") or [])
    return {"f0": 100 * math.exp(0.3 * e + 0.8 * f + 0.9 * v), "level": -20 + 2 * e + 10 * v + gain}


class StandIn(speak_worker.IndexTTS2):
    def load_model(self, weights, progress):
        record({"load": weights})
        return {"version": "2.0", "decoder_steps": 16, "pad_frames": 128, "gpt_batch": 8, "backend": "standin"}

    asked = {}

    def speak(self, req, out, progress):
        record({"req": req, "out": out})
        act(req, progress)
        self.asked[out] = req
        return tone(out, min(40.0, 0.3 + SECONDS_PER_CHAR * len(req["text"])), RATE, progress)

    def speak_many(self, reqs, outs, progress):
        record({"many": reqs, "outs": outs})
        if os.environ.get("VS_STANDIN_FAIL_MANY") or any(str(r.get("text") or "").startswith(("fail", "oom", "slow")) for r in reqs):
            raise RuntimeError("the shared loop broke")  # each line is then made alone (speak)
        n = len(reqs)
        return [tone(o, min(40.0, 0.3 + SECONDS_PER_CHAR * len(r["text"])), RATE, lambda f, stage, k=k: progress((k + f) / n, stage))
                for k, (r, o) in enumerate(zip(reqs, outs))]

    def release(self):
        pass

    def measure(self, path):
        if os.environ.get("VS_STANDIN_FAKE_MODEL"):
            return fake_model(self.asked[path + ".part.wav"])
        return {"f0": 120.0, "level": -20.0}

    def adapter_file(self):
        return os.environ.get("VS_STANDIN_ADAPTER") or None


if __name__ == "__main__":
    StandIn().serve()
