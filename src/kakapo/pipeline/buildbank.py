"""Audiobook recordings -> a new voice bank, end to end (`kakapo buildbank`; the studio's "Build from an audiobook").

For recordings in which one narrator performs every character. The ordinary audiobook steps run, each in a child process
of the environment it needs, in a scratch workspace (studio/builds/<name>/ inside the workspace), so the workspace's own
audiobook files are never touched; the bank they build is then made the voice bank <name> (tts/banks.py):

  transcribe   ingest                     speech recognition and a voice print per sentence
  cast         tag                        LLM: the characters, their aliases, who says each sentence
  voices       voices                     the distinct voices and the audio worth cleaning (--clips_per_voice N: at most N turns per voice)
  music        separate --bank_only       background music removed from the turns that can become bank clips (the music-removal plugin's worker)
  clips        bank                       the clean clips checked, the bank
  measure      moods, quality, delivery   what the director and the clip choice use
  names        lexicon                    how the narrator says names written in Latin letters (optional: a failure is reported, not fatal)
  cards        cards                      LLM: a card per voice, for automatic casting (optional in the same way)

A finished step is remembered, so the same command again (same --name, no files needed) continues after a stop or a
failure. The scratch workspace is deleted once the bank exists (--keep leaves it).
Progress goes to stdout as `@@ {json}` lines (stage, frac, msg; the last one has done=true), like `kakapo addvoice`.

Usage: kakapo buildbank --name 新书 audio/*.mp3          then choose the bank in the studio, or KAKAPO_BANK=新书
"""
import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time

from kakapo import config
from kakapo.tts import banks

AUDIO = (".mp3", ".m4a", ".m4b", ".wav", ".flac", ".ogg", ".opus", ".aac", ".wma", ".mp4")
# (key, what the user reads, share of the time, [(environment, command line)], optional). Shares from the 25-hour book
# (a 25-hour book, timed on an M3 Max: docs/VERIFIED.md) with the 2026-12-02 models: recognition by Qwen3-ASR
# + aligner about 62 min, the LLM about 91, music removal (bank turns, Mel-Band RoFormer in MLX) about 15, the clip check
# with Qwen's texts about 10, the rest a few minutes: about 3 hours in all.
STEPS = [
    ("transcribe", "speech recognition", 33, [("pipeline", ["ingest", "--prefix", "ep"])], False),
    ("cast", "finding the characters (LLM)", 45, [("pipeline", ["tag"])], False),
    ("voices", "choosing the voices", 1, [("pipeline", ["voices"])], False),
    ("music", "removing background music", 9, [("pipeline", ["separate", "--bank_only"])], False),
    ("clips", "checking the clips", 6, [("pipeline", ["bank"])], False),
    ("measure", "moods, quality and delivery", 2, [("pipeline", ["moods"]), ("pipeline", ["quality"]), ("pipeline", ["delivery"])], False),
    ("names", "how names are said", 1, [("pipeline", ["lexicon"])], True),
    ("cards", "voice cards (LLM)", 3, [("pipeline", ["cards"])], True),
]
_child = {"proc": None}


def emit(**msg):
    print("@@ " + json.dumps(msg, ensure_ascii=False), flush=True)


def scratch(root, name):
    return os.path.join(root, "studio/builds", name)


def natural(path):
    """Sort key that orders 2.mp3 before 10.mp3."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", os.path.basename(path))]


def prepare(root, name, files):
    """The scratch workspace of a build, with the recordings linked in as audio/001.ext, 002.ext, ... (the transcribe step
    names episodes by the number in the file name). Without files: the workspace of an earlier run of the same name."""
    ws = scratch(root, name)
    listed = os.path.join(ws, "inputs.json")
    if files:
        files = sorted((os.path.abspath(f) for f in files), key=natural)
        missing = [f for f in files if not os.path.isfile(f)]
        if missing:
            raise ValueError(f"no such file: {missing[0]}")
        if os.path.exists(listed):
            with open(listed) as f:
                if json.load(f) != files:
                    raise ValueError(f"a build named {name} was started with other recordings; run it without files to continue it, or delete {ws}")
        os.makedirs(os.path.join(ws, "audio"), exist_ok=True)
        for k, src in enumerate(files, 1):
            dst = os.path.join(ws, "audio", f"{k:03d}{os.path.splitext(src)[1].lower()}")
            if not os.path.lexists(dst):
                os.symlink(src, dst)
        with open(listed, "w") as f:
            json.dump(files, f, ensure_ascii=False, indent=1)
    elif not os.path.exists(listed):
        raise ValueError(f"no build named {name} to continue: give the recordings")
    return ws, sorted(os.path.join(ws, "audio", f) for f in os.listdir(os.path.join(ws, "audio")))


def pythons():
    return {"pipeline": config.pipeline_python()}


def environments():
    """The settings that name this workspace's environments, for a step run in another workspace."""
    return {"KAKAPO_PIPELINE_PYTHON": config.pipeline_python(), "KAKAPO_SPEECH_PYTHON": config.worker_python("speech"),
            "KAKAPO_VOXCPM_PYTHON": config.voxcpm_python(), "KAKAPO_SEPARATE_PYTHON": config.separate_python(),
            "KAKAPO_DOTS_PYTHON": config.dots_python(), "KAKAPO_DOTS_MLX_PYTHON": config.dots_mlx_python()}


