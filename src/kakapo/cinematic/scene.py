"""Produce an editable private listening scene and its matched dry and full mixes."""

from __future__ import annotations

import json
import tempfile
import tomllib
from pathlib import Path

import numpy as np
import soundfile as sf

from kakapo import marking
from kakapo.project import archive, mixdown
from kakapo.project.artifacts import sha256_file
from kakapo.project.model import Clip, ProjectError, Track, stereo_position
from kakapo.project.store import ANCHOR_TRACK, ProjectStore

from .dsp import RATE, frames
from .levels import TARGET, dialogue_gain, master_gain
from .plan import LAYERS, Line, clean_timings, script_hash
from .render import MAX_DURATION, MAX_LINES, arrange, audio_digest, protect, review_mix

_DRAMA = "fishaudio.drama3"
_TERMS = {"commercial_use": "conditional", "outputs": "conditional", "verified": False}


def _source(item, assets):
    path = Path(item["audio"])
    with sf.SoundFile(path) as stream:
        if not 8000 <= stream.samplerate <= 96000 or stream.channels > 2 or not 0 < len(stream) / stream.samplerate <= 30:
            raise ProjectError("Use a mono or stereo take up to 30 seconds per line.")
        audio = stream.read(dtype="float32", always_2d=True)
        rate = stream.samplerate
    if not np.isfinite(audio).all() or abs(audio).max() < 1e-5 or abs(audio).max() > 1.001:
        raise ProjectError("A line is silent or overloaded.")
    plugin = item.get("plugin") or marking.model_of(path)
    ref = item.get("ref_sha256")
    if ref and not assets.valid_key(ref):
        raise ProjectError("Provide the reference recording's SHA-256 digest.")
    terms = _TERMS
    if plugin == _DRAMA:
        manifest = Path(__file__).resolve().parents[1] / "plugins" / _DRAMA / "plugin.toml"
        terms = tomllib.loads(manifest.read_text(encoding="utf-8"))["licence"]
    key = assets.put(path, name=f"{item['id']}.wav", origin="made" if plugin else "imported",
                     plugin=plugin, op="speak/1" if plugin else None, inputs=[ref] if ref else [],
                     args=dict(scope="local_evaluation", training_allowed=False), licence=terms, share=True)
    if item.get("sha256") and item["sha256"] != key:
        raise ProjectError("A rendered line changed after selection.")
    return audio, rate, key


def _stage(project, assets, items, lang):
    track = Track("t1", "Dialogue", "dialogue", "flow")
    project.tracks.append(track)
    project.extra[ANCHOR_TRACK] = track.id
    rows, ids = [], {}
    cursor, previous = 0., None
    gap = .55
    for row in items:
        role, text, source = row["role"], row["text"], row["id"]
        if role not in {"N", "M", "B"} or not isinstance(text, str) or not text.strip() or len(text) > 1600:
            raise ProjectError("Use a narrator or named character and short, nonempty text.")
        if not isinstance(source, str) or not 0 < len(source) <= 100 or source in ids.values():
            raise ProjectError("Give each line a unique short identifier.")
        wave, rate, key = _source(row, assets)
        lead = (frames(gap) + .01) / RATE
        begin = cursor + int(lead * RATE) / RATE
        cursor = begin + len(wave) / rate
        if cursor > MAX_DURATION:
            raise ProjectError("Split long chapters into scenes of at most two minutes.")
        cid = project.next_clip_id()
        ids[cid] = source
        cue = row.get("cue")
        silence = row.get("silence") is True or cue == "silence"
        delivery = str(row.get("intent") or "")
        emotion = str(row.get("emotion") or "")
        timings = clean_timings(text, len(wave) / rate, row.get("timings"))
        muted = row.get("muted") or ()
        if not isinstance(muted, (list, tuple)) or not set(muted) <= set(LAYERS):
            raise ProjectError("Rest only music, effects or ambience under a line.")
        line = Line(cid, role, text, begin, cursor, emotion, delivery, None if cue == "silence" else cue, timings,
                    silence, no_music=row.get("no_music") is True, hushed=row.get("hushed") is True, muted=tuple(muted))
        rows.append(line)
        speaker = str(row.get("speaker") or ("NARRATOR" if role == "N" else role))
        seat = {"N": 0., "M": -.23, "B": .25}[role]
        pan = stereo_position(row.get("pan", seat * (.58 if line.quiet() else 1)))
        metadata = dict(id=source, role=role, intent=delivery, emotion=emotion, silence=silence, cue=line.cue)
        if line.no_music:
            metadata["no_music"] = True
        if line.hushed:
            metadata["hushed"] = True
        if line.muted:
            metadata["muted"] = list(line.muted)
        if timings:
            metadata["alignment"] = dict(take=key, script=script_hash(text), words=list(timings))
        payload = dict(text=text, speaker=speaker, lang=lang, scene=metadata)
        clip = Clip(cid, track.id, name=f"{len(rows)} · {speaker[:24]}", kind="speech", payload=payload,
                    placement=dict(after=previous, gap_s=lead), takes=[key], pan=pan, gain_db=dialogue_gain(wave, rate, pan, line.quiet()))
        project.clips[cid] = clip
        track.clips.append(cid)
        previous = cid
        gap = row.get("pause_s", .52 if silence else .18 if role == "N" else .16)
        if type(gap) not in (float, int) or not 0 <= gap <= 5:
            raise ProjectError("Use a pause of zero to five seconds.")
    return rows, ids


