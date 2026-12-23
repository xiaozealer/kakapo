"""Bounded local audio processing. The audition and the review decode the actual finished export."""
from __future__ import annotations

import io
import math
import shutil
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import soundfile as sf

from kakapo import config, recording_review
from kakapo.reviewer import Review
from kakapo.reviewer.mastering import _metric

from .intent import VIDEO, Problem
from .storage import SPACE_FLOOR, checkpoint, snapshot, stamp, unchanged

# Force an individual demuxer. A renamed playlist, subtitle or URL cannot select its own input mechanism.
DEMUX = {
    "wav": "wav", "flac": "flac", "aif": "aiff", "aiff": "aiff", "caf": "caf",
    "mp3": "mp3", "aac": "aac", "m4a": "mov", "m4b": "mov", "ogg": "ogg", "oga": "ogg",
    "opus": "ogg", "mov": "mov", "mp4": "mov", "mkv": "matroska", "webm": "matroska",
}
CODEC = {
    "mp3": ["libmp3lame", "-q:a", "2"], "wav": ["pcm_s24le"], "flac": ["flac"],
    "webm": ["libopus", "-b:a", "160k"], "mkv": ["flac"],
    **{ext: ["aac", "-b:a", "192k"] for ext in ("mp4", "mov", "m4a")},
}
METER = "ebur128=peak=true:framelog=verbose"
EXCERPT = 30
MAX_WAV = 3 * 1024**3


@dataclass
class Render:
    source: Path
    before: Path
    after: Path
    output: Path
    rate: int
    channels: int
    video: bool
    report: dict
    review: list[str]
    files: dict

    def check(self):
        for path, expected in self.files.items():
            unchanged(path, expected)

    def audition(self, which):
        path = self.before if which == "original" else self.after
        unchanged(path, self.files[path])
        with sf.SoundFile(path) as recording:
            samples = recording.read(EXCERPT * recording.samplerate, dtype="float32")
            data = io.BytesIO()
            sf.write(data, samples, recording.samplerate, format="WAV", subtype="PCM_16")
            return data.getvalue()


def _run(source, args, stop, *, meter=False):
    checkpoint(stop)
    if not shutil.which("ffmpeg"):
        raise Problem("FFmpeg is unavailable on this Mac.", "这台 Mac 上没有可用的 FFmpeg。")
    demux = DEMUX[source.suffix[1:]]
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-loglevel", "info" if meter else "error",
               "-xerror", "-threads", "1", "-filter_threads", "1", "-protocol_whitelist", "file",
               "-f", demux, "-i", str(source), "-map", "0:a:0", "-map_metadata", "-1", "-map_chapters", "-1", *args]
    tail = deque(maxlen=3)
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as process:
        reader = threading.Thread(target=tail.extend, args=(iter(lambda: process.stderr.read(4096), b""),), daemon=True)
        reader.start()
        deadline = time.monotonic() + 3600
        try:
            while process.poll() is None:
                checkpoint(stop)
                if time.monotonic() > deadline:
                    raise Problem("Processing this file timed out.", "处理此文件超时。")
                if shutil.disk_usage(source.parent).free < SPACE_FLOOR:
                    raise Problem("Free up space for temporary audio.", "请腾出空间以存放临时音频。")
                try:
                    process.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if process.poll() is None:
                process.kill()
            reader.join()
        checkpoint(stop)
        if process.returncode:
            raise Problem("Cannot read or encode this recording. Check its audio stream and format.",
                          "无法读取或编码此录音。请检查音轨及格式。")
    if meter:
        summary = b"".join(tail).rpartition(b"Summary:")[2].decode("utf-8", errors="replace")
        level = _metric(summary, "I", "LUFS")
        peak = _metric(summary, "Peak", "dBFS")
        return dict(integrated_lufs=level if level is not None and level > -70 else None, true_peak_dbtp=peak)


def _decode(source, wav, stop, *, video=False):
    # WAV has no presentation timestamps. Render both takes on the movie clock
    # so opening a project or switching takes cannot erase an initial A/V offset.
    measure = "aresample=first_pts=0," + METER if video else METER
    levels = _run(source, ["-af", measure, "-c:a", "pcm_s24le", "-fs", str(MAX_WAV + 1_000_000), wav], stop, meter=True)
    if wav.stat().st_size > MAX_WAV:
        raise Problem("Choose a shorter recording.", "请选择较短的录音。")
    info = sf.info(wav)
    if info.channels not in (1, 2) or not 8000 <= info.samplerate <= 192000:
        raise Problem("Choose mono or stereo audio at 8–192 kHz.", "请选择采样率为 8–192 kHz 的单声道或立体声音频。")
    if not info.frames or levels["true_peak_dbtp"] is None:
        raise Problem("No measurable sound. Check the audio stream.", "未检测到有效声音。请检查音轨。")
    return info, levels


def hum_frequencies(wav) -> list[float]:
    """Return only persistent mains peaks detected in this recording or selection."""
    with sf.SoundFile(wav) as audio:
        return [f.hz for f in recording_review._hum(audio, recording_review.Window.trimmed(audio, {}))]


