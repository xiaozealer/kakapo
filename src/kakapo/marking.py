"""The mark every exported audio file carries: that it was made by AI, in the file's own metadata (no watermark).

    comment              "AI-generated audio. tool=Kakapo 0.4.0; models=indexteam.indextts2; date=2026-12-06;
                          digital_source_type=http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia"
    encoded_by           Kakapo 0.4.0
    date                 the day it was made
    ai_generated         yes                                        \
    digital_source_type  the IPTC digital source type URI            > MP3 (ID3 TXXX) and FLAC keep these; WAV and M4A
    ai_models            the plugin ids of the models that made it  /  keep only comment, encoded_by and date

The comment says everything, because it is the one tag every container keeps. A file whose audio is not all made by a
model (a recording imported into a project, an imported clip under a chapter) is "compositeWithTrainedAlgorithmicMedia"
and its comment starts "Contains AI-generated audio". A WAV written by soundfile (project/mixdown.py) carries the same
comment as its INFO ICMT, the tool as ISFT (read back as `encoder`) and the date as ICRD. A zip of exports carries the
comment as the zip's own comment.

It is metadata only: re-encoding the audio or stripping its tags removes it.

    kakapo mark <file>          the mark of an audio file or a zip of them (exit 1 when there is none)
    kakapo mark <file> --json   the same as JSON
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

from kakapo import __version__, portable

IPTC = "http://cv.iptc.org/newscodes/digitalsourcetype/"
GENERATED, COMPOSITE = IPTC + "trainedAlgorithmicMedia", IPTC + "compositeWithTrainedAlgorithmicMedia"
TOOL = f"Kakapo {__version__}"
# a line's take in the audio cache is named by the model that made it: ix_, vx_ and dr_ by the retired legacy speech
# workers (still in older projects' caches), ed_ by services/edit.py; sp_ takes made by a speak/1 plugin name it in their
# record beside them (services/speak.py)
PREFIXES = {"ix_": "indexteam.indextts2", "vx_": "openbmb.voxcpm2", "dr_": "fishaudio.drama3", "ed_": "dots.tts-edit"}
HEAD = ("AI-generated audio.", "Contains AI-generated audio.")


ARTIFACT = re.compile(r"^[0-9a-f]{64}\.[a-z0-9]{1,8}$")  # a file of the artifact store, named by its SHA-256


def speech_record_path(path) -> Path:
    """A generated line and its gain variants share the same speech cache record."""
    return Path(re.sub(r"_g[+-][\d.]+L\.wav$", ".wav", str(path))).with_suffix(".json")


def speech_record(path) -> dict:
    try:
        with speech_record_path(path).open(encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def model_of(path) -> str | None:
    """The plugin id of the model that made a take, from its file name (and an sp_ take's record, or the record of a
    file of the artifact store), or None for a file no model made (a recording, an imported clip)."""
    name = os.path.basename(str(path))
    if ARTIFACT.match(name) and os.path.basename(os.path.dirname(os.path.dirname(str(path)))) == "artifacts":
        try:
            with open(os.path.join(os.path.dirname(str(path)), name.split(".")[0] + ".json"), encoding="utf-8") as f:
                return json.load(f).get("plugin") or None
        except (OSError, ValueError, AttributeError):
            return None
    for p, m in PREFIXES.items():
        if name.startswith(p):
            return m
    if name.startswith("sp_"):
        return speech_record(path).get("plugin") or "unknown"
    return None


def of_files(files, more_models=(), composite=False, when=None) -> dict:
    """fields() for audio joined from these files: the models named by them, composite when any file is no model's."""
    found = [model_of(f) for f in files]
    return fields([*(m for m in found if m), *more_models], composite or any(m is None for m in found), when)


