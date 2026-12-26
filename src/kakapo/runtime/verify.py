"""`kakapo plugins verify <id>`: whether a set-up model does the studio's work, on this computer, with its real
weights (docs/design/VERIFY.md). It STARTS THE MODEL'S WORKER, and the workers of the models that check it.

    speak/1       a short audiobook scene (a narrator and two characters, seven lines) in each of English and Chinese
                  that the model speaks, each voice its own preset or a clip of its own; every line is heard by the
                  studio's recogniser for that language (word or character error rate), its voices are compared by
                  voiceprint (each voice's lines nearer one another than any other voice's), and its audio is looked
                  at (silent, clipped, talking on far longer than the words need)
    transcribe/1  the same scene, said by a speech model set up here and joined into one recording, heard by the model
                  (error rate against the scene's words; its segments inside the recording and in order)
    music/1       two prompts of 8 s; sfx/1 three prompts of 4 s: the length asked for, not silent, not clipped

The verdict is "passed", "failed", or "unheard" (a speech model's lines were made and look right, but no recogniser
for that language is set up here, so nobody heard them). It is kept in <workspace>/work/verified.json by plugin id,
with the plugin's version and variant; the lines and a report.json are kept in <workspace>/work/verify/<id>/<when>/
to listen to. It is a tool for the studio's maintainers, not a step for users: with --ship, a model of a bundled
runtime's result goes into that runtime's tried.toml, which ships with the studio, and a family that passed is "tried
with the studio" for everyone (hub.Runtime.families)."""
from __future__ import annotations

import json
import re
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from kakapo.runtime import registry as rg
from kakapo.storage import write_json

CONTRACTS = ("speak/1", "transcribe/1", "music/1", "sfx/1")
LANGS = ("en", "zh")
# the scene: (voice, line). A narrator and two characters; every voice speaks at least twice, so its lines can be
# compared with one another by voiceprint.
SCENE = {
    "en": [("narrator", "The rain had stopped by the time Maya reached the lighthouse, and the sea was quiet again."),
           ("maya", "Is anyone up there? I saw the lamp go out an hour ago."),
           ("narrator", "A door creaked open above her, and an old man leaned over the railing."),
           ("tom", "The lamp is fine. I only put it out to listen to the boats."),
           ("maya", "Then you heard them too, the bells out past the rocks?"),
           ("tom", "Every night this week, always at the same hour."),
           ("narrator", "He nodded slowly, and for a long moment neither of them said a word.")],
    "zh": [("narrator", "雨停的时候，林夏刚好走到灯塔下面，海面又安静了下来。"),
           ("maya", "上面有人吗？一个小时前我看见灯灭了。"),
           ("narrator", "头顶的一扇门吱呀一声开了，一位老人靠在栏杆上往下看。"),
           ("tom", "灯没有坏。我只是把它关了，好听听海上的船。"),
           ("maya", "那你也听见了吗？礁石外面的那些钟声？"),
           ("tom", "这个星期每天晚上都有，总是在同一个时候。"),
           ("narrator", "他慢慢点了点头，两个人很久都没有说话。")],
}
VOICES = {"narrator": None, "maya": "female", "tom": "male"}  # the gender a preset is chosen by
# what a voice that has to be cloned is given: a line said by a model that speaks in voices of its own
REF_TEXT = "Good evening. I will read a few lines for you, slowly and clearly."
PROMPTS = {"music/1": (("calm solo piano with soft strings, slow and warm", 8.0),
                       ("bright acoustic guitar folk tune with light percussion", 8.0)),
           "sfx/1": (("a wooden door creaks open slowly", 4.0), ("heavy rain on a tin roof", 4.0),
                     ("footsteps on gravel, walking", 4.0))}
# a line passes when it is heard at most this wrong; the scene, when its lines are on average
LINE_MAX, MEAN_MAX = 0.4, 0.15
SILENT_RMS, CLIPPED = 0.003, 0.005  # an RMS below this is silence; this share of samples at full scale is clipping
LONG_S = {"en": 0.12, "zh": 0.45}   # seconds per character beyond which a line went on talking (with 2 s to spare)


