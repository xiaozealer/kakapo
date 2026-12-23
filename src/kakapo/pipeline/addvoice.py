"""Add a voice from your own recordings of one speaker (zero-shot: no training). The studio runs this when audio files
are uploaded (Cast -> Add a voice); it also works from the command line.

1. Decode every file (any format ffmpeg reads) to 32 kHz mono. With --clean, remove background music first
   (the vocal RoFormer, by the worker of the plugin that answers the "separate" step: remove_music); for a long
   upload this happens later and only for the clips that are kept (see "Long uploads").
   Each recording is then brought to the same speech loudness (level: -20 dB RMS of its speech, one gain per file, the
   peak kept below -1 dB), because the speech model copies the level of the clip it is given: a quiet recording would
   otherwise make a quiet voice.
2. Qwen3-ASR + Qwen3-ForcedAligner with sentence times (kakapo.asr, the models `ingest` uses); a "sentence" here
   is a clause, up to the next punctuation mark Qwen writes. Any language Qwen hears.
3. Cut clips at sentence boundaries (plan_clips): neighbouring sentences are joined up to 9 s, a pause over 1 s ends a
   clip, a single sentence may run to 10.5 s; clips under 3 s are dropped (IndexTTS copies one short clip). The aligner's
   character times are about 0.1 s from Paraformer's (95% within 0.3 s), so every cut is then moved to the quietest 10 ms
   within 0.3 s of it in the audio itself (snap_to_pauses).
4. Per clip, the same fields the bank's clips have, so pick_ref() and the director treat them alike: typicality (own_sim,
   CAM++ cosine to the mean of the voice's clips), recording quality (UTMOS22), pace / pitch / loudness and their levels
   within the voice (pipeline/delivery.py). Mood (label_moods): MERaLiON-SER scores every clip, and once the voice
   has MOOD_CLIPS clips each is labelled as the audiobook bank's are, by how it differs from the voice's usual delivery
   (pipeline/moods.py); with fewer clips every clip stays "neutral".
5. Save the clips in the active voice bank (studio/custom/voices/<name>/ and voices.json for the default bank; VoiceBank.add_custom_clips).
   Uploading again under the same name adds clips to that voice. With --gender (and --age, --about) a voice card is
   written to studio/custom/voice_cards.json, so automatic casting can choose the voice; without, it is cast by hand.

Long uploads with --clean. Music removal costs about a third of the audio's length whatever the length (2.7 times real
time on an M3 Max with the GPU to itself), so the whole of 18.4 minutes of an audiobook episode took 7 min 17 s, 6 min 47 s
of it music removal, most of that for audio no clip came from. When the upload is longer than the audio --clean_clips
clips amount to (default 40: about 7 minutes), steps 1-3 run on the recording as it is, and of the stretches found the
40 are chosen whose audio as recorded scores best (UTMOS), taken in turns from the voice's nine pace x pitch cells so its
range of delivery stays, the least typical fifth (another speaker, applause) left out. Only those stretches are cleaned
(each with 0.5 s around it, the cuts placed again in the cleaned audio) and saved: the same 18.4 minutes in 2 min 16 s
(recognition 16 s, choosing 14 s, cleaning 100 s, 2.5 s per clip), 40 of 145 stretches. This is the audiobook bank's
`voices --bank_per_voice` (pipeline/voices.py: the raw score ranks a
voice's clips much as the music-free one does, and with 40 clips the standing clip of each of the four voices tried was
unchanged). On that episode the 40 kept clips against the 145 of the whole recording cleaned: best clip 2.92 against
2.91 (UTMOS), median 2.45 against 2.26, all nine cells filled; 28 have the same cut, and those score as they do cleaned
within the whole (median +0.02, at most 0.29 apart). --clean_clips 0 cleans the whole recording whatever its length.
A shorter upload is cleaned whole, as before.

One speaker per call. A recording with several speakers needs diarization first: build_voice() takes, per file, the time
spans of one speaker (--spans), so a diarization step can call it once per speaker it found; sentences outside the spans
are left out, and a clip never runs across another speaker's sentence.

Progress for the studio: lines `@@ {json}` on stdout ({stage, frac, msg}; the last one {done, voice, clips, dropped,
chosen: null or {clips, of, mins, of_mins} when only the best stretches of a long upload were cleaned, stages: seconds per step}).
Usage: kakapo addvoice --name 老周 a.mp3 b.m4a [--clean] [--gender 男 --age 中年 --about "退休的老船长"]
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

from kakapo import config
from kakapo.tts.base import tidy

HAN_OR_WORD = re.compile(r"[\w]")  # a character that has its own timestamp (not punctuation)
MIN_S, JOIN_S, MAX_S, MAX_GAP, REACH = 3.0, 9.0, 10.5, 1.0, 0.3
CLEAN_CLIPS = 40  # of a long upload with --clean, the clips that are cleaned and kept (see the module text)
PAD = 0.5  # audio on either side of a stretch that is cleaned on its own: context for the separator, room to place the cuts again
ATYPICAL = 0.2  # the share of a long upload's stretches, the least like the voice, that is not chosen from (`voices` drops the same fifth)
GENDERS = ("男", "女")


def join_text(parts):
    """Sentences -> one clip's text: Chinese runs on, words in Latin letters keep a space between sentences."""
    out = ""
    for p in parts:
        out += (" " if out and re.search(r"[A-Za-z0-9,.?!:;]$", out) and re.match(r"[A-Za-z0-9]", p) else "") + p
    return out


