"""Check a rendered scene or a directory of scenes in disposable Studio projects."""

from __future__ import annotations

import argparse
import io
import json
import tempfile
import time
from pathlib import Path

import numpy as np
import soundfile as sf

from kakapo.cinematic.dsp import RATE, frames
from kakapo.cinematic.render import audio_digest
from kakapo.project import archive, mixdown
from kakapo.project.artifacts import sha256_file
from kakapo.project.store import ProjectStore


def _cycle(store, pid, report):
    """Run the same approval path as Studio, including current audio and an undo."""
    from kakapo.studio.cinematic_session import SceneSession
    from kakapo.studio.review_session import Reviewer

    project = store.load(pid)
    original, keys = project.to_dict(), store.artifacts.keys()

    def playback(mix):
        out = io.BytesIO()
        sf.write(out, mixdown.mix(mix, store.artifacts).audio, RATE, format="WAV", subtype="PCM_24")
        return out.getvalue()

    session = SceneSession(Reviewer(store))
    options = session.choices(pid)
    brief = {key: options[key] for key in ("revision", "mood", "setting")}
    start = time.monotonic()
    audition, meta = session.request(pid, "preview", brief)
    seconds = time.monotonic() - start
    if meta["blocked"]:
        raise ValueError(f"Mix needs review ({meta['blocked']}).")
    approval = dict(approval=meta["approval"])
    current, _ = session.request(pid, "current", approval)
    if store.load(pid).to_dict() != original or store.artifacts.keys() != keys:
        raise ValueError("A preview changed the project or its assets.")
    if playback(project) != current:
        raise ValueError("The current audition differs from the original mix.")
    cues = [spot for spot in report["effects"] if spot["clip"]]
    if sum(c["source"] == "aligned" for c in cues) != meta["aligned"]:
        raise ValueError("An alignment changed on import.")
    for orig, (effect, at) in zip(cues, meta["effects"], strict=True):
        if orig["effect"] != effect or abs(orig["start_s"] - at) > .0051:
            raise ValueError("A sound moved in the new preview.")
    result = session.request(pid, "apply", approval)
    saved = store.load(pid)
    if playback(saved) != audition:
        raise ValueError("The saved mix differs from the audition.")
    if any(saved.clip(cid).to_dict() != data for cid, data in original["clips"].items()):
        raise ValueError("An existing clip changed.")
    session.request(pid, "undo", dict(approval=result["undo"]))
    if dict(store.load(pid).to_dict(), updated=original["updated"]) != original:
        raise ValueError("Undo failed to restore the original document.")
    return dict(preview_s=round(seconds, 3), layers=meta["layers"], aligned=meta["aligned"],
                preview_margin_db=meta["margin"], approved_pcm_matches=True, undo_restored=True)


def _check_gesture(folder, project, store, effects, rest, region):
    """Check the approved take by itself. A tail from another clip can hide beneath it."""
    cues = [e for e in effects if e["line"] == rest["line"] and e["effect"] == rest["effect"] and e["clip"]]
    if len(cues) != 1:
        raise ValueError("The isolated gesture is missing or ambiguous.")
    clip = project.clip(cues[0]["clip"])
    samples, rate = sf.read(store.artifacts.path(clip.take), dtype="float32", always_2d=True)
    audible = sf.read(folder / "stems/effects.wav", start=region.start, stop=region.stop, dtype="float32")[0]
    lo = frames(cues[0]["start_s"]) - region.start
    if rate != RATE or lo < 0 or lo >= len(audible) or not np.any(audible[lo:]):
        raise ValueError("An isolated effect was muted or mistimed.")
    expected = np.zeros_like(audible)
    count = min(len(samples), len(audible) - lo)
    gain_db = clip.gain_db + project.track(clip.track).gain_db
    expected[lo:lo + count] = samples[:count] * np.float32(10 ** (gain_db / 20))
    if not np.allclose(audible, expected, rtol=0, atol=2 ** -22):
        raise ValueError("Another sound crossed an isolated effect.")


def verify(folder, result, *, preview=False):
    if (result["training_allowed"] is not False or result["review"]["contract"] != "review/1"
            or sha256_file(folder / "cinematic.wav") != result["sha256"]
            or sha256_file(folder / "standard.wav") != result["standard_sha256"]):
        raise ValueError("Changed audio or missing evaluation policy.")
    with tempfile.TemporaryDirectory() as scratch:
        store = ProjectStore(scratch)
        project = store.load(archive.read(folder / "scene.vsproj", store, store.artifacts))
        rendered = mixdown.mix(project, store.artifacts).audio
        if audio_digest(rendered) != result["mix_digest"]:
            raise ValueError("An imported clip changed.")
        for line in result["timeline"]:
            if sha256_file(store.artifacts.path(project.clip(line["clip"]).take)) != line["take"]:
                raise ValueError("A source file changed.")
        dialogue = next(t for t in project.tracks if t.kind == "dialogue")
        store.change_track(project.id, dialogue.id, solo=True)
        solo = mixdown.mix(store.load(project.id), store.artifacts).audio
        expected, _ = sf.read(folder / "standard.wav", dtype="float32")
        if np.max(abs(solo - expected)) > 2 ** -22:
            raise ValueError("Solo differs from the traditional mix.")
        store.change_track(project.id, dialogue.id, solo=False)
        restored = mixdown.mix(store.load(project.id), store.artifacts).audio
        if not np.array_equal(rendered, restored):
            raise ValueError("Unsolo failed to restore the scored mix.")
        music = sf.read(folder / "stems/music.wav", dtype="float32")[0]
        ambience = sf.read(folder / "stems/ambience.wav", dtype="float32")[0]
        dry_lines = {row["id"]: row for row in result["timeline"]}
        for rest in result["breaks"]:
            row = dry_lines[rest["line"]]
            region = slice(frames(row["start_s"]), frames(row["end_s"]))
            # Earlier project reports recorded only a river flag.
            exposed = rest.get("ambience") or rest.get("river")
            muted = set(rest.get("muted", ["music", "effects"] if exposed else ["music", "effects", "ambience"]))
            if "music" in muted and np.any(music[region]):
                raise ValueError("A requested pause was lost.")
            if "effects" in muted and np.any(sf.read(folder / "stems/effects.wav", start=region.start,
                                                      stop=region.stop, dtype="float32")[0]):
                raise ValueError("An effect crossed a protected passage.")
            if rest.get("effect"):
                _check_gesture(folder, project, store, result["effects"], rest, region)
            if "ambience" in muted and np.any(ambience[region]):
                raise ValueError("Room tone crossed a protected passage.")
            if {"music", "ambience", "effects"} <= muted and not np.array_equal(solo[region], rendered[region]):
                raise ValueError("The dialogue-only passage changed.")
            if exposed and not np.any(ambience[region]):
                raise ValueError("A requested environmental sound was muted.")
        if preview:
            del music, ambience, rendered, restored, solo, expected
            return _cycle(store, project.id, result)


def inspect(root):
    folders = [root] if (root / "scene.vsproj").is_file() else sorted(p.parent for p in root.glob("*/scene.vsproj"))
    if not folders:
        raise ValueError("No scored scenes here.")
    for folder in folders:
        report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
        checked = verify(folder, report, preview=True)
        yield dict(scene=folder.name, seconds=report["seconds"], **checked)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("scenes", type=Path)
    for item in inspect(cli.parse_args().scenes):
        print(json.dumps(item, allow_nan=False), flush=True)
