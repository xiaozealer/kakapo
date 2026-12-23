"""Storage of speech performances, their provenance and gain-adjusted copies."""
import hashlib
import math
import os
import tempfile
import threading
from contextlib import nullcontext
from pathlib import Path

from kakapo.project.artifacts import sha256_file
from kakapo.storage import write_json
from kakapo.tts.audio import write_gain
from kakapo.tts.clip_index import ClipIndex

_publish_lock = threading.Lock()


def with_gain(p, gain_db):
    """The plan again for a louder or quieter copy of its line."""
    gain_db = round(float(gain_db or 0.0), 1)
    return dict(p, gain_db=gain_db, out=p["base"] if not gain_db else p["base"][:-4] + f"_g{gain_db:+.1f}L.wav")


def record_path(plan):
    return plan["base"][:-4] + ".json"


def audition(plan, root):
    """Bind the test sentence to the exact ordered recordings the listener selected.

    Keep the original cache prefix so removal of any of these clips also
    removes past auditions. Normal chapter keys and saved takes stay intact.
    """
    name = Path(plan["base"]).stem
    refs = [plan["ref"], *plan["more"]]
    bindings = [(name, r["audio"], sha256_file(Path(root) / r["audio"])) for r in refs]
    signature = hashlib.sha256("".join(row[2] for row in bindings).encode()).hexdigest()[:16]
    base = plan["base"][:-4] + signature + ".wav"
    return with_gain(dict(plan, base=base, key=plan["key"] + signature, bindings=bindings), plan["gain_db"])


def available(plan):
    return os.path.isfile(plan["base"]) or os.path.isfile(plan["out"])


def ensure_gain(plan, *, refresh=False):
    base, out = plan["base"], plan["out"]
    if base == out:
        return
    if not refresh and os.path.isfile(out):
        if not os.path.isfile(base) or os.stat(out).st_mtime_ns >= os.stat(base).st_mtime_ns:
            return
    write_gain(base, out, plan["gain_db"])


class Batch:
    """A private directory for one worker run, including concurrent runs of the same text.

    Validate every output and stage its record before replacing any cached line.
    Cancellation and malformed replies discard the staging directory.
    """

    def __init__(self, folder, plans):
        self.folder = folder
        self.plans = plans

    def __enter__(self):
        self.temp = tempfile.TemporaryDirectory(prefix=".speech-", dir=self.folder)
        self.items = [
            {**p["item"], "key": p["key"], "out": os.path.join(self.temp.name, os.path.basename(p["base"]))}
            for p in self.plans
        ]
        return self

    def __exit__(self, *exc):
        self.temp.cleanup()

    def publish(self, plugin, reply, root):
        plans = self.plans
        got = reply.get("items") or []
        bad = next((x for x in got if not x.get("ok")), None)
        if bad is not None or len(got) != len(plans):
            raise ValueError((bad or {}).get("error", {}).get("message") or f"{plugin.name} answered {len(got)} of {len(plans)} lines")
        temps = [item["out"] for item in self.items]
        durs = []
        for tmp, item in zip(temps, got):
            try:
                dur = float(item["audio"]["dur"])
            except (TypeError, KeyError, ValueError):
                raise ValueError(f"{plugin.name} returned an invalid duration.") from None
            if not math.isfinite(dur) or dur < 0 or not os.path.isfile(tmp) or not os.path.getsize(tmp):
                raise ValueError(f"{plugin.name} did not produce a complete audio file.")
            durs.append(dur)
        total = max(sum(durs), 1e-9)
        secs = float(reply.get("secs") or 0.0)
        made, hashes, staged = {}, {}, []
        for p, x, tmp, dur in zip(plans, got, temps, durs):
            share = round(secs * dur / total, 2)
            rec = {"key": p["key"], "plugin": plugin.id, "version": plugin.manifest.version, "variant": plugin.variant.name, "settings": p["settings"],
                   "options": p["options"], "item": p["keyed"], "lowering": x.get("lowering"), "flags": x.get("flags") or [], "dur": dur, "secs": share}
            # Record dependencies even if the book keeps the take after the speech cache is cleared.
            inputs = []
            for ref in (p["ref"], *p["more"], p["exemplar"]):
                if ref and ref.get("custom"):
                    path = os.path.join(root, ref["audio"])
                    if path not in hashes and os.path.isfile(path):
                        hashes[path] = sha256_file(path)
                    if path in hashes:
                        inputs.append(hashes[path])
            if inputs:
                rec["inputs"] = list(dict.fromkeys(inputs))
            if x.get("reached") is not None:  # a target the plugin reached itself (synth_target)
                rec["reached"] = x["reached"]
            metadata = tmp[:-4] + ".json"
            write_json(metadata, rec, sync=False)
            staged.append((tmp, p["base"], metadata, record_path(p)))
            made[p["base"]] = (share, dur)
        # Two threads refreshing a line must leave the audio and record from the same run.
        bindings = [row for p in plans for row in p.get("bindings", ())]
        guard = ClipIndex(root, self.folder).publishing(bindings) if bindings else nullcontext()
        with guard, _publish_lock:
            for wav, base, metadata, record in staged:
                os.replace(wav, base)
                os.replace(metadata, record)
        return made