def emit(**msg):
    print("@@ " + json.dumps(msg, ensure_ascii=False), flush=True)


def plan_clips(sentences, total, spans=None, min_s=MIN_S, join_s=JOIN_S, max_s=MAX_S, max_gap=MAX_GAP):
    """Sentences [{start, end, text}] (seconds) of one file -> clips [{start, end, text}] cut at sentence boundaries.
    spans: [[start, end], ...] where the wanted speaker talks (None = the whole file); other sentences are left out and
    end the clip before them. Returns (clips, dropped: {short, long, other_speaker})."""
    sents = sorted((s for s in sentences if s["end"] > s["start"]), key=lambda s: s["start"])
    mine = lambda s: spans is None or any(a - 0.2 <= s["start"] and s["end"] <= b + 0.2 for a, b in spans)
    groups, cur, dropped = [], [], {"short": 0, "long": 0, "other_speaker": 0}

    def close():
        if cur:
            groups.append(list(cur))
            cur.clear()

    for s in sents:
        if not mine(s):
            dropped["other_speaker"] += 1
            close()
            continue
        if s["end"] - s["start"] > max_s:
            dropped["long"] += 1
            close()
            continue
        if cur and (s["start"] - cur[-1]["end"] > max_gap or s["end"] - cur[0]["start"] > join_s):
            close()
        cur.append(s)
    close()
    if not sents and spans is None and min_s <= total <= max_s:  # nothing recognised (another language?): a short file is one clip
        groups = [[{"start": 0.0, "end": total, "text": ""}]]
    clips = []
    for g in groups:
        a, b = max(g[0]["start"], 0.0), min(g[-1]["end"], total)
        if b - a < min_s:
            dropped["short"] += 1
            continue
        clips.append({"start": round(a, 3), "end": round(b, 3), "text": join_text(s["text"] for s in g)})
    return clips, dropped


def snap_to_pauses(clips, y, sr, reach=REACH, frame=0.02, hop=0.01):
    """Move every clip edge to the quietest point within `reach` seconds of it (the middle of the quietest 20 ms frame;
    of near-silent frames, the one closest to the edge). Two clips that meet at a boundary still meet after it."""
    import numpy as np

    n, h = int(frame * sr), int(hop * sr)
    if len(y) < n:
        return clips
    frames = np.lib.stride_tricks.sliding_window_view(y, n)[::h]
    rms = np.sqrt(np.mean(np.square(frames), axis=1))
    centre = (np.arange(len(rms)) * h + n / 2) / sr

    def snap(t):
        k = np.flatnonzero(np.abs(centre - t) <= reach)
        if not len(k):
            return t
        quiet = k[rms[k] <= rms[k].min() * 1.5 + 1e-5]
        return float(centre[quiet[np.argmin(np.abs(centre[quiet] - t))]])

    total = len(y) / sr
    out = []
    for c in clips:
        a = 0.0 if c["start"] <= reach else snap(c["start"])
        b = total if total - c["end"] <= reach else snap(c["end"])
        out.append({**c, "start": round(a, 3), "end": round(b, 3)})
    return out


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def remove_music(inputs, out_dir, progress=None):
    """Every input -> out_dir/<its stem>.wav without the music, 32 kHz mono. progress(done, of) is called after each file.
    Returns the output paths. Made by the worker of the plugin that answers the "separate" step (pipeline/separate.py
    separate_files: the file decoded to 44.1 kHz stereo, the whole of it given to the model at once, its voice written at
    32 kHz mono). Raises steps.Unavailable, with the sentence for the user, when no plugin can remove music here, and
    RuntimeError("music removal failed: ...") when the model failed on a file."""
    from kakapo.pipeline import separate as sep

    return sep.separate_files(inputs, out_dir, progress)


