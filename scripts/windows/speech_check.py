"""Test the first native Windows speech worker (kakapo.transformers, its cuda-windows build) with one small public model,
without WSL. For maintainers: the build is a preview, hidden from the app unless KAKAPO_PREVIEW_BUILDS=1, which this sets.

Run it with an installed Kakapo's own Python, so what is tested is what was packaged, in a new empty folder:

    & "$env:LOCALAPPDATA/Programs/Kakapo Preview/resources/runtime/python.exe" -X utf8 speech_check.py --into C:/KakapoSpeech

It adds and sets up the model as Models does (about 3 GB of downloads), then checks through the Studio's own worker pool:
speech on the NVIDIA GPU, a second request on the same loaded worker, a cancel in the middle of a long request, speech
after it, and speech from a new worker with nothing downloaded again. report.json has the computer, times, memory and
results; the recordings are beside it. Exit status 0 only when every check passed.

--allow-cpu rehearses everything but the GPU on a computer without one (it stands in for nvidia-smi). That says nothing
about CUDA, and the report says so."""
from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import sysconfig
import threading
import time
from pathlib import Path

MODEL = "kakao-enterprise/vits-ljs"  # MIT, 145 MB of safetensors, one English voice
SHORT = "The rain had stopped by the time she reached the lighthouse, and the sea was quiet again."
LONG = 400  # lines in the request that is cancelled: far more than a GPU makes before the cancel


