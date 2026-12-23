"""Parity of the chapter's line Edit: the old direct path (bb3ccde: edit/dots.py's EditEngine and its legacy worker) and
the new one (services/edit.py: the dots.tts-edit plugin's worker in a pool) on the same recording, words, edits and
seed, on the real model. Prints what differs; exits 1 when the audio or the words said differ, 0 when they are the same.

    .venv/bin/python scripts/parity/edit.py --out /tmp/parity-edit --audio take.wav --text "To be or not to be." \
        --edits '[{"kind": "emotion", "start": 0, "end": 5, "type": "sad", "level": 2}]' [--seed 7] [--steps 32] \
        [--instructions '<emo type="sad" level="2">To be</emo> or not to be.' ...] [--enhance] [--clips a.wav b.wav]

The models and environments are the studio's, as the environment gives them (KAKAPO_WORKSPACE, KAKAPO_MODELS,
KAKAPO_SPEECH_WEIGHTS, KAKAPO_DOTS_MLX_PYTHON / KAKAPO_DOTS_PYTHON, KAKAPO_BACKEND): the old path
picks its worker by the backend as it always did, the new one the plugin's variant for this computer. Everything
written goes under --out: the old source tree (git archive of bb3ccde), each path's own workspace (its edit cache,
worker logs, the pool's scratch folders) and the two results. Run it from the repository (it needs git and bb3ccde).
"""
import argparse
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

OLD = "bb3ccde"
REPO = Path(__file__).resolve().parents[2]

OLD_RUN = r'''
import json, sys
from kakapo.edit.dots import EditEngine
a = json.loads(sys.argv[1])
ed = EditEngine(root=a["root"], idle_unload_s=0)
try:
    r = ed.edit(a["audio"], a["text"], a["edits"], a["enhance"], a["options"], use_cache=False, instructions=a["instructions"],
                speaker_audio=a["clips"])
finally:
    ed.close()
print("RESULT " + json.dumps({k: r[k] for k in ("path", "target_text", "instruction", "use_xvector", "passes")}, ensure_ascii=False))
'''


def old_tree(out):
    """The source tree at bb3ccde under out/old (src/kakapo only), extracted once."""
    dest = out / "old"
    if not (dest / "src" / "kakapo" / "edit" / "dots.py").exists():
        dest.mkdir(parents=True, exist_ok=True)
        tar = out / "old.tar"
        with open(tar, "wb") as f:
            subprocess.run(["git", "-C", str(REPO), "archive", "--format=tar", OLD, "src/kakapo"], check=True, stdout=f)
        with tarfile.open(tar) as t:
            t.extractall(dest, filter="data")
        tar.unlink()
    return dest / "src"


def run_old(a, out):
    src = old_tree(out)
    root = out / "old_ws"
    root.mkdir(parents=True, exist_ok=True)
    args = {"root": str(root), "audio": a.audio, "text": a.text, "edits": a.edits, "enhance": a.enhance, "options": a.options,
            "instructions": a.instructions or None, "clips": a.clips or None}
    env = dict(os.environ, PYTHONPATH=str(src))  # the old package, whole: its config, worker client and workers
    p = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(src)!r})\n" + OLD_RUN, json.dumps(args)],
                       env=env, capture_output=True, text=True, cwd=str(out))
    sys.stderr.write(p.stderr[-4000:])
    line = next((x for x in p.stdout.splitlines() if x.startswith("RESULT ")), None)
    if p.returncode or line is None:
        raise SystemExit(f"the old path failed (exit {p.returncode}); its worker's log is in {root}/work")
    return json.loads(line[len("RESULT "):])


def run_new(a, out):
    sys.path.insert(0, str(REPO / "src"))
    from kakapo.runtime import registry
    from kakapo.runtime.pool import Pool
    from kakapo.services.edit import EditService

    root = out / "new_ws"
    root.mkdir(parents=True, exist_ok=True)
    pool = Pool(workspace=root, make_room=False)  # its log, settings and scratch folders under --out; the weights are the studio's
    ed = EditService(root, pool=pool, registry=registry.load(), installed=lambda p: True, idle_unload_s=0)
    try:
        r = ed.edit(a.audio, a.text, a.edits, a.enhance, a.options, use_cache=False, instructions=a.instructions or None,
                    speaker_audio=a.clips or None)
    finally:
        pool.stop_all()
    print(f"new path: {ed.plugin().id} variant {ed.plugin().variant.name}, log {pool.log_path}")
    return {k: r[k] for k in ("path", "target_text", "instruction", "use_xvector", "passes")}


def compare(old, new):
    import numpy as np
    import soundfile as sf

    x, sx = sf.read(old["path"], dtype="int16", always_2d=True)
    y, sy = sf.read(new["path"], dtype="int16", always_2d=True)
    problems = [f"{k}: old {old[k]!r}, new {new[k]!r}" for k in ("target_text", "instruction", "use_xvector", "passes") if old[k] != new[k]]
    if (sx, x.shape) != (sy, y.shape):
        problems.append(f"audio: old {x.shape[0]} samples at {sx} Hz, new {y.shape[0]} at {sy} Hz")
    else:
        d = np.abs(x.astype(np.int32) - y.astype(np.int32))
        if d.max():
            problems.append(f"audio: largest difference {int(d.max())} of 32767, {int((d > 0).sum())} of {d.size} samples differ")
    return problems


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", required=True, help="the folder everything is written to")
    ap.add_argument("--audio", required=True, help="the take to edit (a wav, at most 40 s)")
    ap.add_argument("--text", required=True, help="the words it says, exactly")
    ap.add_argument("--edits", default="[]", help="edit_speech/1 edits as JSON")
    ap.add_argument("--instructions", action="append", default=[], help="an instruction in the model's tags, one per pass (instead of edits)")
    ap.add_argument("--enhance", action="store_true")
    ap.add_argument("--seed", type=int, default=20260414)
    ap.add_argument("--steps", type=int, default=32)
    ap.add_argument("--clips", nargs="*", default=[], help="recordings of the voice for speaker guidance (MLX only)")
    a = ap.parse_args()
    if not (os.environ.get("KAKAPO_WORKSPACE") or os.environ.get("KAKAPO_MODELS")):
        raise SystemExit("set KAKAPO_WORKSPACE (or KAKAPO_MODELS): the old tree is not in the repository, so it "
                         "would not find the studio's models and environments by itself")
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    a.audio = str(Path(a.audio).resolve())
    a.clips = [str(Path(c).resolve()) for c in a.clips]
    a.edits = json.loads(a.edits)
    a.options = {"seed": a.seed, "num_steps": a.steps}
    old = run_old(a, out)
    print(f"old path: {old['path']}")
    new = run_new(a, out)
    print(f"new path: {new['path']}")
    problems = compare(old, new)
    for p in problems:
        print("DIFFERS " + p)
    print("same audio and words" if not problems else f"{len(problems)} difference(s)")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