def cleanup_filters(rate, hum) -> list[str]:
    """FFmpeg audio chain for a decoded interval at its own rate. Preserves the sample clock."""
    chain = ["highpass=f=60"]
    chain.extend(f"bandreject=f={hz}:width_type=h:width=3" for hz in hum)
    # afftdn buffers two 12.5 ms hops. Pad the tail, remove the lead and restore the
    # timestamps including any original A/V offset. Do not lose the end of a word.
    delay = 2 * (rate // 80)
    chain.extend([f"apad=pad_len={delay}", "afftdn=nr=8:nf=-46", f"atrim=start_sample={delay}",
                  f"asetpts=PTS-{delay}/SR/TB"])
    return chain


def _filters(edit, rate, hum, before, original, stop, *, webm=False):
    chain = cleanup_filters(rate, hum) if edit.clean else []
    levels = original
    if chain and edit.target is not None:
        levels = _run(before, ["-af", ",".join([*chain, METER]), "-f", "null", "-"], stop, meter=True)
    gain = edit.gain
    if edit.target is not None:
        if levels["integrated_lufs"] is None:
            raise Problem("Too short or quiet to match loudness. Try a relative gain change.",
                          "音频过短或过轻，无法匹配响度。请尝试相对音量调整。")
        gain = min(30, edit.target - levels["integrated_lufs"])
    if gain:
        chain.append(f"volume={gain:.4f}dB")
    if (gain > 0 or edit.target is not None or edit.clean) and (levels["true_peak_dbtp"] or 0) + gain > -1.5:
        chain.append("alimiter=limit=0.84:level=false:latency=true")
    if webm:
        # WebM stream offsets round to milliseconds; keep the delay in the samples.
        chain.insert(0, "aresample=first_pts=0")
    return ["-af", ",".join(chain)] if chain else []


def _review(item, edit, original, levels, first, last, hum, after, lang):
    def t(en, zh):
        return zh if lang == "zh" else en

    result = Review("cleanup" if edit.clean else "mastering", {"item": item})
    result.checked("duration", {"before_s": first.duration, "after_s": last.duration})
    if abs(last.duration - first.duration) > 0.1:
        raise Problem("The export timing changed. Try another format.", "导出后时长发生变化。请换一种格式。")
    result.checked("loudness", dict(**levels, before=original, target_lufs=edit.target))
    level, peak = levels["integrated_lufs"], levels["true_peak_dbtp"]
    lines = []
    if level is None:
        result.require("integrated_loudness", "too_short_or_quiet")
        lines.append(t("Too short or quiet for integrated loudness.", "音频过短或过轻，无法测量综合响度。"))
    else:
        before = original["integrated_lufs"]
        prefix = f"{before:g} → " if before is not None else ""
        lines.append(f"{prefix}{level:g} LUFS")
        if edit.target is not None and abs(level - edit.target) > 1:
            message = t("The export missed the loudness target.", "导出响度未达到目标。")
            result.flag("loudness_target", "loudness", message, action="repair")
            lines.append(message)
    lines.append(t(f"True peak {peak:g} dBTP · {last.duration:.2f} s", f"真峰值 {peak:g} dBTP · {last.duration:.2f} 秒"))
    if peak >= 0:
        message = t("Possible clipping. Try a quieter version.", "可能出现削波。请尝试调低音量。")
        result.flag("true_peak", "loudness", message, action="repair")
        lines.append(message)
    if edit.clean:
        remaining = hum_frequencies(after)
        if first.duration >= 3:
            result.checked("hum", dict(before_hz=hum, after_hz=remaining))
            if remaining:
                message = t("A steady low hum may remain.", "可能仍有持续的低频嗡声。")
                result.flag("hum", "hum", message)
                lines.append(message)
        else:
            result.require("hum", "too_short")
        result.require("preservation", "listen_in_context")
        lines.append(t("Listen for voice changes or residual noise.", "请试听人声是否变化、是否仍有噪音。"))
    if first.duration > EXCERPT:
        lines.append(t(f"Preview · first {EXCERPT} s. Export · entire file.", f"试听前 {EXCERPT} 秒，导出完整文件。"))
    return result.result(), lines


def render(item, folder, edit, lang, stop):
    ext = item.path.suffix.lower().lstrip(".")
    if ext not in DEMUX:
        raise Problem("Choose a supported audio or video file.", "请选择支持的音频或视频文件。")
    source = folder / f"source.{ext}"
    before, after = folder / "original.wav", folder / "processed.wav"
    output = folder / ("output." + edit.output(ext))
    snapshot(item.path, item.expected, source, stop)
    config.ensure_ffmpeg()
    format_out = output.suffix[1:]
    video = format_out in VIDEO
    info, original = _decode(source, before, stop, video=video)
    hum = hum_frequencies(before) if edit.clean else []
    filters = _filters(edit, info.samplerate, hum, before, original, stop, webm=format_out == "webm")
    maps = ["-map", "0:V:0", "-c:v", "copy"] if video else []
    if format_out in ("mov", "mp4"):
        # Account for AAC priming in edit lists without rounding to milliseconds.
        maps.extend(["-movie_timescale", str(math.lcm(1000, info.samplerate))])
    _run(source, [*maps, *filters, "-c:a", *CODEC[format_out], output], stop)
    final, levels = _decode(output, after, stop, video=video)
    report, lines = _review(item.id, edit, original, levels, info, final, hum, after, lang)
    if ext in VIDEO:
        if video:
            lines.append("保留原画面，处理首条音轨。" if lang == "zh" else "Original picture with the first audio track edited.")
        else:
            lines.append("只导出首条音轨。" if lang == "zh" else "Audio only · first audio track.")
    files = {path: stamp(path) for path in (source, before, after, output)}
    return Render(source, before, after, output, final.samplerate, final.channels, video, report, lines, files)