class NotReady(ValueError):
    """The sentence for a model verify cannot run: not set up, no variant here, a contract verify does not do."""


@dataclass
class Run:
    """One worker started as the studio starts it, for one plugin, kept until stop()."""
    plugin: object
    workspace: object
    log: str
    pool: object = None

    def __post_init__(self):
        from kakapo.runtime import plugin_try as pt
        from kakapo.runtime import plugins_cli as pc

        p = self.plugin
        how = pc.run_how(p.manifest, p.folder, p, self.workspace, who="verify")
        if not how["own_env"] or any("Not downloaded" in n for n in how["notes"]):
            raise NotReady(f"{p.name} is not set up here: `kakapo plugins setup {p.id}`, or Set up under Models.")
        self.pool = pt.start(p, how, self.workspace, self.log)

    def __call__(self, op, items, options=None) -> list:
        r = self.pool.run(self.plugin, op, items, options=options)
        got = {x.get("key"): x for x in r.get("items") or [] if isinstance(x, dict)}
        return [got.get(i["key"]) or {"ok": False, "error": {"message": "the worker gave no answer for it"}} for i in items]

    def stop(self):
        if self.pool is not None:
            self.pool.stop_all()


@dataclass
class Report:
    plugin: str
    name: str
    version: str
    variant: str
    contract: str
    folder: str
    family: str | None = None
    runtime: str | None = None
    parts: dict = field(default_factory=dict)  # lang or "all" -> {verdict, ...}
    said: list = field(default_factory=list)   # the lines printed, in order

    @property
    def verdict(self) -> str:
        vs = [p["verdict"] for p in self.parts.values()]
        return "failed" if not vs or "failed" in vs else "unheard" if "unheard" in vs else "passed"

    def say(self, line, out):
        self.said.append(line)
        print(line, file=out, flush=True)

    def as_dict(self) -> dict:
        return {"plugin": self.plugin, "name": self.name, "version": self.version, "variant": self.variant,
                "contract": self.contract, "family": self.family, "runtime": self.runtime, "verdict": self.verdict,
                "when": datetime.now().isoformat(timespec="seconds"), "folder": self.folder, "parts": self.parts}


# ---------------- what is measured
def look(path) -> dict:
    """{dur, rms, peak, clipped (share of samples at full scale)} of an audio file, or {"error"} when it cannot be read."""
    import numpy as np
    import soundfile as sf

    try:
        y, sr = sf.read(str(path), dtype="float32", always_2d=True)
    except Exception as e:  # no file, not audio
        return {"error": f"{type(e).__name__}: {e}"}
    y = y.mean(1) if y.shape[1] > 1 else y[:, 0]
    if not len(y):
        return {"dur": 0.0, "rms": 0.0, "peak": 0.0, "clipped": 0.0}
    return {"dur": round(len(y) / sr, 3), "rms": round(float(np.sqrt(np.mean(y ** 2))), 5),
            "peak": round(float(np.abs(y).max()), 4), "clipped": round(float(np.mean(np.abs(y) >= 0.999)), 5)}


def faults(a, text=None, lang=None, dur=None) -> list:
    """What is wrong with audio look() describes, in words: silent, clipped, far longer than its words need, or not
    the length asked for."""
    if "error" in a:
        return [f"its file cannot be read ({a['error']})"]
    out = []
    if a["rms"] < SILENT_RMS:
        out.append("silent")
    if a["clipped"] > CLIPPED:
        out.append(f"clipped ({a['clipped']:.1%} of samples at full scale)")
    if text and a["dur"] > 2 + LONG_S.get(lang, 0.2) * len(text):
        out.append(f"{a['dur']:.1f} s for {len(text)} characters: it went on talking")
    if dur and abs(a["dur"] - dur) > 0.25 * dur:
        out.append(f"{a['dur']:.1f} s where {dur:g} s was asked")
    return out


def words(text, lang) -> list:
    """The units an error rate counts: Chinese characters, or lower-case words without punctuation."""
    if lang == "zh":
        return re.findall(r"[一-鿿]", text)
    return re.findall(r"[a-z0-9']+", text.lower().replace("’", "'"))


