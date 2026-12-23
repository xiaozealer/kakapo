"""Import original video and playable audio into a project, independent of HTTP."""
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import soundfile as sf

from kakapo import config
from kakapo.project.model import ProjectError
from kakapo.project.store import start_time

LOSSLESS = {"flac", "alac", "wavpack", "ape", "tta", "mlp", "truehd"}


def import_file(store, pid, stream, filename, *, track=None, start_s=None, validate=None):
    """Decode outside the project lock. A reviewed import checks the revision before decoding and again on commit."""
    project = store.load(pid)  # refuse a missing project before processing the upload
    start_s = None if start_s in (None, "") else start_time(start_s)
    if validate:
        validate(project, None, start_s)
    name = os.path.basename(filename or "audio") or "audio"
    audio, video = store_media(store, stream, name)
    with store.lock:
        if validate:
            validate(store.load(pid), video, start_s)
        project, clip = store.attach_media(pid, name, audio, video, track=track, start_s=start_s)
    result = {"clip": store.view(project)["clips"][clip.id] if clip else None, "artifact": store.artifacts.record(audio or video)}
    if video:
        result["reference"] = project.reference
    return result


def store_media(store, stream, name, *, audio_only=False):
    """Decode uploaded media without inserting a clip or keeping video for a voice reference."""
    tmp_root = store.workspace / "studio" / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=tmp_root) as folder:
        src = Path(folder) / ("upload" + _safe_ext(name))
        with src.open("wb") as f:
            shutil.copyfileobj(stream, f)
        if not src.stat().st_size:
            raise ProjectError(f"{name} is empty.")
        return _store_streams(store.artifacts, src, name, audio_only=audio_only)


def _store_streams(artifacts, src, name, *, audio_only=False):
    kind, streams = _probe(src)
    if kind == "wav":
        return artifacts.put(src, ext="wav", name=name, origin="imported", move=True), None
    video = artifacts.put(src, name=name, origin="imported") if kind == "video" and not audio_only else None
    wav = src.with_name("audio.wav")
    if not _convert(src, wav, streams, has_video=kind == "video"):
        if video:
            return None, video
        raise ProjectError(f"{name} is not audio that can be read.")
    audio = artifacts.put(wav, ext="wav", name=Path(name).stem + ".wav", origin="imported", inputs=[video] if video else [], move=True)
    return audio, video


def _safe_ext(name):
    ext = os.path.splitext(name)[1].lower()
    return ext if 1 < len(ext) <= 9 and ext[1:].isalnum() else ""


def _probe(path):
    """Classify the upload and retain stream metadata so conversion needs no second probe."""
    try:
        if sf.info(path).format == "WAV":
            return "wav", []
    except Exception:
        pass
    info = _ffprobe(path)
    streams = info.get("streams") or []
    fmt = str((info.get("format") or {}).get("format_name", ""))
    if fmt == "tty" or "image2" in fmt or fmt.endswith("_pipe"):  # text read as a terminal capture, or a still picture
        return "audio", streams
    if any(s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic") for s in streams):
        return "video", streams
    return "audio", streams


def _ffprobe(path) -> dict:
    config.ensure_ffmpeg()
    if not shutil.which("ffprobe"):
        return {}
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
                           capture_output=True, text=True, timeout=120)
        return json.loads(r.stdout or "{}") if r.returncode == 0 else {}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}


def _convert(src, wav, streams, has_video=False) -> bool:
    """The first audio stream of src as WAV at its own rate and channels: 24-bit from a lossless source deeper than 16,
    16-bit otherwise. False when there is no audio or ffmpeg cannot read it."""
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    if has_video and not audio:
        return False
    codec = "pcm_s16le"
    if audio:
        a = audio[0]
        bits = int(a.get("bits_per_raw_sample") or a.get("bits_per_sample") or 0)
        lossless = a.get("codec_name") in LOSSLESS or str(a.get("codec_name", "")).startswith("pcm_")
        if lossless and bits > 16:
            codec = "pcm_s24le"
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-map", "0:a:0", "-vn",
                            "-map_metadata", "-1", "-fflags", "+bitexact", "-flags:a", "+bitexact", "-c:a", codec, wav],
                           capture_output=True, text=True)
    except FileNotFoundError:
        return False
    return r.returncode == 0 and os.path.isfile(wav) and os.path.getsize(wav) > 44
