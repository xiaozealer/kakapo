"""The test suite run in parallel: one pytest per test file, as many at once as this computer has cores.

    .venv/bin/python scripts/test.py                       # every test file, -j the number of cores
    .venv/bin/python scripts/test.py -j 4 tests/test_books.py tests/test_design.py
    .venv/bin/python scripts/test.py --backend both -x     # as on a Mac, then as on Linux; stop at the first failure
    .venv/bin/python scripts/test.py -- -k narration       # anything after -- goes to every pytest

Use a separate process per file and start the slowest files first. Keep parameterized cases
together so that each worker imports the application and collects the file only once.
Only pytest is needed. Exit status is 0 when every file passed and 1 otherwise."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TIMES = Path(tempfile.gettempdir()) / "kakapo-test-times.json"
NO_TESTS = 5  # pytest's exit status when a file has no test to run (all deselected by -k, say)
ONE_THREAD = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS")


def test_files(paths) -> list[Path]:
    out = []
    for p in paths or [ROOT / "tests"]:
        p = Path(p).resolve()
        out += sorted(p.glob("test_*.py")) if p.is_dir() else [p]
    return out


def read_times() -> dict:
    try:
        return {k: v for k, v in json.loads(TIMES.read_text()).items() if "::" not in k}
    except (OSError, ValueError):
        return {}


def counts(xml: Path) -> dict:
    """{tests, failures, errors, skipped} from a file's JUnit report (all 0 when there is none)."""
    out = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    try:
        root = ET.parse(xml).getroot()
    except (OSError, ET.ParseError):
        return out
    for suite in [root] if root.tag == "testsuite" else root.iter("testsuite"):
        for k in out:
            out[k] += int(suite.get(k) or 0)
    return out


class Run:
    def __init__(self, jobs: int, extra: list[str], env: dict, stop_on_failure: bool, out_dir: Path):
        self.jobs, self.extra, self.env, self.stop_on_failure, self.out_dir = jobs, extra, env, stop_on_failure, out_dir
        self.stopped = threading.Event()
        self.procs: set[subprocess.Popen] = set()
        self.lock = threading.Lock()

    def one(self, i: int, file: Path) -> dict:
        if self.stopped.is_set():
            return {"skipped_run": True}
        xml = self.out_dir / f"{i}.xml"
        # Concurrent pytest processes otherwise race to remove the shared pytest-current symlink.
        cmd = [sys.executable, "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider",
               f"--junitxml={xml}", str(file), *self.extra, f"--basetemp={self.out_dir / str(i)}"]
        # Each parallel worker can reuse its own cache without racing another Numba compiler.
        cache = self.out_dir / "numba" / str(threading.get_ident())
        env = {**self.env, "NUMBA_CACHE_DIR": str(cache)}
        t0 = time.time()
        p = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        with self.lock:
            self.procs.add(p)
        out, _ = p.communicate()
        with self.lock:
            self.procs.discard(p)
        ok = p.returncode in (0, NO_TESTS)
        if not ok and self.stop_on_failure:
            self.stopped.set()
        return {"file": file, "ok": ok, "code": p.returncode, "secs": time.time() - t0, "out": out, **counts(xml)}

    def kill(self):
        with self.lock:
            for p in self.procs:
                p.kill()


def show(x: dict) -> str:
    return str(x["file"].relative_to(ROOT))


def run(files: list[Path], jobs: int, extra: list[str], backend: str | None, stop_on_failure: bool) -> tuple[bool, dict]:
    times = read_times()
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "src"), str(ROOT / "sdk" / "conformance"), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
    for k in ONE_THREAD:  # each process uses one core for its maths, so the processes do not fight over them
        env.setdefault(k, "1")
    if backend:
        env["KAKAPO_BACKEND"] = backend
    label = f" ({backend})" if backend else ""
    t0, done, results = time.time(), 0, []
    # the longest first, so no long one starts last; one not timed yet before all of them
    order = sorted(files, key=lambda f: -times.get(f.name, float("inf")))
    with tempfile.TemporaryDirectory(prefix="kakapo-tests-") as d:
        r = Run(jobs, extra, env, stop_on_failure, Path(d))
        pool = ThreadPoolExecutor(max_workers=jobs)
        try:
            futures = [pool.submit(r.one, i, u) for i, u in enumerate(order)]
            for fut in as_completed(futures):
                x = fut.result()
                if x.get("skipped_run"):
                    continue
                done += 1
                results.append(x)
                mark = "ok  " if x["ok"] else "FAIL"
                print(f"[{done:>3}/{len(order)}]{label} {mark} {x['secs']:6.1f}s  {show(x)}", flush=True)
        except KeyboardInterrupt:
            r.stopped.set()
            r.kill()
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        pool.shutdown()
    for x in results:
        times[x["file"].name] = round(x["secs"], 2)
    try:
        TIMES.write_text(json.dumps(times, indent=1, sort_keys=True))
    except OSError:
        pass
    failed = [x for x in results if not x["ok"]]
    for x in failed:
        print(f"\n===== {show(x)}{label} (exit {x['code']}) =====\n{x['out'].rstrip()}", flush=True)
    total = {k: sum(x[k] for x in results) for k in ("tests", "failures", "errors", "skipped")}
    passed = total["tests"] - total["failures"] - total["errors"] - total["skipped"]
    work = sum(x["secs"] for x in results)
    process_errors = sum(not (x["failures"] or x["errors"]) for x in failed)
    print(f"\n{label.strip() or 'tests'}: {passed} passed (subtests counted), {total['skipped']} skipped, {total['failures']} failed, {total['errors']} errors "
          + (f"({process_errors} pytest process failures) " if process_errors else "")
          + f"in {time.time() - t0:.1f}s ({len(results)} runs of {len(files)} files, {min(jobs, len(order))} at once, {work:.0f}s of work)"
          + (f"; stopped after the first failure, {len(order) - len(results)} not run" if r.stopped.is_set() else ""), flush=True)
    return not failed, total


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    extra = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(description="Run the test files in parallel, one pytest per file.")
    ap.add_argument("paths", nargs="*", help="test files or folders (default: tests/)")
    ap.add_argument("-j", "--jobs", type=int, default=os.cpu_count() or 1, help="files at once (default: the number of cores)")
    ap.add_argument("--backend", choices=("mlx", "cuda", "both"), help="KAKAPO_BACKEND for the run; both: mlx, then cuda")
    ap.add_argument("-x", "--exitfirst", action="store_true", help="start no more files once one has failed")
    a = ap.parse_args(argv)
    files = test_files(a.paths)
    if not files:
        print("no test files found", file=sys.stderr)
        return 1
    jobs = max(1, a.jobs)
    ok = True
    for backend in (("mlx", "cuda") if a.backend == "both" else (a.backend,)):
        good, _ = run(files, jobs, extra, backend, a.exitfirst)
        ok = ok and good
        if not good and a.exitfirst:
            break
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