def error_rate(ref, hyp, lang) -> float:
    """Word (en) or character (zh) error rate: edits to turn what was heard into the words, over the words."""
    from kakapo.speech_models import edit_rate

    return round(edit_rate(words(ref, lang), words(hyp, lang)), 3)


def apart(vectors, voices) -> dict:
    """Whether each voice's lines are nearer one another than any other voice's: the lowest cosine similarity of two
    lines of one voice, the highest of two lines of different voices, and apart = lowest > highest."""
    import numpy as np

    v = [np.asarray(x, dtype=np.float32) / (np.linalg.norm(x) + 1e-9) for x in vectors]
    same, other = [], []
    for i in range(len(v)):
        for j in range(i + 1, len(v)):
            (same if voices[i] == voices[j] else other).append(float(v[i] @ v[j]))
    lo, hi = (min(same) if same else 1.0), (max(other) if other else -1.0)
    return {"same_min": round(lo, 3), "other_max": round(hi, 3), "apart": lo > hi}


# ---------------- the models that check
def ready(p, ws) -> bool:
    from kakapo.runtime import setup as su

    try:
        return p.variant is not None and bool(su.state(p, ws)["ready"])
    except Exception:  # a plugin whose state cannot be read is not used
        return False


def hearer(reg, lang, ws, but=None):
    """The set-up plugin that hears `lang` for the studio: the line check's ("judge") for Chinese, the transcription
    step's ("asr") for the rest, else any set-up transcribe/1 of that language; None when there is none."""
    from kakapo.services import steps

    named = [steps.default("judge" if lang == "zh" else "asr", reg), steps.default("asr", reg)]
    rest = sorted((p for p in reg.plugins() if p.manifest.serves("transcribe/1") and p.source != "external"), key=lambda p: (p.source != "bundled", p.id))
    for p in [x for x in named if x is not None] + rest:
        o = p.manifest.op("transcribe/1")
        if p.id != but and o is not None and (lang in o.languages or not o.languages) and ready(p, ws):
            return p
    return None


def voiceprinter(reg, ws):
    from kakapo.services import steps

    p = steps.default("voiceprint", reg)
    return p if p is not None and ready(p, ws) else None


def speaker(reg, lang, ws, but=None):
    """A set-up speech model that says `lang` in voices of its own (no clips needed), else one that clones; None."""
    from kakapo.services import speak

    found = [p for p in reg.plugins() if p.id != but and p.source != "external" and p.manifest.serves("speak/1") and speak.narrates(p)
             and lang in (p.manifest.op("speak/1").languages or ()) and ready(p, ws)]
    return min(found, key=lambda p: (not speak.own_voices(p.manifest.op("speak/1")), p.source != "bundled", p.id), default=None)


# ---------------- voices
def presets(o, lang) -> dict:
    """voice -> preset id for a model that speaks in its own voices: the narrator its default, the characters a woman's
    and a man's voice of the language, each different."""
    ps = [x for x in o.voice.presets if not x.lang or x.lang == lang] or list(o.voice.presets)
    out, used = {}, set()
    for v, gender in VOICES.items():
        pick = (next((x for x in ps if x.id == o.voice.default_preset and x.id not in used), None) if gender is None else None) \
            or next((x for x in ps if x.id not in used and (gender is None or x.gender == gender)), None) \
            or next((x for x in ps if x.id not in used), ps[0])
        out[v] = pick.id
        used.add(pick.id)
    return out


