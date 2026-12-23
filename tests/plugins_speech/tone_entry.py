"""Protocol-only synthetic speech for host tests without the optional package."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "sdk/kakapo_plugin")]

from _vs_worker import Worker  # noqa: E402
from standin import SECONDS_PER_CHAR, act, record, tone  # noqa: E402


class Tone(Worker):
    plugin = "indexteam.indextts2@1.0.0"
    variant = "mlx"
    ops = ["speak/1"]

    def load(self, weights, cache, tmp, options, progress):
        record({"load": weights})
        return {"sample_rate": 22050}

    def run_item(self, op, item, options, progress):
        out = self.path(item["out"])
        req = {"text": item["text"]}
        record({"req": req, "out": out})
        act(req, progress)
        tone(out, min(40, 0.3 + SECONDS_PER_CHAR * len(req["text"])), 22050, progress)
        applied = ["exemplar"] if item.get("direction", {}).get("exemplar") else []
        return {"audio": self.audio_facts(out, uri=item["out"]), "flags": [],
                "lowering": {"applied": applied, "approximated": {}, "dropped": {}, "native": req}}


if __name__ == "__main__":
    Tone().serve()
