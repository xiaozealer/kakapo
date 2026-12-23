"""Edit a half-open clip-relative interval in a new take. Outside samples keep their original values."""
from __future__ import annotations

import math
import shutil
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

from kakapo import audio_review, recording_review
from kakapo.project import mixdown
from kakapo.project.artifacts import sha256_file
from kakapo.project.model import ProjectError
from kakapo.project.store import _select
from kakapo.reviewer.recordings import level_difference
from kakapo.studio import recording_session

from . import audio_math, preview
from .context import editable
from .files import intent, media
from .files.storage import Cancelled, checkpoint

_BLOCK = 65536


@dataclass(frozen=True)
class Plan:
    effect: str
    settings: intent.Edit
    description: str
    speaker: str | None = None
    expression: str | None = None




def _bounds(source, clip, ctx):
    rate = source.samplerate
    offset = max(0, round(float(clip.trim.get("start_s") or 0.) * rate))
    stop = clip.trim.get("end_s")
    limit = source.frames if stop is None else min(source.frames, round(float(stop) * rate))
    first = offset + round(ctx.get("rangeStart", 0.) * rate)
    last = offset + round(ctx["rangeEnd"] * rate) if "rangeEnd" in ctx else limit
    # A displayed duration can be rounded to the nearest millisecond.
    if not offset <= first < last <= limit + math.ceil(rate * .0005):
        raise ProjectError("The selected range no longer fits this take.")
    last = min(last, limit)
    if last - first < rate / 100:
        raise ProjectError("Select at least 10 ms of audio.")
    return offset, first, last


def _write_interval(source, path, first, last, stop):
    with sf.SoundFile(path, "w", samplerate=source.samplerate, channels=source.channels, subtype="FLOAT") as dest:
        source.seek(first)
        for data in source.blocks(blocksize=_BLOCK, frames=last - first, dtype="float32", always_2d=True):
            checkpoint(stop)
            if not np.isfinite(data).all():
                raise ProjectError("The selected audio contains invalid samples.")
            dest.write(data)


def _process(path, plan, rate, stop):
    settings = plan.settings
    if plan.expression:
        program = audio_math.parse(plan.expression)
        result = path.with_name("formula.wav")
        generator = np.random.default_rng(0)
        with sf.SoundFile(path) as src, sf.SoundFile(result, "w", rate, src.channels, subtype="FLOAT") as dest:
            for offset, block in enumerate(src.blocks(blocksize=_BLOCK, dtype="float32", always_2d=True)):
                audio_math.process(program, block, rate, stop, offset=offset * _BLOCK, generator=generator)
                dest.write(block)
        return result
    if not settings.clean and settings.target is None:
        return None
    result = path.with_name("filtered.wav")
    hum = media.hum_frequencies(path) if settings.clean else []
    levels = media._run(path, ["-af", media.METER, "-f", "null", "-"], stop, meter=True)
    filters = media._filters(settings, rate, hum, path, levels, stop)
    media._run(path, [*filters, "-c:a", "pcm_f32le", str(result)], stop)
    orig, actual = sf.info(path), sf.info(result)
    if (actual.frames, actual.channels, actual.samplerate) != (orig.frames, orig.channels, orig.samplerate):
        raise ProjectError("The processor changed the timing. The original is unchanged.")
    return result