def fields(models=(), composite=False, when=None) -> dict:
    """The tags of the mark: {comment, encoded_by, date, ai_generated, digital_source_type, ai_models}."""
    models = sorted({str(m) for m in models if m})
    date = time.strftime("%Y-%m-%d", time.localtime(when))
    source = COMPOSITE if composite else GENERATED
    comment = (f"{HEAD[bool(composite)]} tool={TOOL}; models={', '.join(models) or 'unknown'}; date={date}; "
               f"digital_source_type={source}")
    return {"comment": comment, "encoded_by": TOOL, "date": date, "ai_generated": "yes", "digital_source_type": source,
            "ai_models": ", ".join(models)}


def ffmpeg_args(f: dict) -> list:
    """`-metadata k=v` for each tag (an ffmpeg command puts them before its output; a container drops the keys it
    cannot keep)."""
    out = []
    for k, v in f.items():
        if v:
            out += ["-metadata", f"{k}={v}"]
    return out


def sf_strings(f: dict) -> dict:
    """The mark as soundfile's strings of a WAV (set on an open sf.SoundFile before its frames are written); {} for none."""
    return {"comment": f["comment"], "software": f["encoded_by"], "date": f["date"]} if f else {}


def write_wav(path, audio, sample_rate, subtype, f: dict):
    """sf.write(path, audio, sample_rate, subtype, format="WAV"), with the mark (f: fields(), or {} for none)."""
    import soundfile as sf

    channels = 1 if audio.ndim == 1 else audio.shape[1]
    with sf.SoundFile(path, "w", sample_rate, channels, subtype, format="WAV") as out:
        for k, v in sf_strings(f).items():
            setattr(out, k, v)
        out.write(audio)


def tag(path, f: dict | None = None):
    """Mark a finished file in place: an audio file by copying its streams with the mark added (its audio and other tags
    stay as they are); a zip by setting its comment. f: fields() (default: AI-made, models not known)."""
    f = f or fields()
    path = str(path)
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path, "a") as z:
            z.comment = f["comment"].encode("utf-8")
        return path
    from kakapo import config

    config.ensure_ffmpeg()
    root, ext = os.path.splitext(path)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", suffix=".marking" + ext)
    os.close(fd)
    try:
        id3 = ["-id3v2_version", "3"] if ext.lower() == ".mp3" else []
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", path, "-map", "0", "-c", "copy", "-map_metadata", "0",
                        *ffmpeg_args(f), *id3, tmp], check=True, capture_output=True)
        portable.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return path


# ---------------- reading it back
def tags_of(path) -> dict:
    """A file's container tags, keys in lower case: ffprobe's, or where there is none ffmpeg's ffmetadata ({} when it
    cannot be read, or there is no ffmpeg)."""
    try:
        return _tags_of(path)
    except OSError:
        return {}


def _tags_of(path) -> dict:
    if shutil.which("ffprobe"):
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json", str(path)], capture_output=True, text=True)
        if r.returncode:
            return {}
        try:
            got = json.loads(r.stdout).get("format", {}).get("tags", {})
        except ValueError:
            return {}
        return {k.lower(): v for k, v in got.items()}
    from kakapo import config

    config.ensure_ffmpeg()
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(path), "-f", "ffmetadata", "-"], capture_output=True, text=True)
    return _ffmetadata(r.stdout) if not r.returncode else {}


def _ffmetadata(text) -> dict:
    """ffmpeg's ffmetadata (key=value lines, `\\` escapes `=;#\\` and a line break) -> {key: value} of its global part."""
    out, lines, i = {}, text.split("\n"), 0
    while i < len(lines):
        line = lines[i]
        while line.endswith("\\") and not line.endswith("\\\\") and i + 1 < len(lines):  # an escaped line break
            i += 1
            line = line[:-1] + "\n" + lines[i]
        i += 1
        if line.startswith("["):  # a stream's or chapter's section: the global tags are over
            break
        if not line or line[0] in ";#":
            continue
        k, v, esc, key = [], [], False, True
        for ch in line:
            if esc:
                (k if key else v).append(ch)
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == "=" and key:
                key = False
            else:
                (k if key else v).append(ch)
        out["".join(k).lower()] = "".join(v)
    return out