def voices(p, lang, reg, ws, tmp, logs, out) -> dict:
    """voice -> the speak/1 item's `voice` for model p: its presets, or clips said by another model in its own voices
    (NotReady when there is none set up here)."""
    from kakapo.services import speak

    o = p.manifest.op("speak/1")
    if speak.own_voices(o):
        return {v: {"preset": x} for v, x in presets(o, lang).items()}
    if o.voice is None or "clone" not in o.voice.modes:
        raise NotReady(f"{p.name} speaks in a voice of its own that it does not list, so it cannot read a chapter's voices.")
    q = next((x for x in reg.plugins() if x.id != p.id and x.manifest.serves("speak/1") and speak.own_voices(x.manifest.op("speak/1"))
              and "en" in x.manifest.op("speak/1").languages and ready(x, ws)), None)
    if q is None:
        raise NotReady(f"{p.name} clones voices from clips, and verify makes its clips with a model that speaks in voices "
                       "of its own (Kokoro): set one up first.")
    out(f"  The clips of the scene's voices are said by {q.name}.")
    ps = presets(q.manifest.op("speak/1"), "en")
    items = [{"key": v, "text": REF_TEXT, "lang": "en", "seed": 0, "voice": {"preset": x}, "out": str(tmp / f"ref-{v}.wav")}
             for v, x in ps.items()]
    run = Run(q, ws, logs(q))
    try:
        got = run("speak/1", items)
    finally:
        run.stop()
    bad = [i["key"] for i, r in zip(items, got) if not r.get("ok")]
    if bad:
        raise NotReady(f"{q.name} could not say the clips of the voices ({', '.join(bad)}).")
    return {i["key"]: {"refs": [{"audio": i["out"], "text": REF_TEXT}]} for i in items}


# ---------------- the checks
def hear(reg, lang, files, ws, logs, but=None):
    """What the recogniser for `lang` hears in each file: [text or None], and its name; (None, None) without one."""
    from kakapo.runtime import plugin_try as pt

    h = hearer(reg, lang, ws, but)
    if h is None:
        return None, None
    tmp = Path(tempfile.mkdtemp(prefix="vs-verify-hear-"))
    items = []
    for i, f in enumerate(files):
        wav = tmp / f"{i}.wav"
        pt._float_wav(str(f), str(wav))
        items.append({"key": str(i), "audio": str(wav), "lang": lang, "times": False})
    run = Run(h, ws, logs(h))
    try:
        got = run("transcribe/1", items)
    finally:
        run.stop()
    return [r.get("text") if r.get("ok") else None for r in got], h.name


def prints(reg, files, ws, logs):
    """The voiceprint of each file ([vector] or None), and the model's name; (None, None) without one."""
    from kakapo.runtime import plugin_try as pt

    v = voiceprinter(reg, ws)
    if v is None:
        return None, None
    tmp = Path(tempfile.mkdtemp(prefix="vs-verify-print-"))
    items = []
    for i, f in enumerate(files):
        wav = tmp / f"{i}.wav"
        pt._float_wav(str(f), str(wav), 16000, 1)
        items.append({"key": str(i), "audio": str(wav)})
    run = Run(v, ws, logs(v))
    try:
        got = run("embed_speaker/1", items)
    finally:
        run.stop()
    return [r.get("vector") if r.get("ok") else None for r in got], v.name


def timed(run, op, items) -> tuple:
    """(results, seconds the items after the first took): the first is run alone, so the model's loading is not counted."""
    first = run(op, items[:1])
    t = time.monotonic()
    rest = run(op, items[1:]) if len(items) > 1 else []
    return first + rest, time.monotonic() - t


