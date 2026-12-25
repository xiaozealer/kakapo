"""Check that Kakapo recommends, sets up and runs the right runtime for this computer: the same script on a Mac, Linux and
Windows. For maintainers. It names no runtime: for each small public model it asks Kakapo which one to use, as the Models
sheet does, and then uses that.

    python -X utf8 scripts/runtimes_check.py --into <a new empty folder>

It says a line with each speaking model, has each listening runtime write it down, and with --music makes a few seconds of music (a download of
several GB). Builds still being tested are included (KAKAPO_PREVIEW_BUILDS=1). --no-gpu acts as a computer without an
NVIDIA GPU. report.json has what was recommended, the times and the results. Exit status 0 only when every check passed."""
from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sysconfig
import threading
import time
from pathlib import Path

LINE = "The rain had stopped by the time she reached the lighthouse, and the sea was quiet again."
SPEAKS = ("audio-cpp/audio.cpp-gguf/Kokoro-82M-GGUF",  # Apache-2.0
          "kakao-enterprise/vits-ljs")                  # MIT; the last one's line is what the others listen to
HEARS = ("openai/whisper-tiny.en",             # Apache-2.0, the same Whisper in three layouts, each for another runtime
         "Systran/faster-whisper-tiny.en",     # MIT
         "handy-computer/whisper-tiny.en-gguf")  # Apache-2.0
ELSEWHERE = {"Systran/faster-whisper-tiny.en": "darwin-arm64"}  # where no runtime runs it, and the user is told what to choose


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--into", required=True, help="a new or empty folder for the workspace, models and report")
    ap.add_argument("--music", metavar="REPO", help="also make music with this model")
    ap.add_argument("--no-gpu", action="store_true", help="as a computer without an NVIDIA GPU")
    ap.add_argument("--commit", default="", help="the commit under test, for the report")
    ap.add_argument("--minutes", type=float, default=30, help="stop the workers and fail after this long")
    a = ap.parse_args(argv)
    root = Path(a.into).absolute()
    if root.exists() and any(root.iterdir()):
        ap.error(f"{root} is not empty")
    work, out = root / "workspace", root / "audio"
    work.mkdir(parents=True)
    out.mkdir()
    os.environ.update(KAKAPO_WORKSPACE=str(work), KAKAPO_MODELS=str(root / "models"), KAKAPO_PREVIEW_BUILDS="1", PYTHONUTF8="1")
    os.environ.pop("KAKAPO_BACKEND", None)

    from kakapo import __version__, config, hub, portable
    from kakapo.runtime import manifest, pool, registry
    from kakapo.runtime import setup as su
    from kakapo.runtime.verify import error_rate, faults, look

    if portable.WINDOWS:
        portable.windows_tool_path()
        portable.windows_certificates()
        if sysconfig.get_platform() == "win-amd64":  # an Arm PC running x64 Python says ARM64 here
            platform.machine = lambda: "AMD64"
    if a.no_gpu:
        config.nvidia_gpus = lambda: ()
    here = manifest.current_platform()
    report = {"commit": a.commit, "version": __version__, "os": platform.platform(), "platform": here, "gpus": list(config.nvidia_gpus()),
              "backends": list(config.host_backends()), "models": [], "passed": False}
    pools = []

    def give_up():
        print(f"Stopping: {a.minutes:g} minutes are over.", flush=True)
        threading.Timer(60, lambda: os._exit(2)).start()
        for p in pools:
            p.stop_all()

    limit = threading.Timer(a.minutes * 60, give_up)
    limit.daemon = True
    limit.start()

    def used_gpu():
        """The GPU memory in use, in MB, while the worker has its model loaded; None with no NVIDIA GPU."""
        try:
            said = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=30).stdout
            return float(said.split()[0])
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            return None

    def use(task, repo, op, item, judge):
        """Add the model with the runtime Kakapo recommends, set it up, run one item, and judge the result."""
        row = {"task": task, "repo": repo, "ok": False}
        report["models"].append(row)
        t = time.monotonic()
        try:
            m, facts = hub.add(repo, work, task=task)
            plugin = registry.load(workspace=work).get(m.id)
            row.update(runtime=plugin.manifest.model.runtime, build=plugin.variant.name, backend=plugin.variant.backend)
            su.set_up(plugin, work)
            row["set_up_s"], t = round(time.monotonic() - t, 1), time.monotonic()
            pools.append(pool.Pool(workspace=work, log_path=str(root / f"{m.id}.log")))
            r = pools[-1].run(plugin, op, [item])["items"][0]
            row["run_s"] = round(time.monotonic() - t, 1)
            client = next(iter(pools[-1].clients.values()))
            settings = client.settings or {}
            row.update(device=settings.get("device") or settings.get("backend"), gpu_mb=used_gpu())
            wrong = judge(r) if r.get("ok") else [str((r.get("error") or {}).get("message"))]
            expected = "cuda" if row["backend"] == "cuda" and config.nvidia_gpus() else None
            if expected and "cpu" in str(row["device"]).lower():
                wrong.append(f"it ran on {row['device']}, not on the GPU")
            row.update(ok=not wrong, said="; ".join(wrong) or row.get("said", ""))
        except hub.HubError as ex:
            row["why"] = str(ex)
            row["ok"] = ELSEWHERE.get(repo) == here
        except Exception as ex:
            row["said"] = f"{type(ex).__name__}: {ex}"
        finally:
            if pools:
                pools[-1].stop_all()
        how = f"{row.get('runtime')} / {row.get('build')} on {row.get('device')}" if row.get("build") else "no runtime here"
        print(f"{'ok  ' if row['ok'] else 'FAIL'} {repo}: {how}; {row.get('why') or row.get('said') or ''} ({row.get('set_up_s')} s, {row.get('run_s')} s)", flush=True)
        return row

    def heard(r):
        words = (r.get("text") or " ".join(s["text"] for s in r.get("segments") or [])).strip()
        report["models"][-1]["heard"] = words
        rate = error_rate(LINE, words, "en")
        return [f"heard {rate:.0%} wrong: {words!r}"] if rate > 0.15 else []

    print(f"{here}, backends {', '.join(report['backends'])}, GPUs {report['gpus'] or 'none'}", flush=True)
    music = out / "music.wav"
    try:
        for n, repo in enumerate(SPEAKS):
            said = out / f"said {n + 1}.wav"
            spoke = use("speech", repo, "speak/1", {"key": "said", "text": LINE, "lang": "en", "seed": 1, "voice": {}, "out": str(said)},
                        lambda r, said=said: faults(look(said), LINE, "en"))
        if spoke["ok"]:
            for repo in HEARS:
                use("listening", repo, "transcribe/1", {"key": "heard", "audio": str(said), "lang": "en", "words": True}, heard)
        if a.music:
            use("music", a.music, "music/1", {"key": "music", "prompt": "calm solo piano, slow and warm", "lyrics": None, "dur_s": 8.0, "seed": 0,
                                              "out": str(music)}, lambda r: faults(look(music)))
    finally:
        limit.cancel()
        for p in pools:
            p.stop_all()
        wanted = len(SPEAKS) + len(HEARS) + bool(a.music)
        report["passed"] = len(report["models"]) == wanted and all(x["ok"] for x in report["models"])
        (root / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
        print("Passed." if report["passed"] else "Failed.")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