def decode(files, work, clean, progress=None):
    """Every file -> work/src_<k>.wav, 32 kHz mono; with clean, the music removed first."""
    out = [os.path.join(work, f"src_{k}.wav") for k in range(len(files))]
    if not clean:
        for f, o in zip(files, out):
            ffmpeg("-i", f, "-ac", "1", "-ar", "32000", o)
        return out
    named = []  # the separator names its output after the input file
    for k, f in enumerate(files):
        dst = os.path.join(work, f"in_{k}" + os.path.splitext(f)[1].lower())  # never the output's own name: a .wav input would be deleted below
        shutil.copyfile(f, dst)
        named.append(dst)
    for n, c, o in zip(named, remove_music(named, os.path.join(work, "clean"), progress), out):
        os.replace(c, o)
        os.remove(n)
    return out


TARGET_DB = -20.0  # loudness every recording is brought to (RMS of its speech, dB below full scale)
PEAK_DB = -1.0  # ... without its loudest sample passing this
MAX_BOOST_DB = 30.0  # a recording quieter than this allows is mostly noise: it is not raised further


def speech_db(y, sr):
    """RMS level in dB of the speech in y, its pauses not counted (one level for the whole recording, so its soft and
    loud passages both count); None for silence."""
    import numpy as np

    from kakapo.runtime.voice_levels import active_db

    n = int(0.05 * sr)
    frames = y[:len(y) // n * n].reshape(-1, n)
    return active_db(np.mean(np.square(frames), axis=1))


def speech_gain(y, sr, target_db=TARGET_DB):
    """The gain in dB that brings the speech in y (its pauses not counted) to target_db without its loudest sample
    passing PEAK_DB; 0 for silence and for a change under half a dB."""
    import numpy as np

    db, peak = speech_db(y, sr), float(np.abs(y).max(initial=0.0))
    if db is None or peak <= 0:
        return 0.0
    gain = float(min(target_db - db, PEAK_DB - 20 * np.log10(peak), MAX_BOOST_DB))
    return round(gain, 1) if abs(gain) >= 0.5 else 0.0


def voice_gain(paths, target_db=TARGET_DB):
    """The one gain in dB for all of a voice's clips that brings their median speech level to target_db (0 for silence
    and for a change under half a dB). One gain per voice, not per clip: a voice's soft clips stay softer than its loud
    ones (its moods and the director's louder / quieter clips keep their meaning), while voices no longer differ."""
    import statistics

    dbs = [d for p in paths if (d := speech_db(*_read(p))) is not None]
    if not dbs:
        return 0.0
    gain = min(target_db - statistics.median(dbs), MAX_BOOST_DB)
    return round(gain, 1) if abs(gain) >= 0.5 else 0.0


def _read(path):
    import soundfile as sf

    return sf.read(path, dtype="float32")


def apply_gain(path, gain_db):
    """Raise or lower a clip in place by gain_db, keeping its file format; peaks pushed past PEAK_DB go through the
    look-ahead limiter rather than lowering the whole clip."""
    import soundfile as sf

    from kakapo.tts.engine import limit

    y, sr = _read(path)
    sf.write(path, limit(y * 10 ** (gain_db / 20), sr, 10 ** (PEAK_DB / 20)), sr, subtype=sf.info(path).subtype)


def level_voices(bank=None, names=None):
    """Bring each recorded voice of a bank (its voices.json) to TARGET_DB with voice_gain, so lines played one after
    another do not change loudness with the speaker. Only the studio's own clip files are changed: a voice with a clip
    elsewhere is left as it is. The clips' measured loudness moves with them, and lines and codes made from changed clips
    are dropped from the cache (they would keep the old loudness). Returns {voice: gain in dB}."""
    from kakapo.tts.base import VoiceBank

    bank = bank or VoiceBank()
    mine = os.path.realpath(bank.custom) + os.sep
    gains, changed = {}, []
    for name in names or list(bank.custom_voices):
        refs = [dict(r) for r in bank.custom_voices.get(name, [])]
        files = [os.path.realpath(os.path.join(bank.root, r["audio"])) for r in refs]
        if not refs or not all(f.startswith(mine) and os.path.isfile(f) for f in files):
            continue
        gains[name] = g = voice_gain(files)
        if not g:
            continue
        for r, f in zip(refs, files):
            apply_gain(f, g)
            if r.get("loud") is not None:
                r["loud"] = round(r["loud"] + g, 1)
            r["level_db"] = round(r.get("level_db", 0.0) + g, 1)
        bank.add_custom_clips(name, refs)
        changed += [r["audio"] for r in refs]
    if changed:
        bank.forget_clips(changed)
    return gains


def level(wavs, target_db=TARGET_DB):
    """Bring each decoded recording to the same speech loudness, in place: one gain per file (its own loud and soft
    passages keep their relation), so a quietly recorded voice does not make quiet speech and the recogniser hears it
    well. Returns the gains in dB."""
    import soundfile as sf

    gains = []
    for w in wavs:
        y, sr = sf.read(w, dtype="float32")
        gains.append(speech_gain(y, sr, target_db))
        if gains[-1]:
            sf.write(w, y * 10 ** (gains[-1] / 20), sr)
    return gains


def recognise(wavs):
    """Qwen3-ASR + Qwen3-ForcedAligner (kakapo.asr, in the ASR environment; the models `ingest` uses) -> per file
    [{start, end, text, ts}] in seconds: clauses cut after each punctuation mark Qwen writes, ts one (start, end) per
    word character. Qwen hears Chinese, English and 28 other languages itself, so a recording in another language needs
    no second recogniser (before 2026-12-02 Paraformer-zh heard every recording and Whisper heard non-Chinese clips again)."""
    from kakapo import asr

    return [[{**s, "text": tidy(s["text"])} for s in sents] for sents in asr.sentences(wavs)]


def split_at_silences(sentences, y, sr, longest=MAX_S, min_pause=0.35, frame=0.02):
    """Sentences longer than `longest` cut at the silences inside them, found in the audio. The punctuation model can
    write a whole reading of short phrases as one sentence (one 。 at the end), which would otherwise be dropped as too
    long. Each piece takes the characters whose timestamps fall in it (punctuation goes with the character before)."""
    import numpy as np

    if len(y) == 0:
        return sentences
    y = y if y.ndim == 1 else y.mean(1)
    n = int(frame * sr)
    rms = np.sqrt(np.mean(np.square(y[:len(y) // n * n].reshape(-1, n)), axis=1)) if len(y) >= n else np.zeros(1)
    quiet = rms < rms.max() * 10 ** (-30 / 20)  # 30 dB under the loudest frame
    out = []
    for s in sentences:
        if s["end"] - s["start"] <= longest:
            out.append(s)
            continue
        a, b = int(s["start"] / frame) + 1, int(s["end"] / frame) - 1
        cuts, k = [], a
        while k < b:
            if quiet[k]:
                j = k
                while j < b and quiet[j]:
                    j += 1
                if (j - k) * frame >= min_pause:
                    cuts.append((k + j) / 2 * frame)
                k = j
            k += 1
        if not cuts:
            out.append(s)
            continue
        bounds = [s["start"]] + cuts + [s["end"]]
        chars = [c for c in s["text"]]
        ts = s.get("ts") or []
        pieces = [[] for _ in range(len(bounds) - 1)]
        t = 0  # the timestamp of each spoken character; punctuation follows the character before it
        for c in chars:
            spoken = HAN_OR_WORD.match(c) is not None
            when = ts[min(t, len(ts) - 1)][0] if ts else s["start"]
            piece = next((i for i in range(len(bounds) - 1) if when < bounds[i + 1]), len(bounds) - 2)
            pieces[piece].append(c)
            t += spoken
        for i in range(len(bounds) - 1):
            out.append({"start": bounds[i], "end": bounds[i + 1], "text": "".join(pieces[i]).strip(), "ts": []})
    return out


def measure(refs, root, scorer):
    """Fill own_sim, quality, rate, f0, loud and the levels for every clip of one voice (all of its clips together)."""
    import librosa
    import numpy as np
    import soundfile as sf
    import torch
    import torchaudio

    from kakapo.pipeline.delivery import add_levels
    from kakapo.speech_models import syllables

    embs = []
    for r in refs:
        path = os.path.join(root, r["audio"])
        embs.append(scorer.emb(path))
        if r.get("quality") is not None and r.get("f0") is not None:
            continue
        y16 = librosa.load(path, sr=16000, mono=True)[0]
        r["quality"] = round(scorer.utmos(y16), 3)
        with torch.inference_mode():
            f0 = torchaudio.functional.detect_pitch_frequency(torch.from_numpy(y16)[None], 16000, freq_low=60, freq_high=500)[0]
        r["f0"] = round(float(f0.median()), 1)
        y = sf.read(path)[0]
        r["loud"] = round(float(20 * np.log10(np.sqrt(np.mean(np.square(y))) + 1e-9)), 1)
    for r in refs:  # syllables per second, also for clips measured before English lines had a rate
        if r.get("rate") is None and r.get("dur"):
            r["rate"] = round(syllables(r["text"]) / r["dur"], 2) if syllables(r["text"]) else None
    own = [e for r, e in zip(refs, embs) if not r.get("made")] or embs  # the voice is its own clips, not those made from them
    c = np.mean(own, 0)
    c = c / (np.linalg.norm(c) + 1e-9)
    for r, e in zip(refs, embs):
        r["own_sim"] = round(float(e @ c), 4)
    add_levels(refs)


# Estimate mood relative to a speaker’s own baseline. A small sample makes that baseline unstable.
MOOD_CLIPS = 20


def label_moods(refs, root, scorer, least=MOOD_CLIPS):
    """The mood model's scores (kakapo/emotion.py) for the clips that have none from it (emotion_scores; emotion_abs,
    its top label; emotion_model), then every clip's mood relative to the voice (pipeline/moods.py), or "neutral" for all
    while the voice has fewer than `least`. Scores of an earlier model (emotion2vec+, before 2026-12-02) are made again:
    a voice's clips are compared with each other, so they must come from the same model."""
    from kakapo.emotion import NAME
    from kakapo.pipeline.moods import relative_moods

    made = [r for r in refs if r.get("made")]  # mood clips made for the voice (casting/design.voice_moods) keep the mood they were made in
    refs = [r for r in refs if not r.get("made")]
    for r in refs:
        if not r.get("emotion_scores") or r.get("emotion_model") != NAME:
            r["emotion_scores"] = scorer.emotions(os.path.join(root, r["audio"]))
            r["emotion_abs"], r["emotion_model"] = max(r["emotion_scores"], key=r["emotion_scores"].get), NAME
    if len(refs) >= least:
        return relative_moods(refs) + made
    for r in refs:
        r["emotion"], r["emotion_score"] = "neutral", 0
    return refs + made


def relabel(name, bank=None, scorer=None):
    """Label the moods of a voice's own recorded clips (label_moods), for a voice added before clips had them. Returns
    {mood: clips}."""
    import collections

    from kakapo.speech_models import Scorer
    from kakapo.tts.base import VoiceBank

    bank = bank or VoiceBank()
    refs = [dict(r) for r in bank.custom_voices.get(name, []) if os.path.isfile(os.path.join(bank.root, r["audio"]))]
    if not refs:
        raise ValueError(f"no recorded clips of {name!r} in this bank")
    label_moods(refs, bank.root, scorer or Scorer(asr=False))
    bank.add_custom_clips(name, refs)
    return dict(collections.Counter(r["emotion"] for r in refs).most_common())


def voice_card(refs, bank, gender, age, about, narrator="NARRATOR"):
    """A voice card (casting/cards.py format) from the uploader's description and the clips measured next to the narration
    (the clips of the bank's narration voice; without one the card has no ratios)."""
    import collections

    import numpy as np

    med = lambda rs, k: float(np.median(v)) if (v := [r[k] for r in rs if r.get(k) is not None]) else None
    sound = {"moods": dict(collections.Counter(r.get("emotion", "neutral") for r in refs).most_common(3)), "clips": len(refs)}
    narr = bank.get(narrator) or []
    for key, name in (("f0", "pitch_vs_narration"), ("rate", "rate_vs_narration")):
        a, b = med(refs, key), med(narr, key)
        if a and b:
            sound[name] = round(a / b, 2)
    a, b = med(refs, "loud"), med(narr, "loud")
    if a is not None and b is not None:
        sound["loudness_vs_narration_db"] = round(a - b, 1)
    about = (about or "").strip()
    profile = {"gender": gender, "age": age or "不明", "identity": about or "不明", "personality": [], "speech": "不明", "summary": about or "不明"}
    return {"profile": profile, "sound": sound, "custom": True}


def choose(cands, keep):
    """Of a long upload's stretches (measured as recorded: quality, own_sim and the pace and pitch levels), the `keep`
    worth cleaning: the best by recording quality, taken in turns from the voice's pace x pitch cells, the least typical
    fifth left out while enough others remain. Returns their indices, in the order of the recording."""
    import numpy as np

    from kakapo.pipeline.voices import spread_pick

    idx = list(range(len(cands)))
    if len(idx) <= keep:
        return idx
    sim = [c.get("own_sim", 0) for c in cands]
    cutoff = np.percentile(sim, 100 * ATYPICAL)
    typical = [i for i in idx if sim[i] >= cutoff]
    pool = typical if len(typical) >= keep else idx
    return sorted(spread_pick(pool, keep, lambda i: (cands[i].get("rate_level"), cands[i].get("f0_level")), lambda i: cands[i].get("quality") or 0))


def clean_stretches(spots, work, progress=None):
    """Remove the music from stretches of the uploaded files: spots [(file, start, end)] in seconds. Each is cut from its
    file with PAD seconds around it and cleaned on its own; the cuts are then placed again, in the quietest point near
    them in the cleaned audio. Returns per spot (audio at 32 kHz mono, start, end), the times in the file's own."""
    import soundfile as sf

    pieces = [os.path.join(work, "pieces", f"p{i:04d}.wav") for i in range(len(spots))]
    os.makedirs(os.path.join(work, "pieces"), exist_ok=True)
    lead = [min(PAD, a) for _, a, _ in spots]

    def cut(i):
        f, a, b = spots[i]
        ffmpeg("-ss", f"{a - lead[i]:.3f}", "-t", f"{b - a + lead[i] + PAD:.3f}", "-i", f, pieces[i])

    with ThreadPoolExecutor(8) as ex:
        list(ex.map(cut, range(len(spots))))
    out = []
    for i, w in enumerate(remove_music(pieces, os.path.join(work, "clean"), progress)):
        y, sr = sf.read(w, dtype="float32")
        c = snap_to_pauses([{"start": lead[i], "end": lead[i] + spots[i][2] - spots[i][1]}], y, sr)[0]
        at = spots[i][1] - lead[i]  # where the piece starts in its file
        out.append((y[int(c["start"] * sr): int(c["end"] * sr)], round(at + c["start"], 3), round(at + c["end"], 3)))
    return out


def build_voice(name, files, clean=False, spans=None, gender=None, age=None, about="", bank=None, keep_work=False, clean_clips=CLEAN_CLIPS):
    """Recordings of one speaker -> clips of the voice `name` in the studio's voice bank. spans: {file: [[start, end], ...]}
    restricts each file to one speaker's time spans (from diarization); files missing from it are used whole.
    clean_clips: with clean, an upload longer than this many clips amount to has only its best stretches cleaned, at most
    this many (module text); 0 = the whole recording is cleaned whatever its length.
    Returns {voice, clips (added), total (clips of the voice), dropped, secs, gain_db (the loudness change per file),
    chosen (None, or when some stretches of a long upload were not cleaned {clips, of, mins, of_mins}: the stretches cleaned
    and kept of those found, and their minutes of the upload's), stages (seconds per step)}."""
    import numpy as np
    import soundfile as sf

    from kakapo.speech_models import Scorer
    from kakapo.tts.base import VoiceBank, portable

    t0 = time.time()
    bank = bank or VoiceBank()
    name = name.strip()
    if not name:
        raise ValueError("the voice needs a name")
    for f in files:
        if not os.path.isfile(f):
            raise ValueError(f"no such file: {f}")
    work = tempfile.mkdtemp(prefix="addvoice_", dir=bank.custom)
    took, now = {}, [None, t0]

    def stage(step, frac=None, msg=""):
        """Start a step: its seconds are counted in `took` until the next one starts; with frac, the studio is told."""
        if now[0]:
            took[now[0]] = round(took.get(now[0], 0) + time.time() - now[1], 1)
        now[:] = [step, time.time()]
        if frac is not None:
            emit(stage=step, frac=frac, msg=msg)

    try:
        stage("decode", 0.02, f"{len(files)} file(s)")
        wavs = decode(files, work, False)
        mins = sum(sf.info(w).duration for w in wavs) / 60
        # cleaning the chosen clips only pays when the upload is longer than those clips with the audio around them
        late = clean and clean_clips > 0 and mins * 60 > clean_clips * (JOIN_S + 2 * PAD)
        if clean and not late:
            stage("remove music", 0.05, f"{len(files)} file(s), {mins:.1f} min")
            wavs = decode(files, work, True, lambda k, n: emit(stage="remove music", frac=round(0.05 + 0.3 * k / n, 3), msg=f"file {k} of {n}"))
        stage("level")
        gains = level(wavs)
        print("loudness: " + ", ".join(f"{os.path.basename(f)} {g:+.1f} dB" for f, g in zip(files, gains)), flush=True)
        raised = [g for g in gains if g >= 6]
        stage("recognise", 0.1 if late else 0.35, "finding sentences and pauses" + (f" (a quiet recording was made {max(raised):.0f} dB louder)" if raised else ""))
        sentences = recognise(wavs)
        stage("cut", 0.3 if late else 0.6, "cutting clips at pauses")
        out_dir = bank.voice_dir(name)
        dest = os.path.join(work, "found") if late else out_dir  # of a long upload only the chosen stretches reach the voice
        os.makedirs(out_dir, exist_ok=True)
        os.makedirs(dest, exist_ok=True)
        new, spots, digests, dropped = [], [], [], {"short": 0, "long": 0, "other_speaker": 0}
        clip_id = lambda k, start: "custom_" + hashlib.sha1(f"{name}|{digests[k]}|{start}".encode()).hexdigest()[:12]
        # clip paths are kept relative to the workspace, so a workspace can be copied or moved
        ref = lambda k, cid, text, start, end: {"id": cid, "audio": portable(os.path.join(out_dir, cid + ".wav"), bank.root), "text": text, "dur": round(end - start, 2),
                                                "src": os.path.basename(files[k]), "start": start, "emotion": "neutral", "emotion_score": 0}
        for k, (f, w, sents) in enumerate(zip(files, wavs, sentences)):
            total = sf.info(w).duration
            y, sr = sf.read(w)
            sents = split_at_silences(sents, y, sr)
            plan, why = plan_clips(sents, total, (spans or {}).get(f))
            for reason, count in why.items():
                dropped[reason] += count
            with open(f, "rb") as fh:
                digest = hashlib.sha1()
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    digest.update(chunk)
                digests.append(digest.hexdigest())
            plan = snap_to_pauses(plan, y, sr)
            if plan:  # the voice's own clips at the target level: in a recording of several speakers one may be quieter than the rest
                own = speech_gain(np.concatenate([y[int(c["start"] * sr): int(c["end"] * sr)] for c in plan]).astype(np.float32), sr)
                y, gains[k] = y * 10 ** (own / 20), round(gains[k] + own, 1)
            for c in plan:
                r = ref(k, clip_id(k, c["start"]), c["text"], c["start"], c["end"])
                r["audio"] = portable(os.path.join(dest, r["id"] + ".wav"), bank.root)
                sf.write(os.path.join(bank.root, r["audio"]), y[int(c["start"] * sr): int(c["end"] * sr)], sr)
                new.append(r)
                spots.append((k, c["start"], c["end"]))
        if not new:
            raise ValueError(f"no usable clip: every stretch of speech was under {MIN_S:.0f} s or over {MAX_S:.1f} s without a pause ({dropped})")
        scorer, chosen = Scorer(asr=False), None
        if late:
            pick = list(range(len(new)))
            if len(new) > clean_clips:
                stage("choose", 0.35, f"{len(new)} stretches found: choosing the {clean_clips} best recorded across the voice's pace and pitch")
                measure(new, bank.root, scorer)
                pick = choose(new, clean_clips)
                chosen = {"clips": len(pick), "of": len(new), "of_mins": round(mins, 1)}
            stage("remove music", 0.45, f"{len(pick)} clips")
            cleaned = clean_stretches([(files[spots[i][0]], *spots[i][1:]) for i in pick], work,
                                      lambda k, n: emit(stage="remove music", frac=round(0.45 + 0.4 * k / n, 3), msg=f"clip {k} of {n}"))
            found, new = new, []
            for k in sorted({spots[i][0] for i in pick}):  # one gain per file, from its cleaned clips
                mine = [(i, c) for i, c in zip(pick, cleaned) if spots[i][0] == k]
                gains[k] = speech_gain(np.concatenate([c[0] for _, c in mine]), 32000)
                for i, (y, start, end) in mine:
                    r = ref(k, found[i]["id"], found[i]["text"], start, end)  # the id it has uncleaned: uploading again replaces it
                    if chosen:
                        r["raw_quality"] = found[i]["quality"]  # of the stretch as recorded, which it was chosen by
                    sf.write(os.path.join(bank.root, r["audio"]), y * 10 ** (gains[k] / 20), 32000)
                    new.append(r)
            if chosen:
                chosen["mins"] = round(sum(r["dur"] for r in new) / 60, 1)
        stage("measure", 0.88 if late else 0.7, f"{len(new)} clips: typicality, quality, pace, pitch, mood")
        ids = {r["id"] for r in new}
        refs = [dict(r) for r in bank.custom_voices.get(name, []) if r["id"] not in ids and os.path.isfile(os.path.join(bank.root, r["audio"]))] + new
        measure(refs, bank.root, scorer)
        label_moods(refs, bank.root, scorer)  # after cleaning: the mood of the audio that is kept
        narrator = bank.narrator() if bank.narrator() != name else None  # a voice is not compared with itself
        card = voice_card(refs, bank.bank, gender, age, about, narrator) if gender in GENDERS and name not in bank.built_voices else None  # an audiobook voice keeps its card
        bank.add_custom_clips(name, refs, card)
        stage(None)
        result = {"voice": name, "clips": len(new), "total": len(refs), "dropped": dropped, "secs": round(time.time() - t0, 1), "card": card is not None,
                  "gain_db": gains, "chosen": chosen, "stages": took}
        emit(done=True, **result)
        return result
    finally:
        if not keep_work:
            shutil.rmtree(work, ignore_errors=True)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kakapo addvoice", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", help="recordings of the speaker (any format ffmpeg reads)")
    ap.add_argument("--name", required=True, help="name of the voice: a new one, or one of the bank to add clips to (an audiobook voice's join its own)")
    ap.add_argument("--clean", action="store_true", help="remove background music first (needs the music-removal model set up under Models)")
    ap.add_argument("--spans", help="JSON file {audio file: [[start, end], ...]}: use only these time spans (one speaker of a diarized recording)")
    ap.add_argument("--gender", choices=GENDERS, help="the character's gender; with it a voice card is written, so automatic casting can choose the voice")
    ap.add_argument("--age", choices=["儿童", "青年", "中年", "老年"], help="the character's age band (for the voice card)")
    ap.add_argument("--about", default="", help="one sentence about the character (for the voice card)")
    ap.add_argument("--clean_clips", type=int, default=CLEAN_CLIPS, help="with --clean, of an upload longer than this many clips amount to "
                    "(%(default)s: over about 7 minutes), clean only its best recorded stretches, at most this many; 0 = clean the whole recording")
    ap.add_argument("--keep_work", action="store_true", help="keep the intermediate audio (debugging)")
    ap.add_argument("--relabel", action="store_true", help="no recordings: label the moods of the voice's recorded clips "
                    "(for a voice added before clips had moods)")
    ap.add_argument("--level", action="store_true", help="no recordings: bring the voice's recorded clips to the usual loudness, "
                    "one gain for the whole voice (--name '*': every recorded voice of the bank); lines made from them are remade")
    args = ap.parse_args(argv)
    from kakapo.services import steps  # steps.Unavailable: no plugin makes a step here; its sentence says what to do

    if args.level:
        config.enter_workspace()
        for name, g in level_voices(names=None if args.name == "*" else [args.name]).items():
            print(f"voice {name}: {g:+.1f} dB", flush=True)
        return 0
    if args.relabel:
        config.enter_workspace()
        try:
            print(f"voice {args.name}: moods {relabel(args.name)}", flush=True)
        except (ValueError, steps.Unavailable) as ex:
            print(f"error: {ex}", file=sys.stderr, flush=True)
            return 2
        return 0
    if not args.files:
        ap.error("give the recordings (or --relabel, --level)")
    files = [os.path.abspath(f) for f in args.files]
    config.enter_workspace()
    spans = None
    if args.spans:
        with open(args.spans) as f:
            spans = {os.path.abspath(k): v for k, v in json.load(f).items()}
    try:
        r = build_voice(args.name, files, args.clean, spans, args.gender, args.age, args.about, keep_work=args.keep_work, clean_clips=args.clean_clips)
    except (ValueError, steps.Unavailable) as ex:
        print(f"error: {ex}", file=sys.stderr, flush=True)
        return 2
    c = r["chosen"]
    print(f"voice {r['voice']}: {r['clips']} new clips ({r['total']} in all), dropped {r['dropped']}, {r['secs']} s"
          + (f"; cleaned and kept the {c['clips']} best recorded of {c['of']} stretches ({c['mins']} of {c['of_mins']} min)" if c else ""), flush=True)
    print("seconds per step: " + ", ".join(f"{k} {v}" for k, v in r["stages"].items()), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