def speak_scene(p, lang, reg, ws, folder, logs, out, rep):
    tmp = Path(tempfile.mkdtemp(prefix="vs-verify-"))
    vs = voices(p, lang, reg, ws, tmp, logs, lambda s: rep.say(s, out))
    items = [{"key": str(i), "text": t, "lang": lang, "seed": 0, "voice": vs[v], "out": str(folder / f"{lang}-{i + 1}-{v}.wav")}
             for i, (v, t) in enumerate(SCENE[lang])]
    run = Run(p, ws, logs(p))
    try:
        got, secs = timed(run, "speak/1", items)
    finally:
        run.stop()
    lines, made = [], []
    for i, ((v, t), item, r) in enumerate(zip(SCENE[lang], items, got)):
        line = {"voice": v, "text": t, "file": item["out"], "ok": bool(r.get("ok"))}
        if r.get("ok"):
            a = look(item["out"])
            line.update(a, faults=faults(a, t, lang))
            made.append(i)
        else:
            e = r.get("error") or {}
            line["faults"] = [f"not made: {e.get('message') or 'no answer'}"]
        lines.append(line)
    heard, by = hear(reg, lang, [lines[i]["file"] for i in made], ws, logs, but=p.id) if made else (None, None)
    for k, i in enumerate(made):
        if heard is not None:
            lines[i]["heard"] = heard[k]
            if heard[k] is None:
                lines[i]["faults"].append("the recogniser could not hear it")
            else:
                lines[i]["error_rate"] = error_rate(lines[i]["text"], heard[k], lang)
                if lines[i]["error_rate"] > LINE_MAX:
                    lines[i]["faults"].append(f"heard {lines[i]['error_rate']:.0%} wrong")
    vecs, vby = prints(reg, [lines[i]["file"] for i in made], ws, logs) if len(made) == len(lines) else (None, None)
    sep = apart(vecs, [lines[i]["voice"] for i in made]) if vecs and all(x is not None for x in vecs) else None
    rates = [x["error_rate"] for x in lines if "error_rate" in x]
    mean = round(sum(rates) / len(rates), 3) if rates else None
    audio = sum(x.get("dur", 0) for x in lines[1:])
    part = {"lines": lines, "heard_by": by, "voiceprint_by": vby, "voices": {v: x for v, x in vs.items() if "preset" in x},
            "mean_error_rate": mean, "apart": sep, "seconds": round(secs, 2), "audio_seconds": round(audio, 2),
            "speed": round(audio / secs, 2) if secs > 0 else None}
    bad = any(x["faults"] for x in lines) or (mean is not None and mean > MEAN_MAX) or (sep is not None and not sep["apart"])
    part["verdict"] = "failed" if bad else "unheard" if heard is None else "passed"
    rep.parts[lang] = part
    for x in lines:
        how = f"heard {x['error_rate']:.0%} wrong" if "error_rate" in x else "not heard"
        rep.say(f"  {x['voice']:8} {x.get('dur', 0):5.2f} s  {how:18} {'; '.join(x['faults']) or 'ok'}", out)
    if by:
        rep.say(f"  heard by {by}: {mean:.1%} wrong on average (at most {MEAN_MAX:.0%}, and {LINE_MAX:.0%} a line)", out)
    else:
        rep.say(f"  No recogniser for {lang} is set up here, so nobody heard the lines: their words are not checked.", out)
    if sep is not None:
        rep.say(f"  voices by {vby}: {'kept apart' if sep['apart'] else 'NOT kept apart'} (a voice's own lines at least "
                f"{sep['same_min']:.2f} alike, two voices at most {sep['other_max']:.2f})", out)
    else:
        rep.say("  No voiceprint model is set up here, so the voices were not compared.", out)
    if part["speed"]:
        rep.say(f"  speed: {part['speed']:.2f} s of speech a second, the model already loaded", out)