def _blend(raw, processed, plan, start, count, rate, leading, trailing):
    if plan.speaker:
        # Keep the envelope replayable by the shared review/1 preservation check.
        out = raw.copy()
        recording_review._ramp(out, start, 0, count, rate, plan.settings.gain)
        return out
    fade = max(1, min(round(rate * .006), count // 3))
    # All smoothing is *inside* the interval. A muted consonant must never move the next word.
    n = np.arange(start, start + len(raw), dtype=np.float64)
    if processed is None:
        if plan.effect == "mute":
            wet = np.zeros_like(raw)
        elif plan.effect in ("in", "out"):
            x = (n if plan.effect == "in" else count - 1 - n) / (count - 1)
            wet = raw * (.5 - .5 * np.cos(np.pi * x))[:, None]
        else:
            wet = raw * 10 ** (plan.settings.gain / 20)
    else:
        wet = processed
    edges = np.ones(len(raw))
    if leading:
        edges = np.minimum(edges, n / fade)
    if trailing:
        edges = np.minimum(edges, (count - 1 - n) / fade)
    return (raw + (wet - raw) * (.5 - .5 * np.cos(np.pi * edges))[:, None]).astype(raw.dtype)


def _wide(source):
    # A FLOAT WAV cannot represent every PCM32 or double-precision sample.
    return source.subtype in {"PCM_32", "DOUBLE"}


class _SequentialTake(sf.SoundFile):
    """Avoid SoundFile's implicit rewind after each block of a seekable stream.

    MP3 decoder state after a seek can differ by one sample bit. Start once at
    frame zero and decode continuously, as in a single sf.read of the take.
    """

    def seekable(self):
        return self.format != "MP3" and super().seekable()


def _assemble(source, filtered, plan, spans, stop, dest, *, ceiling=1.):
    """Stream disjoint half-open spans. The envelope uses span offsets across I/O blocks."""
    source.seek(0)
    rate = source.samplerate
    offset = index = 0
    changed = False
    peak = 0.
    subtype = "DOUBLE" if _wide(source) else "FLOAT"
    dtype = "float64" if plan.speaker or _wide(source) else "float32"
    with sf.SoundFile(dest, "w", samplerate=rate, channels=source.channels, subtype=subtype) as output:
        for block in source.blocks(blocksize=_BLOCK, frames=source.frames, dtype=dtype, always_2d=True):
            checkpoint(stop)
            if plan.speaker and not np.isfinite(block).all():
                raise ProjectError("The recording contains invalid samples.")
            limit = offset + len(block)
            while index < len(spans) and spans[index][0] < limit:
                first, last = spans[index]
                left, right = max(first, offset), min(last, limit)
                replacement = filtered.read(right - left, dtype="float32", always_2d=True) if filtered else None
                sub = block[left - offset:right - offset]
                result = _blend(sub, replacement, plan, left - first, last - first, rate, first > 0, last < source.frames)
                changed |= not np.array_equal(result, sub)
                amplitude = float(np.max(np.abs(result)))
                peak = max(peak, amplitude)
                if not np.isfinite(result).all() or amplitude > (ceiling if plan.speaker else max(1., np.max(np.abs(sub)))):
                    raise ProjectError("This would clip the audio. Try a smaller increase.")
                sub[:] = result
                if last > limit:
                    break
                index += 1
            output.write(block)
            offset = limit
    if not changed or offset != source.frames or (plan.speaker and peak < 1e-5):
        raise ProjectError("No audible change in this selection. Select a passage with sound.")
    return peak


def _render(store, clip, context, plan, directory, stop, t, *, routed_db=0.):
    key = clip.take
    path = store.recording_path(key)
    parent = store.artifacts.record(key)
    if sha256_file(path) != key:
        raise ProjectError("The recording changed. Reopen it first.")
    source_path, dest = directory / "segment.wav", directory / "take.wav"
    with _SequentialTake(path) as src:
        rate = src.samplerate
        size = src.frames * (8 if _wide(src) else 4) * src.channels
        if (src.channels not in (1, 2) or not 8000 <= rate <= 192000 or size > media.MAX_WAV
                or shutil.disk_usage(directory).free < size * 4 + media.SPACE_FLOOR):
            raise ProjectError("Choose a shorter mono or stereo recording, or free space for the alternate take.")
        offset, first, last = _bounds(src, clip, context)
        if plan.speaker:
            return _speaker_take(store, clip, plan, src, dest, offset, first, last, routed_db, stop, t)
        # Seeking the excerpt must not disturb the decoder used for the full take.
        with sf.SoundFile(path) as excerpt:
            _write_interval(excerpt, source_path, first, last, stop)
        processed = _process(source_path, plan, rate, stop)
        reader = sf.SoundFile(processed) if processed else None
        try:
            _assemble(src, reader, plan, [(first, last)], stop, dest)
        finally:
            if reader:
                reader.close()
    before = audio_review.measure(source_path)
    with sf.SoundFile(dest) as complete:
        _write_interval(complete, source_path, first, last, stop)
    after = audio_review.measure(source_path)
    if after.get("fault") and plan.effect != "mute":
        raise ProjectError("The edited region is silent or invalid. The original is unchanged.")
    if after.get("clipped_frames", 0) > before.get("clipped_frames", 0):
        raise ProjectError("The new take would introduce clipping.")
    checkpoint(stop)
    args = dict(start=first, end=last, rate=rate, effect=plan.effect, training_allowed=False,
                gain_db=plan.settings.gain, target_lufs=plan.settings.target, clean=plan.settings.clean)
    if plan.expression:
        args["expression"] = plan.expression
    take = store.artifacts.put(dest, name=clip.name or "Selection", origin="made", op="range_edit",
                               inputs=[key], args=args, licence=parent["licence"])
    if take == key or store.artifacts.record(take).get("inputs") != [key]:
        raise ProjectError("Cannot verify the new take's source.")
    if take not in clip.takes:
        clip.takes.append(take)
    _select(clip, clip.takes.index(take))
    a, b = (first - offset) / rate, (last - offset) / rate
    evidence = [t(f"{a:.3f}–{b:.3f} s · {last - first:,} samples per channel", f"{a:.3f}–{b:.3f} 秒 · 每声道 {last - first:,} 个样本")]
    if "peak_db" in before and "peak_db" in after:
        evidence.append(t("Peak", "峰值") + f' · {before["peak_db"]:.1f} → {after["peak_db"]:.1f} dBFS')
    return a, b, evidence


def _preview(studio, project, context, plan, t, stop):
    draft = preview.Edit(studio, project, t)
    cid = context["clip"]
    clip = editable(draft.after, cid)
    preview.verify(draft.store, project)
    if not clip.take or clip.status != "ok":
        raise ProjectError.refused(t("Choose an available audio take.", "请选择可用的音频版本。"))
    track = project.track(clip.track)
    if track not in mixdown.playing_tracks(preview.audible(project)):
        raise ProjectError.refused(t("Unmute this track and clear any other solo before comparing.", "请先取消该轨道静音和其他轨道独奏，再进行对比。"))
    routed_db = clip.gain_db + track.gain_db
    if project.channels == 2:
        routed_db += 10 * math.log10(1 + abs(clip.pan))
    try:
        with tempfile.TemporaryDirectory(prefix="studio-selection-") as tmp:
            a, b, evidence = _render(draft.store, clip, context, plan, Path(tmp), stop, t, routed_db=routed_db)
        checkpoint(stop)
    except intent.Problem as exc:
        raise ProjectError(exc.in_language(context["lang"])) from None
    except Cancelled:
        raise ProjectError(t("Cancelled. The original is unchanged.", "已取消，原始音频未改变。")) from None
    except (OSError, sf.SoundFileError):
        raise ProjectError(t("This take cannot be decoded. Reopen the recording.", "无法解码此版本，请重新打开录音。")) from None
    at = draft.store.times(project)[cid][0] + a
    audio = draft.compare(max(0., at - 1.4), min(30., b - a + 2.8))

    if plan.speaker:
        return _speaker_offer(draft, clip, plan, audio, evidence, t)
    detail = t("New lossless WAV take. Timing, trims and decoded samples outside the selection stay intact.",
               "新增无损 WAV 版本。保留时序、裁剪和选区外解码后的原始采样。")
    title = plan.description + " · " + (clip.name or cid)
    interval = (cid, a, b) if "rangeStart" in context else None
    return draft.offer("range-edit", title, detail, audio=audio, target=cid, details=evidence, interval=interval)






def propose(studio, context, project, previous, t, *, plan):
    """Preview a typed change on the selected clip or waveform range. The selection is the scope."""
    cid = context["clip"]
    if previous and previous.get("revision") and previous["revision"] != preview.fingerprint(project):
        raise ProjectError(t("The timeline changed. Reopen this selection.", "时间线已变更，请重新选择。"))
    clip = editable(project, cid)
    _, length = studio.workflow.plans.store.times(project)[cid]
    if plan.expression or context.get("rangeEnd", length) - context.get("rangeStart", 0.) > 60 or length > 300:
        def run(cancel):
            return _preview(studio, project, context, plan, t, cancel)
        return dict(action="range-edit", title=plan.description, detail=clip.name or clip.id,
                    confirm=t("Render preview", "生成试听"), render=run)
    return _preview(studio, project, context, plan, t, threading.Event())


def _speaker_take(store, clip, plan, source, dest, offset, first, last, routed_db, stop, t):
    """Use the source clock, including trim and the user's optional narrower selection."""
    rate = source.samplerate
    key = clip.take
    transcript = clip.checks["transcript"]
    try:
        groups, overlap = recording_review._turns(
            transcript["segments"], rate, recording_review.Window(first, last), source.frames / rate, bool(transcript.get("by")))
        if any(row["end"] > source.frames / rate + .0005 for row in transcript["segments"]):
            raise ValueError("Timestamp outside the original recording.")
    except (ValueError, TypeError, OverflowError):
        raise ProjectError.refused(t("Check speaker timestamps in the saved transcript.", "请检查已保存转写中的说话人时间戳。")) from None
    spans = groups.get(plan.speaker)
    if not spans:
        raise ProjectError.refused(t("No clear solo turns in this selection. Check speaker labels or select a different range.",
                             "所选范围没有明确的单人发言，请核对说话人标签或另选范围。"))
    ceiling = (32767 / 32768) * 10 ** (-max(0., routed_db) / 20) if plan.settings.gain > 0 else 1.
    peak = _assemble(source, None, plan, spans, stop, dest, ceiling=ceiling)
    checkpoint(stop)
    args = dict(sample_rate=rate, frames=[list(span) for span in spans], gain_db=plan.settings.gain,
                ramp_s=recording_review.RAMP_S, training_allowed=False)
    parent = store.artifacts.record(key)
    # A FLOAT WAV may include the wall clock in a PEAK chunk. Reuse a prior
    # verified edit of this exact source and span set, including user captions.
    for take in reversed(clip.takes):
        if take == key or not store.artifacts.exists(take):
            continue
        old = store.artifacts.record(take)
        if old.get("op") == recording_session.OP and old.get("inputs") == [key] and old.get("args") == args:
            break
    else:
        take = store.artifacts.put(dest, name=clip.name or "Recording", origin="made", op=recording_session.OP,
                                   inputs=[key], args=args, licence=parent["licence"])
    record = store.artifacts.record(take)
    path = store.recording_path(take)
    if (take == key or record.get("op") != recording_session.OP or record.get("inputs") != [key] or record.get("args") != args
            or sha256_file(path) != take or sha256_file(store.recording_path(key)) != key
            or level_difference(store.recording_path(key), path, record["args"]) != math.inf):
        raise ProjectError.refused(t("Could not verify the speaker edit. No change made.", "未能核实说话人音量调整，未进行更改。"))
    checkpoint(stop)
    saved = recording_session._seed_transcript(clip, take)
    if saved is not None:
        saved = dict(saved, derived_from=dict(take=key, op=recording_session.OP, timing="unchanged"))
    if take not in clip.takes:
        clip.takes.append(take)
    _select(clip, clip.takes.index(take), saved)
    seconds = sum(end - start for start, end in spans) / rate
    evidence = [
        t(f"{len(spans)} solo regions · {seconds:.2f} s · peak {recording_review.db(peak):.1f} dBFS",
          f"{len(spans)} 段单人发言 · {seconds:.2f} 秒 · 峰值 {recording_review.db(peak):.1f} dBFS"),
        t("In clip", "片段内") + " · " + ", ".join(f"{(a-offset)/rate:.2f}–{(b-offset)/rate:.2f}" for a, b in spans[:8])
        + (" …" if len(spans) > 8 else "") + t(" s", " 秒"),
    ]
    if overlap:
        evidence.append(t(f"Overlapping speech unchanged · {overlap:.2f} s", f"保留重叠发言 · {overlap:.2f} 秒"))
    return (spans[0][0] - offset) / rate, (spans[-1][1] - offset) / rate, evidence


def _speaker_state(project, cid, plan):
    return dict(target=cid, revision=preview.fingerprint(project), speaker=plan.speaker, speaker_gain=plan.settings.gain)


def _speaker_offer(draft, clip, plan, audio, evidence, t):
    detail = t("New lossless WAV take using saved speaker labels. Overlap and other voices stay unchanged. Listen before applying.",
               "根据已保存的说话人标签生成无损 WAV 版本，保留重叠发言和其他人声。请先试听再应用。")
    offer = draft.offer("speaker-gain", plan.description, detail, audio=audio, details=evidence, target=clip.id,
                        state=_speaker_state(draft.before, clip.id, plan))
    apply = offer["execute"]

    def commit():
        result = apply()
        # A following adjustment starts from the approved samples, without
        # compounding the preview gain twice or broadening to the entire clip.
        result["state"]["speaker"] = plan.speaker
        return result

    return dict(offer, execute=commit)
