"""Check that Kakapo recommends, sets up and runs the right runtime for this computer: the same script on a Mac, Linux and
Windows. For maintainers. It names no runtime: for each small public model it asks Kakapo which one to use, as the Models
sheet does, and then uses that.

    python -X utf8 scripts/runtimes_check.py --into <a new empty folder>

It says a line with each speaking model, has each listening runtime write it down, and with --music makes a few seconds of music (a download of
several GB). --studio adds Studio's own larger models for an NVIDIA GPU (50 GB of downloads): VoxCPM2 speaks a line in the
first model's voice, Qwen3-ASR and the speaker detector listen to it, one model takes the voice out of it, one changes a
word of it, one translates it, two tell how it sounds, one writes down a line in Chinese, one cleans it up, the
directors answer a question and one makes music. Builds still being tested are included (KAKAPO_PREVIEW_BUILDS=1). --no-gpu acts as a
computer without an NVIDIA GPU. report.json has what was recommended, the times and the results. Exit status 0 only when every check passed."""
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
STUDIO = ("openbmb.voxcpm2", "qwen.qwen3-asr", "nvidia.nemotron3-diarization", "kimberleyjensen.mel-band-roformer",
          "dots.tts-edit", "qwen.qwen3.5-translate", "astar.meralion-ser", "sarulab.utmos22-strong", "funasr.paraformer-zh",
          "kakapo.director-0.8b", "kakapo.director-2b", "acestep.ace-step-1.5", "rikorose.deepfilternet3")