def parse(comment) -> dict | None:
    """The mark in a comment, or None when the comment is no mark."""
    comment = (comment or "").strip()
    head = next((h for h in HEAD if comment.startswith(h)), None)
    if head is None:
        return None
    kv = dict((k, v.strip()) for k, v in re.findall(r"(\w+)=([^;]*)", comment[len(head):]))
    models = [m.strip() for m in kv.get("models", "").split(",") if m.strip() and m.strip() != "unknown"]
    return {"ai_generated": True, "composite": head == HEAD[1], "digital_source_type": kv.get("digital_source_type"),
            "tool": kv.get("tool"), "models": models, "date": kv.get("date"), "comment": comment}


def read(path) -> dict | None:
    """The mark of a file (parse(), with the tags it was read from), or None when it has none. A zip: read_zip()."""
    if str(path).lower().endswith(".zip"):
        return read_zip(path)
    tags = tags_of(path)
    mark = parse(tags.get("comment"))
    if mark is None and tags.get("digital_source_type", "").startswith(IPTC):  # the comment was changed, the custom keys stay
        src = tags["digital_source_type"]
        mark = {"ai_generated": True, "composite": src == COMPOSITE, "digital_source_type": src, "tool": tags.get("encoded_by"),
                "models": [m.strip() for m in tags.get("ai_models", "").split(",") if m.strip()], "date": tags.get("date"), "comment": tags.get("comment")}
    if mark is not None:
        mark["tags"] = tags
    return mark


def read_zip(path) -> dict | None:
    """The mark of a zip of exports: its own comment's, with each audio file's own mark under `files` ({name: mark or
    None}); None when neither the zip nor any file in it is marked."""
    with zipfile.ZipFile(path) as z:
        mark = parse(z.comment.decode("utf-8", "replace"))
        files = {}
        with tempfile.TemporaryDirectory() as d:
            for info in z.infolist():
                if info.is_dir():
                    continue
                ext = os.path.splitext(info.filename)[1]
                tmp = os.path.join(d, f"member{len(files)}{ext}")
                with z.open(info) as src, open(tmp, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                files[info.filename] = read(tmp)
                os.remove(tmp)
    if mark is None and not any(files.values()):
        return None
    return {**(mark or {"ai_generated": True, "comment": None}), "files": files}


def main(argv=None):
    import argparse

    ap = argparse.ArgumentParser(prog="kakapo mark", description="The AI mark of an exported audio file (or a zip of them): what is "
                                 "written in its metadata. It is metadata only: re-encoding or stripping the tags removes it.")
    ap.add_argument("file")
    ap.add_argument("--json", action="store_true", help="print the mark as JSON")
    a = ap.parse_args(argv)
    if not os.path.isfile(a.file):
        print(f"no such file: {a.file}")
        return 2
    mark = read(a.file)
    if a.json:
        print(json.dumps(mark, ensure_ascii=False, indent=2))
        return 0 if mark else 1
    if mark is None:
        print(f"{a.file}: no AI mark")
        return 1
    print(a.file)
    print(f"AI-generated  yes{' (mixed with audio no model made)' if mark.get('composite') else ''}")
    if mark.get("digital_source_type"):
        print(f"source type   {mark['digital_source_type']}")
    for k, label in (("tool", "made with"), ("date", "date")):
        if mark.get(k):
            print(f"{label:<13} {mark[k]}")
    if mark.get("models"):
        print(f"models        {', '.join(mark['models'])}")
    if "files" in mark:
        for name, m in mark["files"].items():
            print(f"  {name}: {'marked' if m else 'no AI mark'}" + (f" ({', '.join(m['models'])})" if m and m.get("models") else ""))
    else:
        keys = [k for k in ("comment", "encoded_by", "date", "ai_generated", "digital_source_type", "ai_models") if k in mark.get("tags", {})]
        print(f"tags          {', '.join(keys)}")
    return 0