def transcribe_scene(p, lang, reg, ws, folder, logs, out, rep):
    import numpy as np
    import soundfile as sf

    q = speaker(reg, lang, ws, but=p.id)
    if q is None:
        rep.parts[lang] = {"verdict": "failed", "why": f"no speech model for {lang} is set up here to say the scene"}
        rep.say(f"  No speech model that says {lang} is set up here, so there is nothing to hear.", out)
        return
    rep.say(f"  The scene is said by {q.name}.", out)
    tmp = Path(tempfile.mkdtemp(prefix="vs-verify-"))
    vs = voices(q, lang, reg, ws, tmp, logs, lambda s: rep.say(s, out))
    items = [{"key": str(i), "text": t, "lang": lang, "seed": 0, "voice": vs[v], "out": str(tmp / f"{i}.wav")}
             for i, (v, t) in enumerate(SCENE[lang])]
    run = Run(q, ws, logs(q))
    try:
        said = run("speak/1", items)
    finally:
        run.stop()
    if not all(r.get("ok") for r in said):
        rep.parts[lang] = {"verdict": "failed", "why": f"{q.name} could not say the scene"}
        rep.say(f"  {q.name} could not say the scene.", out)
        return
    parts, sr = [], None
    for i in items:
        y, rate = sf.read(i["out"], dtype="float32", always_2d=True)
        sr = sr or rate
        if rate != sr:
            import librosa

            y = librosa.resample(y.T, orig_sr=rate, target_sr=sr).T
        parts += [y.mean(1), np.zeros(int(0.5 * sr), dtype=np.float32)]
    rec = folder / f"{lang}-scene.wav"
    sf.write(str(rec), np.concatenate(parts), sr, subtype="FLOAT")
    dur = look(rec)["dur"]
    run = Run(p, ws, logs(p))
    try:
        t = time.monotonic()
        run("transcribe/1", [{"key": "warm", "audio": str(tmp / "0.wav"), "lang": lang}])
        t = time.monotonic()
        r = run("transcribe/1", [{"key": "0", "audio": str(rec), "lang": lang, "words": True}])[0]
        secs = time.monotonic() - t
    finally:
        run.stop()
    text = " ".join(t for _, t in SCENE[lang])
    part = {"recording": str(rec), "dur": dur, "said_by": q.name, "seconds": round(secs, 2), "speed": round(dur / secs, 2) if secs else None}
    if not r.get("ok"):
        e = r.get("error") or {}
        part.update(verdict="failed", why=f"not heard: {e.get('message') or 'no answer'}")
        rep.parts[lang] = part
        rep.say(f"  {part['why']}", out)
        return
    segs = r.get("segments") or []
    heard = r.get("text") if isinstance(r.get("text"), str) else " ".join(s.get("text", "") for s in segs)
    rate = error_rate(text, heard, lang)
    faults_ = []
    times = [(s.get("start"), s.get("end")) for s in segs if isinstance(s.get("start"), (int, float))]
    if any(e is None or s > e or e > dur + 0.5 for s, e in times) or [s for s, _ in times] != sorted(s for s, _ in times):
        faults_.append("its segments are not inside the recording, or not in order")
    if rate > MEAN_MAX:
        faults_.append(f"heard {rate:.0%} wrong")
    word_times = sum(len(s.get("words") or []) for s in segs)
    part.update(heard=heard, error_rate=rate, segments=len(segs), word_times=word_times, faults=faults_, flags=r.get("flags") or [],
                verdict="failed" if faults_ else "passed")
    rep.parts[lang] = part
    rep.say(f"  heard {rate:.1%} wrong (at most {MEAN_MAX:.0%}); {len(segs)} segments, {word_times} word times; "
            f"{part['speed']:.1f} s of recording a second; {'; '.join(faults_) or 'ok'}", out)


def make_sounds(p, op, ws, folder, logs, out, rep):
    items = [{"key": str(i), "prompt": t, "dur_s": d, "seed": 0, "out": str(folder / f"{op.split('/')[0]}-{i + 1}.wav")}
             for i, (t, d) in enumerate(PROMPTS[op])]
    if op == "music/1":
        for i in items:
            i["lyrics"] = None
    run = Run(p, ws, logs(p))
    try:
        got, secs = timed(run, op, items)
    finally:
        run.stop()
    made = []
    for (t, d), item, r in zip(PROMPTS[op], items, got):
        x = {"prompt": t, "dur_s": d, "file": item["out"], "ok": bool(r.get("ok")), "flags": r.get("flags") or []}
        if r.get("ok"):
            a = look(item["out"])
            x.update(a, faults=faults(a, dur=None if "shortened" in x["flags"] else d))
        else:
            x["faults"] = [f"not made: {(r.get('error') or {}).get('message') or 'no answer'}"]
        made.append(x)
        rep.say(f"  {t[:44]:44} {x.get('dur', 0):5.2f} s  {'; '.join(x['faults']) or 'ok'}", out)
    audio = sum(x.get("dur", 0) for x in made[1:])
    part = {"sounds": made, "seconds": round(secs, 2), "speed": round(audio / secs, 2) if secs > 0 else None,
            "verdict": "failed" if any(x["faults"] for x in made) else "passed"}
    rep.parts["all"] = part
    if part["speed"]:
        rep.say(f"  speed: {part['speed']:.2f} s of audio a second, the model already loaded", out)


# ---------------- the record
def record_file(ws=None) -> Path:
    from kakapo.runtime import setup as su

    return su._ws(ws) / "work" / "verified.json"