def gpu():
    """What nvidia-smi says of the first GPU, or None."""
    try:
        said = subprocess.run(["nvidia-smi", "--query-gpu=name,driver_version,memory.total,memory.used", "--format=csv,noheader,nounits"],
                              capture_output=True, text=True, timeout=30).stdout
        name, driver, total, used = [x.strip() for x in said.strip().splitlines()[0].split(",")]
        return {"name": name, "driver": driver, "total_mb": float(total), "used_mb": float(used)}
    except (OSError, IndexError, ValueError, subprocess.SubprocessError):
        return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--into", required=True, help="a new or empty folder for the workspace, model and report")
    ap.add_argument("--allow-cpu", action="store_true", help="rehearse without an NVIDIA GPU")
    ap.add_argument("--commit", default="", help="the commit the app was built from, for the report")
    ap.add_argument("--minutes", type=float, default=30, help="stop the workers and fail after this long, so a hang ends by itself")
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
    from kakapo.runtime import pool as pools
    from kakapo.runtime import protocol, registry
    from kakapo.runtime import setup as su
    from kakapo.runtime.verify import faults, look

    if portable.WINDOWS:
        portable.windows_tool_path()
        portable.windows_certificates()
    if a.allow_cpu:
        config.nvidia_gpus = lambda: ({"name": "rehearsal without a GPU", "vram_gb": 0.0, "driver": ""},)
        if sysconfig.get_platform() == "win-amd64":  # an Arm PC running x64 Python says ARM64 here
            platform.machine = lambda: "AMD64"
    report = {"commit": a.commit, "version": __version__, "os": platform.platform(), "machine": platform.machine(), "python": sys.version.split()[0],
              "rehearsal": a.allow_cpu, "gpu": gpu(), "model": MODEL, "checks": {}, "seconds": {}}
    checks, seconds, live = report["checks"], report["seconds"], []

    def check(name, ok, said=""):
        checks[name] = {"ok": bool(ok), "said": str(said)}
        print(f"{'ok  ' if ok else 'FAIL'} {name}: {said}", flush=True)
        return ok

    def timed(name, make):
        t = time.monotonic()
        try:
            return make()
        finally:
            seconds[name] = round(time.monotonic() - t, 2)

    def new_pool():
        live.append(pools.Pool(workspace=work, log_path=str(root / "worker.log")))
        return live[-1]

    def client(pool):
        return next(iter(pool.clients.values()))

    def item(name, text=SHORT):
        return {"key": name, "text": text, "lang": "en", "seed": 1, "voice": {}, "out": str(out / f"{name}.wav")}

    def speak(pool, plugin, name):
        got = timed(name, lambda: pool.run(plugin, "speak/1", [item(name)]))
        r = got["items"][0]
        heard = look(out / f"{name}.wav") if r.get("ok") else {"error": r.get("error")}
        wrong = faults(heard, SHORT, "en") if r.get("ok") else [heard["error"]]
        check(name, not wrong, wrong or f"{heard['dur']} s of audio in {seconds[name]} s")
        return got

    def give_up():
        print(f"Stopping: {a.minutes:g} minutes are over.", flush=True)
        threading.Timer(60, lambda: os._exit(2)).start()  # whatever is still waiting then ends with this process
        check("within the time limit", False, f"{a.minutes:g} minutes")
        for p in live:
            p.stop_all()

    limit = threading.Timer(a.minutes * 60, give_up)
    limit.daemon = True
    limit.start()
    try:
        reg = registry.load(workspace=work)
        runtime = reg.get("kakapo.transformers")
        if not check("build", runtime.variant is not None and runtime.variant.platforms == ("windows-x86_64",), runtime.variant and runtime.variant.name):
            return 1
        manifest, _ = timed("add", lambda: hub.add(MODEL, work, task="speech"))
        plugin = registry.load(workspace=work).get(manifest.id)
        said = []

        def progress(frac, stage):
            if stage not in said:
                said.append(stage)
                print(f"     {frac:4.0%} {stage}", flush=True)

        timed("set up", lambda: su.set_up(plugin, work, progress=progress))
        check("set up", su.env_ready(plugin, work) and su.weights_ready(plugin, work), f"{seconds['set up']} s")

        pool = new_pool()
        first = speak(pool, plugin, "first line")
        worker = client(pool)
        device, memory, pid = (worker.settings or {}).get("device"), first.get("memory") or {}, worker.proc.pid
        report.update(device=device, worker_memory=memory, gpu_loaded=gpu())
        check("runs on the GPU", device == ("cpu" if a.allow_cpu else "cuda"), device)

        env = Path(pools.default_env_python(plugin))
        numpy = subprocess.run([str(env), "-c", "import numpy; print(numpy.__file__)"], env=config.child_env(), capture_output=True, text=True, timeout=120).stdout.strip()
        check("the worker has its own packages", numpy and Path(numpy).is_relative_to(env.parents[1]), numpy)

        speak(pool, plugin, "second line, same worker")
        check("the worker was reused", client(pool).proc.pid == pid, f"process {pid}")

        ended = []

        def long_run():
            try:
                pool.run(plugin, "speak/1", [item(f"cancelled-{i}") for i in range(LONG)], run_id="long")
                ended.append("finished")
            except protocol.Cancelled:
                ended.append("cancelled")
            except Exception as ex:
                ended.append(f"{type(ex).__name__}: {ex}")

        t = threading.Thread(target=long_run)
        t.start()
        deadline = time.monotonic() + 120
        while t.is_alive() and time.monotonic() < deadline and not (out / "cancelled-1.wav").exists():
            time.sleep(0.02)
        asked = pool.cancel(plugin, "long")
        timed("cancel", lambda: t.join(60))
        made = len(list(out.glob("cancelled-*.wav")))
        check("a request is cancelled part way", asked and ended == ["cancelled"] and 0 < made < LONG, f"{ended}, {made} of {LONG} lines, {seconds['cancel']} s")
        speak(pool, plugin, "line after the cancel")
        check("the cancel kept the model loaded", client(pool).proc.pid == pid, f"process {client(pool).proc.pid}")

        old = client(pool).proc
        timed("stop", lambda: pool.stop_all())
        check("the worker stops", old.poll() is not None, f"exit status {old.poll()}")
        report["gpu_released"] = gpu()
        marks = {f: f.stat().st_mtime_ns for f in root.rglob("model.safetensors")}
        plugin = registry.load(workspace=work).get(manifest.id)
        again = new_pool()
        speak(again, plugin, "line from a new worker")
        check("nothing was downloaded again", marks and marks == {f: f.stat().st_mtime_ns for f in root.rglob("model.safetensors")}, f"{len(marks)} weights file")
    except Exception as ex:
        check("the test ran to its end", False, f"{type(ex).__name__}: {ex}")
    finally:
        limit.cancel()
        for p in live:
            p.stop_all()
        report["passed"] = bool(checks) and all(c["ok"] for c in checks.values())
        for f in out.glob("cancelled-*.wav"):
            f.unlink()
        (root / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
        print(json.dumps({k: v for k, v in report.items() if k != "checks"}, indent=1, ensure_ascii=False))
        print(("Rehearsal passed (no GPU was tested)." if a.allow_cpu else "Passed.") if report["passed"] else "Failed.")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
