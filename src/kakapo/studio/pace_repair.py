"""Preview a tempo change on one saved performance.

Only narration uses the listener's minimum pace. On a verified rushed line,
let the listener compare a slightly slower take. Require a measured change
and the original checks before offering either edit.
"""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

from kakapo import marking
from kakapo.project.artifacts import sha256_file
from kakapo.reviewer.content import rate as speaking_rate
from kakapo.storage import write_json
from kakapo.tts.clip_index import ClipIndex

from .narration import TakeChanged


def _measurement(report):
    return report.get("review", {}).get("evidence", {}).get("pace")


@dataclass(frozen=True)
class PaceEdit:
    unit: str
    rate: float
    goal: float
    factor: float

    @classmethod
    def propose(cls, line, report, targets):
        rushed = (report["status"] == "check" and [item["code"] for item in report["issues"]] == ["rushed"]
                  and "timing" in report["checked"] and report.get("differences") == [])
        narrator = (line.get("label") or line.get("voice")) == "NARRATOR"
        if not rushed and (not targets or not narrator or report["status"] != "pass" or report["issues"]):
            return None
        if report["missing"] or not {"speaker", "transcript"} <= set(report["checked"]):
            return None
        # A tempo edit appends to this exact history. Preserve an incomplete
        # legacy draft and keep the review available without offering an edit.
        history = line.get("takes")
        if history is not None and (not isinstance(history, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("text"), str)
            or not isinstance(row.get("res"), dict) or not isinstance(row["res"].get("path"), str) or not row["res"]["path"]
            for row in history
        )):
            return None
        measure = speaking_rate(line["text"], report["signal"]) if rushed else _measurement(report)
        if (not measure or measure["unit"] == "mixed" or not shutil.which("ffmpeg")
                or not 1.25 <= measure["seconds"] <= report["signal"]["seconds"] <= 30):
            return None
        unit, rate = measure["unit"], measure["rate"]
        goal = (targets or {}).get(unit) if narrator else None
        if rushed:
            # The actual recheck must also clear the timing flag. Reject a
            # conflicting minimum instead of silently slowing below it.
            if goal and goal > rate * .88:
                return None
            return cls(unit, rate, round(rate * .94, 1), .88)
        if not goal or not rate < goal <= rate * 1.20:
            return None
        # Leave one percent for the filter's final partial window. Large
        # changes of delivery need a new reading instead of time compression.
        factor = min(1.20, math.ceil(101 * goal / rate) / 100)
        return cls(unit, rate, goal, factor)

    def reached(self, report):
        measured = _measurement(report)
        if not measured or measured["unit"] != self.unit:
            return False
        return measured["rate"] <= self.goal if self.factor < 1 else measured["rate"] >= self.goal

    def preview(self, root, original, url_of, *, clips=()):
        root = Path(root).resolve()
        source = original.verify(root)
        if source.parent != root / "studio/cache":
            raise TakeChanged
        samples, rate = _faster(source, self.factor)
        record = marking.speech_record(source) if source.name.startswith("sp_") else {}
        model = marking.model_of(source) or original.audio.get("model") or "unknown"
        inputs = list(dict.fromkeys([original.digest, *(record.get("inputs") or [])]))
        edit = dict(kind="rate", factor=self.factor, start=0, end=len(original.line["text"]))
        metadata = dict(plugin=model, inputs=inputs, edit=edit, dur=len(samples) / rate, sample_rate=rate)
        dest = _cache(root, source, original, clips, samples, metadata)
        path = str(dest.relative_to(root))
        label = f"{self.factor:g}×"
        # Match the editor's take history without presenting a tempo filter
        # as an instruction for the generative speech editing model.
        audio = dict(original.audio, path=path, url=url_of(path), dur=metadata["dur"], reached=None,
                     edit={"from": original.audio["path"], "fromText": original.line["text"], "ops": [edit], "label": label})
        history = list(original.line.get("takes") or [])
        for take, title in ((original.audio, ""), (audio, label)):
            if not any(row["res"]["path"] == take["path"] for row in history):
                history.append(dict(res=take, label=title, text=original.line["text"]))
        return dict(original.line, takes=history, res=audio)


def _faster(path, factor):
    """Decode a bounded WAV ourselves. FFmpeg receives samples only, never a user path or media container."""
    with sf.SoundFile(path) as audio:
        rate, channels = audio.samplerate, audio.channels
        if not (1 <= channels <= 2 and 16000 <= rate <= 96000 and 1 <= audio.frames / rate <= 30):
            raise ValueError("Unsupported narration recording")
        data = audio.read(dtype="float32", always_2d=True)
    if not np.isfinite(data).all():
        raise ValueError("Invalid audio")
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
            "-f", "f32le", "-ar", str(rate), "-ac", str(channels), "-i", "pipe:0",
            "-af", f"atempo={factor}", "-f", "f32le", "pipe:1"]
    try:
        process = subprocess.run(args, input=data.astype("<f4", copy=False).tobytes(), capture_output=True, check=True, timeout=15)
    except subprocess.SubprocessError as exc:
        raise ValueError("Could not adjust the narration pace") from exc
    rendered = np.frombuffer(process.stdout, dtype="<f4").reshape(-1, channels)
    # Verify the filter moved the recording in the requested direction.
    moved = len(rendered) < len(data) if factor > 1 else len(rendered) > len(data)
    if not len(rendered) or not moved or abs(len(rendered) - len(data) / factor) > 0.08 * rate:
        raise ValueError("Unexpected tempo result")
    if not np.isfinite(rendered).all() or np.max(np.abs(rendered)) > 1:
        raise ValueError("Invalid tempo output level")
    return rendered, rate


def _cache(root, source, original, clips, samples, record):
    """Reuse only an identical preview. Preserve the voice model and input hashes for withdrawal and export."""
    folder = source.parent
    with tempfile.TemporaryDirectory(dir=folder) as scratch:
        tmp = Path(scratch) / "audio.wav"
        sf.write(tmp, samples, record["sample_rate"], subtype="PCM_24")
        digest = sha256_file(tmp)
        key = hashlib.sha256((digest + json.dumps(record, sort_keys=True)).encode()).hexdigest()
        target = folder / f"sp_pace_{key}.wav"
        try:
            with ClipIndex(root, folder).derivative(source, target.stem, clips):
                original.verify(root)
                if target.is_symlink() or target.with_suffix(".json").is_symlink():
                    raise TakeChanged
                if target.exists():
                    if sha256_file(target) != digest or marking.speech_record(target) != record:
                        raise TakeChanged
                else:
                    write_json(target.with_suffix(".json"), record)
                    tmp.replace(target)
        except FileNotFoundError as ex:
            raise TakeChanged from ex
        return target