_read = {}  # path -> (mtime, records): a search judges many repos


def records(ws=None) -> dict:
    f = record_file(ws)
    try:
        t = f.stat().st_mtime
        if _read.get(str(f), (None,))[0] != t:
            d = json.loads(f.read_text(encoding="utf-8"))
            _read[str(f)] = (t, d if isinstance(d, dict) else {})
        return dict(_read[str(f)][1])
    except (OSError, ValueError):
        return {}


def keep(rep, ws=None, *, discovery_identity=None):
    f = record_file(ws)
    d = records(ws)
    d[rep.plugin] = {k: v for k, v in rep.as_dict().items() if k != "parts"} | {
        "summary": {k: {kk: v.get(kk) for kk in ("verdict", "mean_error_rate", "error_rate", "speed", "heard_by")} for k, v in rep.parts.items()}}
    if discovery_identity:
        d[rep.plugin]["discovery_identity"] = discovery_identity
    write_json(f, d)


TRIED = "tried.toml"  # in a runtime's folder: the families a maintainer verified, which ship with the studio


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    return json.dumps(str(v), ensure_ascii=False)


def ship(rep, p, reg) -> Path:
    """Write a model of a runtime's result into its runtime's tried.toml, in the studio's own source tree: the family
    is then "tried" for every user (hub.Runtime.families), and the line says which repo, version and figures it was
    tried with. For the studio's maintainers; NotReady for a model that is not of a bundled runtime."""
    from kakapo.runtime.manifest import tomllib

    m = p.manifest
    rt = reg.get(m.model.runtime) if m.model else None
    if rt is None or Path(rt.folder).resolve().parent != rg.BUNDLED.resolve():
        raise NotReady(f"{p.name} is not a model of a runtime bundled with the studio, so there is no tried.toml to write.")
    try:
        model = json.loads((Path(p.folder) / "model.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        model = {}
    f = Path(rt.folder) / TRIED
    table = tomllib.loads(f.read_text(encoding="utf-8")) if f.is_file() else {}
    kind = rep.contract.split("/")[0]
    rates = [x.get("mean_error_rate", x.get("error_rate")) for x in rep.parts.values()]
    speeds = [x.get("speed") for x in rep.parts.values() if x.get("speed")]
    row = {"repo": model.get("repo", ""), "revision": model.get("revision", ""), "runtime_version": rt.manifest.version,
           "verdict": rep.verdict, "date": datetime.now().date().isoformat(),
           "langs": [k for k in rep.parts if k != "all"], "variant": rep.variant}
    if [r for r in rates if r is not None]:
        row["error_rate"] = max(r for r in rates if r is not None)
    if speeds:
        row["speed"] = min(speeds)
    table.setdefault(kind, {})[rep.family] = row
    lines = ["# The families of models this runtime runs that a maintainer verified (`kakapo plugins verify <id> --ship`,",
             "# docs/design/VERIFY.md): a family whose verdict is \"passed\" is \"tried with the studio\" for every user.",
             "# speed: seconds of audio made a second (the slowest part); error_rate: the worst part's, as heard.", ""]
    for k in sorted(table):
        for fam in sorted(table[k]):
            lines.append(f"[{k}.{fam}]")
            lines += [f"{a} = {_toml_value(b)}" for a, b in table[k][fam].items()]
            lines.append("")
    f.write_text("\n".join(lines), encoding="utf-8")
    return f


# ---------------- verify
def verify(spec, ws=None, contract=None, langs=None, out=None, ship_it=False) -> Report:
    """Verify the set-up plugin `spec` (an id). NotReady with the sentence when it cannot be. ship_it: write the result
    of a model of a bundled runtime into that runtime's tried.toml (ship())."""
    out = out or sys.stdout
    reg = rg.load(workspace=ws)
    p = reg.get(spec)
    if p is None:
        raise NotReady(f"No plugin is called {spec!r} here; `kakapo plugins list` shows them.")
    m = p.manifest
    if p.variant is None:
        raise NotReady(f"{p.name} has no variant that runs on this computer.")
    does = [o.contract for o in m.ops if o.contract in CONTRACTS]
    op = contract if contract else (does[0] if does else None)
    if op is None or op not in does:
        raise NotReady(f"verify checks {', '.join(CONTRACTS)}; {p.name} does {', '.join(o.contract for o in m.ops) or 'nothing'}"
                       + (f", not {contract}" if contract else "") + ". `kakapo plugins check <folder> --run` runs the kit.")
    if not ready(p, ws):
        raise NotReady(f"{p.name} is not set up here: `kakapo plugins setup {p.id}`, or Set up under Models.")
    o = m.op(op)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    from kakapo.runtime import setup as su

    folder = su._ws(ws) / "work" / "verify" / p.id / stamp
    folder.mkdir(parents=True, exist_ok=True)

    def logs(q):
        return str(folder / f"{q.id}.log")

    from kakapo.runtime import discovery

    identity = discovery.identity(p)
    rep = Report(p.id, p.name, m.version, p.variant.name, op, str(folder),
                 family=m.model.family if m.model else None, runtime=m.model.runtime if m.model else None)
    rep.say(f"Verifying {p.name} ({p.id} {m.version}, variant {p.variant.name}), {op}. This starts its worker, and the "
            f"workers of the models that check it; the files go to {folder}.", out)
    if op in ("speak/1", "transcribe/1"):
        have = [x for x in LANGS if x in (o.languages or LANGS)]
        if langs:
            have = [x for x in have if x in langs]
        if not have:
            raise NotReady(f"verify's scene is in {' and '.join(LANGS)}; {p.name} does {', '.join(o.languages)}.")
        for lang in have:
            rep.say(f"{'Speech' if op == 'speak/1' else 'Transcription'} in {lang}:", out)
            try:
                (speak_scene if op == "speak/1" else transcribe_scene)(p, lang, reg, ws, folder, logs, out, rep)
            except NotReady as e:
                rep.parts[lang] = {"verdict": "failed", "why": str(e)}
                rep.say(f"  {e}", out)
    else:
        rep.say("Sounds:" if op == "sfx/1" else "Music:", out)
        make_sounds(p, op, ws, folder, logs, out, rep)
    (folder / "report.json").write_text(json.dumps(rep.as_dict(), indent=1, ensure_ascii=False), encoding="utf-8")
    keep(rep, ws, discovery_identity=identity)
    rep.say(f"{p.name}: {VERDICT[rep.verdict]}", out)
    if ship_it:
        rep.say(f"Written into {ship(rep, p, reg)}.", out)
    return rep


VERDICT = {"passed": "passed.", "failed": "failed.",
           "unheard": "its lines were made and look right, but nobody heard them: set up a recogniser for their language."}


def cmd_verify(args, out=None) -> int:
    from kakapo.runtime import protocol

    try:
        rep = verify(args.plugin, getattr(args, "workspace", None), args.op and (args.op if "/" in args.op else args.op + "/1"),
                     args.lang, out, ship_it=args.ship)
    except NotReady as e:
        print(str(e), file=sys.stderr)
        return 1
    except (RuntimeError, protocol.WorkerError, OSError) as e:
        print(f"A worker did not answer: {str(e).strip() or type(e).__name__}", file=sys.stderr)
        return 1
    return 0 if rep.verdict == "passed" else 1


def add_parser(sub):
    p = sub.add_parser("verify", help="check that a set-up model does the studio's work: an audiobook scene for speech, "
                                      "music and sounds of the length asked (STARTS ITS WORKER: a real model loads)",
                       description=__doc__.split("\n\n")[0])
    p.add_argument("plugin", help="a set-up plugin's id")
    p.add_argument("--op", default=None, metavar="CONTRACT", help=f"the operation to verify ({', '.join(CONTRACTS)}; "
                                                                  "default: the plugin's first of those)")
    p.add_argument("--lang", action="append", default=None, choices=LANGS, help="only this language of the scene (repeatable)")
    p.add_argument("--ship", action="store_true", help="for the studio's maintainers: write the result of a model of a "
                                                       "bundled runtime into that runtime's tried.toml in this source tree")
    return p