def run(cmd, env, on_line):
    """Run one step; every line it prints goes to on_line. Returns its exit code."""
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, errors="replace") as p:
        _child["proc"] = p
        try:
            for line in p.stdout:
                on_line(line.rstrip())
        finally:
            _child["proc"] = None
    return p.returncode


def build(name, files=(), keep=False, steps=STEPS, runner=run, unload_llm=None, log=print, clips_per_voice=0):
    """Run the steps that are not done yet and make the bank. Returns {bank, voices, clips, secs, warnings}.
    clips_per_voice > 0: a voice with more turns than that keeps its cleanest ones across its range (voices --bank_per_voice).
    runner, unload_llm: replaced in tests. Raises ValueError for bad input and RuntimeError when a step fails."""
    root = str(config.workspace())
    if not banks.valid_name(name):
        raise ValueError("a bank name is 1-40 letters, digits, spaces, dots, dashes or underscores")
    if name in banks.names(root):
        raise ValueError(f"there is already a bank named {name}")
    t0 = time.time()
    ws, audio = prepare(root, name, files)
    # the steps run in the scratch workspace but use this workspace's environments: the environments the plugins' workers
    # run in (their `env`: models.ENV_HOMES) are found relative to the workspace, so each is named here, as pythons()
    # names the steps' own (the recogniser and the music remover would else not be set up there)
    env = dict(config.child_env(), KAKAPO_WORKSPACE=ws, **environments())
    env.pop("KAKAPO_BANK", None)
    done_dir = os.path.join(ws, ".done")
    os.makedirs(done_dir, exist_ok=True)
    total, before, warnings = sum(s[2] for s in steps), 0, []
    for key, label, weight, commands, optional in steps:
        frac = round(0.02 + 0.93 * before / total, 3)
        before += weight
        if os.path.exists(os.path.join(done_dir, key)):
            continue
        emit(stage=label, frac=frac, msg="")
        last = {"t": 0.0, "lines": []}

        def on_line(line, frac=frac, label=label, last=last):
            if not line:
                return
            log(line)
            last["lines"] = (last["lines"] + [line])[-8:]
            if time.time() - last["t"] > 1.0:  # the step's latest line, as a sign of life
                last["t"] = time.time()
                emit(stage=label, frac=frac, msg=line[-120:])

        failed = None
        for where, argv in commands:
            if argv[0] == "voices" and clips_per_voice > 0:
                argv = [*argv, "--bank_per_voice", str(clips_per_voice)]
            cmd = [pythons()[where], "-m", "kakapo.cli", *argv, *(audio if argv[0] == "ingest" else [])]
            code = runner(cmd, env, on_line)
            if code != 0:
                # the step's own "error: ..." line when it said one (a job no plugin can make here: the user's sentence,
                # which the page then translates inside this text), else its last lines
                said = [x[7:] for x in last["lines"] if x.startswith("error: ")]
                failed = f"{argv[0]} stopped with exit code {code}: " + (said[-1] if said else " | ".join(last["lines"][-3:]))
                break
        if key == "cast":
            (unload_llm or _unload_llm)()  # free the LLM's memory before the GPU steps
        if failed and optional:
            warnings.append(f"{label}: {failed}")
            log(f"warning: {failed}")
        elif failed:
            raise RuntimeError(f"{label}: {failed}")
        else:
            open(os.path.join(done_dir, key), "w").close()
    emit(stage="saving the bank", frac=0.96, msg="")
    made = banks.from_workspace(root, ws, name)
    if not keep:
        shutil.rmtree(ws, ignore_errors=True)
    return {"bank": name, **made, "secs": round(time.time() - t0, 1), "warnings": warnings}


def _unload_llm():
    from kakapo import llm

    try:
        llm.unload()
    except Exception as ex:  # the LLM is someone else's process: never fail a build over it
        print(f"could not unload the LLM: {ex}", flush=True)


def _stop(signum, frame):
    p = _child["proc"]
    if p is not None and p.poll() is None:
        p.terminate()
    raise SystemExit(130)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kakapo buildbank", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", help="the audiobook's audio files, or folders of them (none: continue the build of this name)")
    ap.add_argument("--name", required=True, help="name of the new voice bank")
    ap.add_argument("--keep", action="store_true", help="keep the scratch workspace (transcripts, cleaned audio) after the bank is made")
    ap.add_argument("--clips_per_voice", type=int, default=0, help="clean at most this many turns per voice, its cleanest across its range of pace and pitch "
                    "(0 = all; 80 halves the audio to clean on a 25 h book; not yet checked by ear against a full bank)")
    args = ap.parse_args(argv)
    files = []
    for f in args.files:  # a folder stands for the audio files in it
        f = os.path.abspath(f)
        files += [os.path.join(f, x) for x in os.listdir(f) if x.lower().endswith(AUDIO)] if os.path.isdir(f) else [f]
    config.enter_workspace()
    signal.signal(signal.SIGTERM, _stop)
    try:
        r = build(args.name.strip(), files, args.keep, clips_per_voice=args.clips_per_voice)
    except (ValueError, RuntimeError) as ex:
        print(f"error: {ex}", file=sys.stderr, flush=True)
        return 2
    emit(done=True, **r)
    print(f"voice bank {r['bank']}: {r['voices']} voices, {r['clips']} clips in {r['secs'] / 60:.1f} min"
          + ("".join(f"\n  note: {w}" for w in r["warnings"])), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