CHINESE = "雨停了，海面又恢复了平静。"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--into", required=True, help="a new or empty folder for the workspace, models and report")
    ap.add_argument("--music", metavar="REPO", help="also make music with this model")
    ap.add_argument("--studio", nargs="*", metavar="ID", help=f"also check Studio's own models: {', '.join(STUDIO)}, or those named")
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
            mine = repo in STUDIO
            name = repo if mine else hub.add(repo, work, task=task)[0].id
            plugin = registry.load(workspace=work).get(name)
            if plugin.variant is None:
                raise hub.HubError(f"{plugin.name} has no build for this computer.")
            row.update(runtime=plugin.variant.env if mine else plugin.manifest.model.runtime, build=plugin.variant.name, backend=plugin.variant.backend)
            su.set_up(plugin, work)
            row["set_up_s"], t = round(time.monotonic() - t, 1), time.monotonic()
            pools.append(pool.Pool(workspace=work, log_path=str(root / f"{name}.log")))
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

    def heard(r, line=LINE, lang="en"):
        words = (r.get("text") or " ".join(s["text"] for s in r.get("segments") or [])).strip()
        report["models"][-1]["heard"] = words
        rate = error_rate(line, words, lang)
        return [f"heard {rate:.0%} wrong: {words!r}"] if rate > 0.15 else []

    def chinese(r):
        said = report["models"][-1]["heard"] = " ".join(s["text"] for s in r["segments"])
        return [] if sum("\u4e00" <= c <= "\u9fff" for c in said) >= 10 else [f"not a Chinese sentence: {said!r}"]

    def scored(r):
        report["models"][-1]["heard"] = r["score"]
        return [] if 2.5 <= r["score"] <= 5 else [f"scored {r['score']}"]

    def answered(r):
        report["models"][-1]["heard"] = r["text"]
        return [] if "lighthouse" in json.loads(r["text"])["building"].lower() else [f"answered {r['text']!r}"]

    config.ensure_ffmpeg()  # as the studio does when it starts
    spoke = {"ok": False}
    print(f"{here}, backends {', '.join(report['backends'])}, GPUs {report['gpus'] or 'none'}", flush=True)
    try:
        for n, repo in enumerate(SPEAKS):
            said = out / f"said {n + 1}.wav"
            spoke = use("speech", repo, "speak/1", {"key": "said", "text": LINE, "lang": "en", "seed": 1, "voice": {}, "out": str(said)},
                        lambda r, said=said: faults(look(said), LINE, "en"))
        if spoke["ok"]:
            for repo in HEARS:
                use("listening", repo, "transcribe/1", {"key": "heard", "audio": str(said), "lang": "en", "words": True}, heard)
            studio = [x for x in STUDIO if a.studio is not None and (not a.studio or x in a.studio)]
            cloned = out / "cloned.wav"
            if STUDIO[0] in studio:
                use("speech", STUDIO[0], "speak/1", {"key": "cloned", "text": LINE, "lang": "en", "seed": 1, "out": str(cloned),
                                                    "voice": {"refs": [{"audio": str(said), "text": LINE}]}}, lambda r: faults(look(cloned), LINE, "en"))
            one = str(cloned if cloned.is_file() else said)
            if STUDIO[1] in studio:
                use("listening", STUDIO[1], "transcribe/1", {"key": "heard", "audio": one, "lang": "en", "words": True}, heard)
            if STUDIO[2] in studio:
                use("speakers", STUDIO[2], "diarize/1", {"key": "who", "audio": one, "max_speakers": None},
                    lambda r: [] if len(r["speakers"]) == 1 and r["turns"] else [f"one voice was heard as {r['speakers']}"])
            if STUDIO[3] in studio:
                stems = {x: str(out / f"{x}.wav") for x in ("speech", "music")}
                use("separating", STUDIO[3], "separate/1", {"key": "stems", "audio": one, "stems": list(stems), "out": stems},
                    lambda r: faults(look(Path(stems["speech"])), LINE, "en"))
            if STUDIO[4] in studio:
                old, new, edited = "lighthouse", "station", out / "edited.wav"
                at = LINE.index(old)
                use("editing", STUDIO[4], "edit_speech/1", {"key": "edited", "audio": one, "text": LINE, "seed": 1, "out": str(edited),
                                                           "edits": [{"kind": "replace", "start": at, "end": at + len(old), "text": new}]},
                    lambda r: faults(look(edited), LINE.replace(old, new), "en"))
            if STUDIO[5] in studio:
                use("translating", STUDIO[5], "translate/1", {"key": "line", "from": "en", "to": "zh", "segments": [{"id": "s1", "text": LINE}]}, chinese)
            if STUDIO[6] in studio:
                use("mood", STUDIO[6], "emotion/1", {"key": "mood", "audio": one},
                    lambda r: [] if abs(sum(r["scores"].values()) - 1) < 0.05 else [f"scores {r['scores']}"])
            if STUDIO[7] in studio:
                use("quality", STUDIO[7], "score_quality/1", {"key": "quality", "audio": one, "start": 0.0, "end": None}, scored)
            if STUDIO[8] in studio:
                line = out / "chinese.wav"
                use("speech", STUDIO[0], "speak/1", {"key": "chinese", "text": CHINESE, "lang": "zh", "seed": 1, "out": str(line),
                                                    "voice": {"refs": [{"audio": str(said), "text": LINE}]}}, lambda r: faults(look(line), CHINESE, "zh"))
                use("listening", STUDIO[8], "transcribe/1", {"key": "heard", "audio": str(line), "lang": "zh", "words": True},
                    lambda r: heard(r, CHINESE, "zh"))
            for name in [x for x in STUDIO[9:11] if x in studio]:
                ask = {"key": "answer", "prompt": f"Read this line and name the building in it: {LINE}", "max_tokens": 200, "schema": {
                    "type": "object", "properties": {"building": {"type": "string"}}, "required": ["building"], "additionalProperties": False}}
                use("directing", name, "chat/1", ask, answered)
            if STUDIO[12] in studio:
                clean = out / "cleaned.wav"
                use("cleaning", STUDIO[12], "enhance/1", {"key": "clean", "audio": one, "out": str(clean)}, lambda r: faults(look(clean)))
        for name in [x for x in (a.music, STUDIO[11] if STUDIO[11] in studio else None) if x]:
            music = out / f"music-{name.rpartition('/')[2]}.wav"
            use("music", name, "music/1", {"key": "music", "prompt": "calm solo piano, slow and warm", "lyrics": None, "dur_s": 12.0, "seed": 0,
                                           "out": str(music)}, lambda r, made=music: faults(look(made)))
    finally:
        limit.cancel()
        for p in pools:
            p.stop_all()
        report["passed"] = spoke["ok"] and all(x["ok"] for x in report["models"])  # everything else follows from the spoken line
        (root / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
        print("Passed." if report["passed"] else "Failed.")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
