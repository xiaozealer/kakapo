"""Live progress for long runs: <workspace>/work/progress/<name>.json (+ latest.json), shown by tools/progress.html.

    pr = Progress("ingest", "Speech recognition", "45 episodes · 18.7 h audio", [("asr", 4500)])
    pr.start("asr"); pr.update("asr", frac, remaining_s, "episode 3/45 · RTFx 20"); pr.done("asr"); pr.finish()
"""
import os
import re
import subprocess
import time

from kakapo import config
from kakapo.storage import write_json


def gpu_util():
    """Apple GPU utilisation in percent (None on other systems)."""
    try:
        out = subprocess.run(["ioreg", "-r", "-d", "1", "-c", "IOAccelerator"], capture_output=True, text=True).stdout
        return int(re.search(r'"Device Utilization %"=(\d+)', out).group(1))
    except Exception:
        return None


def footprint(pid):
    """Memory footprint of a process as reported by macOS `top` (None when unavailable)."""
    try:
        out = subprocess.run(["top", "-l", "1", "-pid", str(pid), "-stats", "mem"], capture_output=True, text=True).stdout
        return out.strip().splitlines()[-1].strip()
    except Exception:
        return None


class Progress:
    def __init__(self, name, title, subtitle, stages):
        self.name = name
        self.d = {"exp": name, "title": title, "subtitle": subtitle, "started": time.time(),
                  "stages": [{"name": n, "status": "pending", "est_s": round(e)} for n, e in stages]}
        self.dir = config.workspace() / "work/progress"
        os.makedirs(self.dir, exist_ok=True)
        self.write()

    def _st(self, name):
        return next(s for s in self.d["stages"] if s["name"] == name)

    def start(self, name):
        self._st(name).update(status="running", start=time.time(), frac=0.0)
        self.write(name)

    def update(self, name, frac, remaining_s, detail="", pid=None):
        s = self._st(name)
        s.update(frac=round(frac, 4), remaining_s=round(remaining_s), detail=detail, elapsed_s=round(time.time() - s["start"]))
        self.write(name, pid)

    def done(self, name, detail="done", ok=True):
        s = self._st(name)
        s.update(status="done" if ok else "failed", frac=1.0 if ok else s.get("frac", 0), remaining_s=0, detail=detail,
                 elapsed_s=round(time.time() - s.get("start", time.time())))
        self.write()

    def finish(self):
        self.d["finished"] = time.time()
        self.write()

    def write(self, cur=None, pid=None):
        now = time.time()
        rem = sum(s["est_s"] if s["status"] == "pending" else s.get("remaining_s", 0) if s["status"] == "running" else 0
                  for s in self.d["stages"])
        known = sum(s.get("elapsed_s", 0) for s in self.d["stages"])
        if pid and now - getattr(self, "_mem_at", 0) >= 10:  # `top` takes 0.27 s, and some callers update from inside a GPU loop
            self._mem, self._mem_at = footprint(pid), now
        self.d.update(updated=now, elapsed_s=round(now - self.d["started"]), remaining_s=round(rem),
                      finish_at=time.strftime("%H:%M", time.localtime(now + rem)), overall_frac=round(known / max(known + rem, 1), 4),
                      gpu_util=gpu_util(), mem=getattr(self, "_mem", None) if pid else None, current=cur)
        for path in (self.dir / f"{self.name}.json", self.dir / "latest.json"):
            write_json(path, self.d, sync=False)