def _export(store, project, rows, ids, info, folder):
    models = {record["plugin"] for record in store.artifacts.records() if record.get("plugin")}
    gain = master_gain(project, store.artifacts, folder / "level.wav")
    for track in project.tracks:
        track.gain_db = gain
    (folder / "level.wav").unlink()
    protect(project, store.artifacts, info)
    store.save(project)
    export = folder / "cinematic.wav"
    master = mixdown.mix(project, store.artifacts)
    marking.write_wav(export, master.audio, RATE, "PCM_24", marking.fields(models, composite=True) if models else {})
    report = review_mix(project, store.artifacts, info, export, target=TARGET)
    info.update(seconds=master.duration_s, sample_rate=RATE, review=report, timeline=[])
    info["sha256"] = sha256_file(export)
    info["mix_digest"] = audio_digest(master.audio)
    stems = folder / "stems"
    stems.mkdir()
    dialogue_mark = marking.fields(models) if models else {}
    for name in ("dialogue", "music", "ambience", "effects"):
        solo = type(project).from_dict(project.to_dict())
        tracks = [t for t in solo.tracks if t.extra.get("layer", t.kind) == name]
        if tracks:
            for track in tracks:
                track.solo = True
            stem = mixdown.mix(solo, store.artifacts).audio
        else:
            stem = np.zeros_like(master.audio)
        tag = dialogue_mark if name == "dialogue" else {}
        marking.write_wav(stems / f"{name}.wav", stem, RATE, "PCM_24", tag)
        if name == "dialogue":
            marking.write_wav(folder / "standard.wav", stem, RATE, "PCM_24", tag)
            info["standard_sha256"] = sha256_file(folder / "standard.wav")
    for row in rows:
        clip = project.clip(row.id)
        info["timeline"].append(dict(id=ids[row.id], clip=row.id, speaker=clip.payload["speaker"], role=row.role,
                                     start_s=row.start_s, end_s=row.end_s, pan=clip.pan,
                                     gain_db=clip.gain_db + project.track(clip.track).gain_db, take=clip.take))
    for event in info["music"] + info["effects"] + info["breaks"]:
        event["line"] = ids[event["line"]]
    info["training_allowed"] = False
    info["commercial_use"] = "unverified"
    info["models"] = sorted(models)
    info["attribution"] = "Built with Fish Audio" if _DRAMA in models else ""
    archive.write(project.id, store, store.artifacts, folder / "scene.vsproj")
    (folder / "report.json").write_text(json.dumps(info, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    return info


def score_scene(lines, out, *, title, chapter=1, lang="en", mood="mystery", setting="room", instruments=None):
    """Score one private performance, preserving its input files and keeping each layer editable.

    Supply ordered dicts with id, text, role (N/M/B), audio and optional speaker,
    emotion, intent, cue, silence, no_music, hushed, muted, pan, pause_s, plugin, ref_sha256 and timings.
    Use no_music for a score break with effects, silence for dialogue alone, hushed for a whispered line
    and muted for the backing layers to rest under a line. Studio reads none of these from the text.
    Source files and timings are local to the caller. The destination must be new.
    """
    if not 1 <= len(lines) <= MAX_LINES or lang not in {"en", "zh"} or type(chapter) is not int or not 1 <= chapter <= 9999:
        raise ProjectError("Choose a short English or Mandarin chapter and its number.")
    out = Path(out)
    if out.exists():
        raise FileExistsError(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cinematic-", dir=out.parent) as tmp:
        store = ProjectStore(tmp)
        project = store.create(title, policy="personal", sample_rate=RATE, channels=2)
        project.extra.update(training_allowed=False, scope="local_evaluation", chapter=chapter, mood=mood, setting=setting, language=lang)
        rows, ids = _stage(project, store.artifacts, lines, lang)
        info = arrange(project, store.artifacts, rows, mood=mood, setting=setting, chapter=chapter, instruments=instruments, tail_s=1.22)
        folder = Path(tmp) / "mix"
        folder.mkdir()
        result = _export(store, project, rows, ids, info, folder)
        if out.exists():
            raise FileExistsError(out)
        folder.rename(out)
        return result
