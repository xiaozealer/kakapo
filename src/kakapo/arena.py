"""`kakapo arena`: fixed scenes through every speech plugin that is ready here, each take scored by the studio's own
listening plugins, ranked on whether the scene came out as directed (a prototype, branch idea/arena).

    kakapo arena --out /some/folder [--lines 6] [--models openbmb.voxcpm2,fishaudio.drama3]

What it does, in order (one heavy model loaded at a time):
1. Reads the scenes (arena_scenes/*.json: lines for three characters, one a narrator, each with a target mood from the
   emotion model's labels, emotion.LABELS) and makes each character's reference clip with macOS `say`.
2. For every plugin that serves speak/1, runs here (protocol 1, a local variant) and is installed: every line twice,
   PLAIN (no direction) and DIRECTED (the line's mood, as the speak/1 contract carries it and the studio sends it:
   direction.mood plus the studio's direction strength, config.direction(); kept only where the manifest says the
   model takes it, otherwise the mood in words as style_text, otherwise the plugin "takes no direction" and runs PLAIN
   only). Same reference, text and seed for both takes. Nothing here is specific to one model: the contestants and
   what each is sent come from the registry and the manifests.
3. Scores every take with plugins through the pool (no model is loaded in this process): words from the bundled
   transcribe/1 plugin (Qwen3-ASR), moods from the bundled emotion/1 plugin (MERaLiON-SER). The voice (CAM++
   similarity to the character's reference, speech_models.Scorer.emb, the studio's own code path) has no plugin, so it
   runs in a child process of this module (`--embed`), not here.
4. Writes takes/, scores.json, leaderboard.json, leaderboard.html and listen.html into the output folder.

The measures (measures()) each carry a bootstrap 95% interval over lines (unit: a scene line), except speed.
"""
from __future__ import annotations

import argparse
import html
import json
import math
import os
import random
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

from kakapo import emotion

OP = "speak/1"
SCENES = Path(__file__).resolve().with_name("arena_scenes")
LABELS = emotion.LABELS
MOOD_NAMES = {"fearful": "fear", "surprised": "surprise", "disgusted": "disgust"}  # as services/speak.py: the host's names speak/1 spells otherwise
MOOD_WORDS = {"en": {m: m for m in LABELS}, "zh": {"neutral": "平静", "happy": "高兴", "sad": "悲伤", "angry": "愤怒", "fearful": "害怕", "disgusted": "厌恶", "surprised": "惊讶"}}
WORDS_RIGHT = 0.25  # books.CHECK_FLAG: the studio flags a line whose recognised text differs by more than this
SEED = 1234
BOOT = 2000
CHUNK = 8  # takes per run of a worker: a failure costs at most this many, and progress shows
TIE = 0.02  # the critic calls two takes equal when their direction scores differ by less than this


# ---------------------------------------------------------------- scenes
class SceneError(ValueError):
    pass


def validate(scene: dict) -> dict:
    """The scene as it is, or SceneError naming what is wrong: an id, a lang, three characters with one narrator and a
    reference text each, and lines whose speaker is a character and whose mood is one the emotion model reports."""
    where = scene.get("id") or "a scene"
    for k in ("id", "lang", "characters", "lines"):
        if not scene.get(k):
            raise SceneError(f"{where}: {k} is missing")
    chars = scene["characters"]
    if len(chars) != 3 or sum(bool(c.get("narrator")) for c in chars.values()) != 1:
        raise SceneError(f"{where}: needs three characters, one of them the narrator")
    for name, c in chars.items():
        if not str(c.get("ref_text") or "").strip() or not c.get("say"):
            raise SceneError(f"{where}: character {name} needs a say voice and a ref_text")
    ids = set()
    for ln in scene["lines"]:
        if ln.get("who") not in chars:
            raise SceneError(f"{where}: line {ln.get('id')} is spoken by {ln.get('who')!r}, who is not a character")
        if ln.get("mood") not in LABELS:
            raise SceneError(f"{where}: line {ln.get('id')} has mood {ln.get('mood')!r}, not one of {', '.join(LABELS)}")
        if not str(ln.get("text") or "").strip() or not ln.get("id") or ln["id"] in ids:
            raise SceneError(f"{where}: every line needs a unique id and a text")
        ids.add(ln["id"])
    return scene


def load_scenes(folder=SCENES, lines=None) -> list:
    """The scenes of a folder (*.json, by name), validated; lines: keep only the first so many lines of each."""
    out = []
    for f in sorted(Path(folder).glob("*.json")):
        s = validate(json.loads(f.read_text(encoding="utf-8")))
        if lines:
            s = dict(s, lines=s["lines"][: int(lines)])
        out.append(s)
    if not out:
        raise SceneError(f"no scenes in {folder}")
    return out


def wrong_mood(scene_id, line_id, target, seed=SEED) -> str:
    """The control's mood for a line: one of the other non-neutral moods, chosen at random with a fixed seed."""
    choices = [m for m in LABELS if m not in (target, "neutral")]
    return random.Random(f"{scene_id}/{line_id}/{seed}").choice(choices)


def make_reference(voice, text, out):
    """A reference clip of a synthetic macOS voice: `say` then 24 kHz mono 16-bit WAV."""
    aiff = str(out)[:-4] + ".aiff"
    subprocess.run(["say", "-v", voice, "-o", aiff, text], check=True)
    subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@24000", "-c", "1", aiff, str(out)], check=True)
    os.remove(aiff)


# ---------------------------------------------------------------- contestants and their items
def contestants(registry, ready):
    """(the speech plugins that will run, [(plugin id, why it is left out)]). A contestant serves speak/1, speaks
    protocol 1, has a variant for this computer that runs here (not a remote one: nothing leaves this computer) and is
    ready(plugin)."""
    keep, out = [], []
    for p in registry.plugins():
        if not p.manifest.serves(OP):
            continue
        why = ("no build for this computer" if p.variant is None else "protocol 0: run by the studio's own engine" if p.manifest.protocol != 1
               else "runs somewhere else (the arena keeps everything on this computer)" if p.variant.backend == "remote"
               else "not installed here" if not ready(p) else "")
        (out.append((p.id, why)) if why else keep.append(p))
    return keep, out


def how_directed(plugin) -> str:
    """How the plugin is given a mood: "mood" (speak/1's mood field), "style_text" (the mood in words), or "" (it takes
    no direction)."""
    d = plugin.manifest.op(OP).direction
    for k in ("mood", "style_text"):
        if d.get(k, "none") != "none":
            return k
    return ""


def direction(plugin, mood, lang, strength) -> dict:
    """The DIRECTED take's direction for a plugin, as the studio sends a line's mood (services/speak.py plan): the mood
    and the studio's direction strength, or the mood in words where the model has no mood field."""
    how = how_directed(plugin)
    if how == "mood":
        d = {"mood": {"primary": MOOD_NAMES.get(mood, mood), "secondary": None, "mix": 0.0}}
    elif how == "style_text":
        d = {"style_text": MOOD_WORDS.get(lang, MOOD_WORDS["en"])[mood]}
    else:
        return {}
    d["strength"] = float(strength)
    return d


def seed_of(scene, k, seed=SEED) -> int:
    return seed + 101 * k + (0 if scene["lang"] == "en" else 50000)


def take_items(plugin, scenes, refs, out, seed=SEED, strength=0.8):
    """Every take of one plugin: (item, row). Two per line (PLAIN, DIRECTED); PLAIN only for one that takes no
    direction."""
    modes = ("plain", "directed") if how_directed(plugin) else ("plain",)
    res = []
    for s in scenes:
        for k, ln in enumerate(s["lines"]):
            ch = s["characters"][ln["who"]]
            for mode in modes:
                rel = f"takes/{plugin.id}/{s['id']}_{ln['id']}_{mode}.wav"
                key = f"{plugin.id}|{s['id']}|{ln['id']}|{mode}"
                d = direction(plugin, ln["mood"], s["lang"], strength) if mode == "directed" else {}
                item = {"key": key, "text": ln["text"], "lang": s["lang"], "seed": seed_of(s, k, seed),
                        "voice": {"refs": [{"audio": str(Path(refs[(s["id"], ln["who"])]).resolve()), "text": ch["ref_text"]}]},
                        "direction": d, "out": str((Path(out) / rel).resolve())}
                row = {"model": plugin.id, "scene": s["id"], "lang": s["lang"], "line": ln["id"], "who": ln["who"], "mood": ln["mood"],
                       "wrong": wrong_mood(s["id"], ln["id"], ln["mood"], seed), "mode": mode, "text": ln["text"], "path": rel,
                       "direction": d, "ok": False}
                res.append((item, row))
    return res


# ---------------------------------------------------------------- running
def speak_all(plugin, pool, items, log=print):
    """Make one plugin's takes on its worker, CHUNK at a time; fills each row (ok, dur, secs, lowering, error) and returns
    {compute_s, wall_s, load_s, failures}. A run that raises fails its takes; a worker that never loaded stops the
    plugin's runs."""
    from kakapo.runtime import protocol

    t0, compute, loaded = time.time(), 0.0, False
    for k in range(0, len(items), CHUNK):
        chunk = items[k:k + CHUNK]
        for it, _ in chunk:
            Path(it["out"]).parent.mkdir(parents=True, exist_ok=True)
        try:
            r = pool.run(plugin, OP, [it for it, _ in chunk])
        except (RuntimeError, protocol.WorkerError) as ex:
            for _, row in chunk:
                row.update(ok=False, error=str(ex) or type(ex).__name__)
            log(f"  {plugin.id}: run failed: {ex}")
            if not loaded:
                for _, row in items[k + CHUNK:]:
                    row.update(ok=False, error=f"not made: {ex}")
                break
            continue
        loaded = True
        got = {x.get("key"): x for x in r.get("items") or []}
        secs = float(r.get("secs") or 0.0)
        compute += secs
        durs = []
        for it, row in chunk:
            x = got.get(it["key"]) or {"ok": False, "error": {"message": "no answer for this take"}}
            if x.get("ok"):
                row.update(ok=True, dur=float(x["audio"]["dur"]), lowering=x.get("lowering"), flags=x.get("flags") or [])
                durs.append(row["dur"])
            else:
                row.update(ok=False, error=(x.get("error") or {}).get("message") or "failed")
        total = max(sum(durs), 1e-9)
        for _, row in chunk:
            if row["ok"]:
                row["secs"] = round(secs * row["dur"] / total, 3)
        log(f"  {plugin.id}: {min(k + CHUNK, len(items))}/{len(items)} takes, run {secs:.1f}s")
    c = pool.clients.get(_slot(plugin))
    load_s = (c.stats.get("load_s") if c is not None else None) or None
    return {"compute_s": round(compute, 2), "wall_s": round(time.time() - t0, 2), "load_s": load_s, "failures": sum(not row["ok"] for _, row in items)}


def _slot(p):
    from kakapo.runtime.pool import slot_of

    return slot_of(p)


def listener(registry, step, ready):
    """The bundled plugin that answers one of the studio's own steps ("asr", "emotion": services/steps.STEPS), when it
    runs here and is ready; else None."""
    from kakapo.services import steps

    op, short = steps.STEPS[step]
    p = next((x for x in registry.plugins() if x.source == "bundled" and x.manifest.catalogue.get("id") == short), None)
    if p is None or p.variant is None or p.manifest.protocol != 1 or not p.manifest.serves(op) or not ready(p):
        return None
    return p


def listen(pool, plugin, op, items, log=print):
    """{key: result} of one listening plugin over items, CHUNK*4 at a time; a run that raises leaves its items out."""
    from kakapo.runtime import protocol

    got = {}
    n = CHUNK * 4
    for k in range(0, len(items), n):
        try:
            r = pool.run(plugin, op, items[k:k + n])
        except (RuntimeError, protocol.WorkerError) as ex:
            log(f"  {plugin.id}: run failed: {ex}")
            continue
        for it, x in zip(items[k:k + n], r.get("items") or []):
            got[x.get("key") or it["key"]] = x
        log(f"  {plugin.id}: {min(k + n, len(items))}/{len(items)}")
    return got


def embed_child(paths, work):
    """CAM++ embeddings ({path: unit vector}) made by this module's --embed in a child process (speech_models.Scorer.emb):
    the model is never loaded in the arena's own process."""
    from kakapo import config

    src, dst = Path(work) / "embed_in.json", Path(work) / "embed_out.json"
    src.write_text(json.dumps(sorted(set(map(str, paths)))), encoding="utf-8")
    subprocess.run([sys.executable, "-m", "kakapo.arena", "--embed", str(src), str(dst)], check=True, env=config.child_env())
    return json.loads(dst.read_text(encoding="utf-8"))


def _embed_main(src, dst):
    from kakapo.speech_models import Scorer

    sc = Scorer(asr=False)
    out = {p: [round(float(v), 6) for v in sc.emb(p)] for p in json.loads(Path(src).read_text(encoding="utf-8"))}
    Path(dst).write_text(json.dumps(out), encoding="utf-8")


# ---------------------------------------------------------------- scoring
def norm_en(s) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def error_rate(text, heard, lang) -> float:
    """Character error rate of what was heard against the line: by sound for Chinese (speech_models.sound_error_rate, as
    the studio's line check), letters and digits for English."""
    from kakapo.speech_models import edit_rate, sound_error_rate

    if lang == "zh":
        return round(sound_error_rate(text, heard), 4)
    return round(edit_rate(norm_en(text), norm_en(heard)), 4)


def cosine(a, b) -> float:
    return round(sum(x * y for x, y in zip(a, b)) / ((math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))) or 1e-9), 4)


# ---------------------------------------------------------------- measures
def bootstrap(units, stat, n=BOOT, seed=SEED) -> dict:
    """{value, lo, hi, n}: stat(units) and the 2.5th and 97.5th percentiles of stat over n resamples of the units with
    replacement (fixed seed). None when there are no units; a stat that cannot be computed on a resample (None) skips it."""
    units = list(units)
    if not units:
        return None
    rng = random.Random(seed)
    k = len(units)
    ests = []
    for _ in range(n):
        v = stat([units[rng.randrange(k)] for _ in range(k)])
        if v is not None:
            ests.append(v)
    ests.sort()
    value = stat(units)
    if not ests or value is None:
        return None
    return {"value": round(value, 4), "lo": round(ests[int(0.025 * len(ests))], 4), "hi": round(ests[min(len(ests) - 1, int(0.975 * len(ests)))], 4), "n": k}


def mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else None


def spread(units):
    """Mean over characters of the spread (population standard deviation) of a character's similarities; units are
    (character, similarity); characters with fewer than two lines are left out."""
    by = {}
    for who, v in units:
        by.setdefault(who, []).append(v)
    sds = [statistics.pstdev(v) for v in by.values() if len(v) > 1]
    return mean(sds)


def top(scores) -> str:
    return max(scores, key=scores.get)


def measures(rows, plugin_meta, seed=SEED) -> list:
    """One dict per model from the scored take rows (see scores.json): the five measures with their intervals.
    plugin_meta: {model: {"name", "licence", "takes_direction", "speed": {compute_s, ...}}}."""
    out = []
    for model, meta in plugin_meta.items():
        mine = [r for r in rows if r["model"] == model]
        lines = {}
        for r in mine:
            lines.setdefault((r["scene"], r["line"]), {})[r["mode"]] = r
        # 1. words right: per line, the share of its takes (failed ones count as wrong) under the threshold
        words = [mean(1.0 if (t["ok"] and t.get("cer") is not None and t["cer"] <= WORDS_RIGHT) else 0.0 for t in d.values())
                 for d in lines.values() if any(t.get("cer") is not None or not t["ok"] for t in d.values())]
        # 2. one voice per character
        sims = []
        for d in lines.values():
            got = [t["sim"] for t in d.values() if t.get("sim") is not None]
            if got:
                sims.append((next(iter(d.values()))["who"], mean(got)))
        m = {"model": model, **{k: meta[k] for k in ("name", "licence", "takes_direction")},
             "words_right": bootstrap(words, mean, seed=seed),
             "voice_mean": bootstrap([v for _, v in sims], mean, seed=seed),
             "voice_spread": bootstrap(sims, spread, seed=seed),
             "speed": meta.get("speed") or {}}
        audio = sum(t.get("dur") or 0.0 for t in mine if t["ok"])
        comp = m["speed"].get("compute_s") or 0.0
        m["speed"] = {**m["speed"], "audio_s": round(audio, 2), "x_realtime": round(audio / comp, 3) if comp else None, "takes": len(mine),
                      "failures": sum(not t["ok"] for t in mine)}
        if meta["takes_direction"]:
            pairs = [(d["plain"], d["directed"]) for d in lines.values() if "plain" in d and "directed" in d and d["plain"].get("emotion") and d["directed"].get("emotion")]
            moody = [(p, q) for p, q in pairs if p["mood"] != "neutral"]
            right = [q["emotion"][q["mood"]] - p["emotion"][p["mood"]] for p, q in moody]
            wrong = [q["emotion"][q["wrong"]] - p["emotion"][p["wrong"]] for p, q in moody]
            m["direction"] = bootstrap(right, mean, seed=seed)                                                  # 3
            m["direction_top"] = bootstrap([1.0 if top(q["emotion"]) == q["mood"] else 0.0 for _, q in pairs], mean, seed=seed)
            m["plain_top"] = bootstrap([1.0 if top(p["emotion"]) == p["mood"] else 0.0 for p, _ in pairs], mean, seed=seed)
            m["control"] = bootstrap(wrong, mean, seed=seed)                                                    # 4
            m["gap"] = bootstrap([a - b for a, b in zip(right, wrong)], mean, seed=seed)
            g = m["gap"]
            m["critic_sees_direction"] = None if g is None else bool(g["lo"] > 0)
        out.append(m)
    # whose direction intervals are clear of whose
    for a in out:
        a["direction_clear_of"] = [b["model"] for b in out if b is not a and a.get("direction") and b.get("direction")
                                   and (a["direction"]["lo"] > b["direction"]["hi"])]
    return out


def critic_pairs(rows, seed=SEED, most=24) -> list:
    """Pairs for listen.html: for non-neutral lines, two models' DIRECTED takes in random order, with the critic's pick
    (the take whose target-mood score rose more from its PLAIN take; "same" within TIE)."""
    by = {}
    for r in rows:
        by.setdefault((r["scene"], r["line"]), {}).setdefault(r["model"], {})[r["mode"]] = r
    rng = random.Random(seed)
    out = []
    for (scene, line), models in sorted(by.items()):
        ok = {m: d for m, d in models.items() if "directed" in d and "plain" in d and d["directed"]["ok"] and d["directed"].get("emotion") and d["plain"].get("emotion")}
        if len(ok) < 2:
            continue
        any_row = next(iter(ok.values()))["directed"]
        if any_row["mood"] == "neutral":
            continue
        a, b = rng.sample(sorted(ok), 2)
        delta = {m: ok[m]["directed"]["emotion"][any_row["mood"]] - ok[m]["plain"]["emotion"][any_row["mood"]] for m in (a, b)}
        pick = "same" if abs(delta[a] - delta[b]) < TIE else ("a" if delta[a] > delta[b] else "b")
        out.append({"id": f"{scene}_{line}", "text": any_row["text"], "lang": any_row["lang"], "mood": any_row["mood"],
                    "a": {"src": ok[a]["directed"]["path"], "model": a, "delta": round(delta[a], 3)},
                    "b": {"src": ok[b]["directed"]["path"], "model": b, "delta": round(delta[b], 3)}, "critic": pick})
    rng.shuffle(out)
    return out[:most]


# ---------------------------------------------------------------- pages
STYLE = """:root { color-scheme: light dark;
  --font: system-ui, -apple-system, BlinkMacSystemFont, "SF Pro Text", "Helvetica Neue", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  --win: #ffffff; --side: #f3f3f5; --label: rgba(0,0,0,.86); --label2: rgba(0,0,0,.56); --label3: rgba(0,0,0,.32); --sep: rgba(0,0,0,.1);
  --fill: rgba(0,0,0,.05); --accent: #0071e3; --accent-text: #0066cc; --on-accent: #fff; --red: #d70015; --green: #248a3d; --orange: #b25000; }
@media (prefers-color-scheme: dark) { :root { --win: #1e1e1f; --side: #29292b; --label: rgba(255,255,255,.88); --label2: rgba(255,255,255,.58);
  --label3: rgba(255,255,255,.3); --sep: rgba(255,255,255,.1); --fill: rgba(255,255,255,.07); --accent: #0a84ff; --accent-text: #4da3ff;
  --red: #ff6961; --green: #30d158; --orange: #ffb340; } }
body { margin: 0; background: var(--win); color: var(--label); font: 13px/1.45 var(--font); -webkit-font-smoothing: antialiased; }
main { max-width: 1180px; margin: 0 auto; padding: 28px 24px 60px; }
h1 { font-size: 22px; font-weight: 650; margin: 0 0 4px; } .sub { color: var(--label2); margin: 0 0 20px; }
table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
th, td { text-align: left; padding: 9px 10px; border-bottom: 1px solid var(--sep); vertical-align: top; }
th { font-weight: 600; color: var(--label2); font-size: 12px; } td .ci { color: var(--label3); font-size: 11.5px; display: block; }
.good { color: var(--green); } .bad { color: var(--red); } .meh { color: var(--orange); } .note { color: var(--label2); margin-top: 14px; max-width: 900px; }
.card { background: var(--side); border-radius: 10px; padding: 14px 16px; margin: 12px 0; }
button { font: inherit; border: 0; border-radius: 7px; padding: 6px 12px; background: var(--fill); color: var(--label); }
button.on { background: var(--accent); color: var(--on-accent); } .row { display: flex; gap: 14px; align-items: center; flex-wrap: wrap; }
.tag { display: inline-block; padding: 1px 8px; border-radius: 10px; background: var(--fill); color: var(--accent-text); font-weight: 600; }
"""
MOOD_ZH = MOOD_WORDS["zh"]


def _ci(m, pct=False, signed=False):
    if not m:
        return "–"
    f = (lambda v: f"{100 * v:.0f}%") if pct else (lambda v: f"{v:+.3f}" if signed else f"{v:.3f}")
    return f'{f(m["value"])}<span class="ci">{f(m["lo"])} to {f(m["hi"])} · n={m["n"]}</span>'


def leaderboard_html(board, info) -> str:
    rows = []
    for m in sorted(board, key=lambda m: -((m.get("direction") or {}).get("value") or -9)):
        sp = m["speed"]
        if m["takes_direction"]:
            verdict = m.get("critic_sees_direction")
            v = '<span class="good">right above wrong</span>' if verdict else '<span class="bad">not clearly above wrong</span>' if verdict is False else "–"
            d, c, g = _ci(m.get("direction"), signed=True), _ci(m.get("control"), signed=True), _ci(m.get("gap"), signed=True) + v
            t = f'{_ci(m.get("direction_top"), pct=True)}<span class="ci">plain: {_ci(m.get("plain_top"), pct=True).split("<")[0]}</span>'
        else:
            d = c = g = t = '<span class="meh">takes no direction</span>'
        rows.append(f"<tr><td><b>{html.escape(m['name'])}</b><span class='ci'>{html.escape(m['model'])}</span></td><td>{_ci(m.get('words_right'), pct=True)}</td>"
                    f"<td>{_ci(m.get('voice_mean'))}</td><td>{_ci(m.get('voice_spread'))}</td><td>{d}</td><td>{c}</td><td>{g}</td><td>{t}</td>"
                    f"<td>{sp.get('x_realtime') if sp.get('x_realtime') is not None else '–'}×<span class='ci'>{sp.get('audio_s')} s audio, {sp.get('compute_s')} s compute"
                    f"{', load ' + str(round(sp['load_s'], 1)) + ' s' if sp.get('load_s') else ''}</span></td><td>{sp.get('failures')} of {sp.get('takes')}</td>"
                    f"<td>{html.escape(m['licence'])}</td></tr>")
    left = "".join(f"<li>{html.escape(i)}: {html.escape(w)}</li>" for i, w in info.get("left_out", []))
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Direction arena · 指示竞技场</title><style>{STYLE}</style></head><body><main>
<h1>Direction arena <span style="color:var(--label3)">· 指示竞技场</span></h1>
<p class="sub">{info['lines']} lines in {info['scenes']} scenes (English, Chinese), three characters each; every line PLAIN and DIRECTED with its mood.
Scored by {html.escape(", ".join(f"{v} ({k})" for k, v in info.get("listeners", {}).items()) or "nothing")}. Intervals: bootstrap 95% over lines.
· 每句各生成“无指示”和“有情绪指示”两版，由本机的听写、声纹和情绪模型打分。</p>
<table><thead><tr><th>Model · 模型</th><th>Words right<br>CER ≤ {WORDS_RIGHT}</th><th>Voice: similarity<br>to reference</th>
<th>Voice: spread<br>per character</th><th>Direction followed<br>Δ target mood</th><th>Control<br>Δ wrong mood</th><th>Right − wrong</th>
<th>Top mood = target<br>directed</th><th>Speed<br>audio s / compute s</th><th>Failures</th><th>Licence · 许可</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
<p class="note">What this can claim: on these {info['lines']} lines and these synthetic voices, how much the emotion classifier's score for the asked
mood rises when the mood is asked for, against the same model's own PLAIN take of the same line and voice; the control column is the same rise
measured for a mood that was not asked for. It cannot claim how a person hears the takes, how natural they sound, or anything about other voices,
longer scenes or other languages; Δ is a classifier's probability, not a judgement of acting. · 只说明情绪分类器在这些句子上的分数变化，不代表人耳的判断。</p>
{f'<p class="note">Not in the table: <ul>{left}</ul></p>' if left else ''}
<p class="note">Made {html.escape(info['made'])}. Blind listening: <a href="listen.html">listen.html</a>.</p>
</main></body></html>"""


def listen_html(pairs) -> str:
    data = json.dumps({"pairs": pairs, "mood_zh": MOOD_ZH}, ensure_ascii=False).replace("</", "<\\/")
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Which follows the direction? · 哪个更符合指示？</title><style>{STYLE}</style></head><body><main>
<h1>Which follows the direction better? <span style="color:var(--label3)">· 哪一个更符合指示？</span></h1>
<p class="sub">Each card is one line, said by two speech models, in random order. Listen to both and choose the one that sounds more like the
mood asked for. Your answers stay in this page (and this browser); download them when done. The models are revealed at the end.
· 每张卡片是同一句话的两个版本，顺序随机。选出更像指定情绪的一个。</p>
<div id="cards"></div>
<div class="row" style="margin-top:18px"><button id="dl">Download answers · 下载答案</button><button id="reveal">Reveal · 揭晓</button><span id="count" class="sub" style="margin:0"></span></div>
<div id="result" class="card" style="display:none"></div>
<script>
const D = {data};
const KEY = "arena-listen-" + D.pairs.map(p => p.id).join(",").length + "-" + D.pairs.length;
const ans = JSON.parse(localStorage.getItem(KEY) || "{{}}");
const esc = s => String(s).replace(/[&<>"]/g, c => ({{"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}})[c]);
function draw() {{
  const word = v => v === "a" ? "A is better · A 更好" : v === "b" ? "B is better · B 更好" : "Same · 差不多";
  const player = src => `<audio controls preload="none" src="${{esc(src)}}"></audio>`;
  document.getElementById("cards").innerHTML = D.pairs.map((p, i) => `<div class="card"><div class="row">
    <span class="tag">${{esc(p.mood)}} · ${{esc(D.mood_zh[p.mood] || "")}}</span><span>${{esc(p.text)}}</span></div>
    <div class="row" style="margin-top:10px"><b>A</b>${{player(p.a.src)}}<b>B</b>${{player(p.b.src)}}</div>
    <div class="row" style="margin-top:10px">${{["a", "same", "b"].map(v =>
      `<button data-i="${{i}}" data-v="${{v}}" class="${{ans[p.id] === v ? "on" : ""}}">${{word(v)}}</button>`).join("")}}</div></div>`).join("");
  document.getElementById("count").textContent = Object.keys(ans).length + " / " + D.pairs.length + " answered · 已回答";
}}
document.getElementById("cards").addEventListener("click", e => {{
  const b = e.target.closest("button"); if (!b) return;
  ans[D.pairs[+b.dataset.i].id] = b.dataset.v; localStorage.setItem(KEY, JSON.stringify(ans)); draw();
}});
document.getElementById("dl").onclick = () => {{
  const out = D.pairs.filter(p => ans[p.id]).map(p => ({{id: p.id, mood: p.mood, answer: ans[p.id], a: p.a.model, b: p.b.model, critic: p.critic}}));
  const url = URL.createObjectURL(new Blob([JSON.stringify(out, null, 1)], {{type: "application/json"}}));
  Object.assign(document.createElement("a"), {{href: url, download: "arena_answers.json"}}).click();
}};
document.getElementById("reveal").onclick = () => {{
  const both = D.pairs.filter(p => ans[p.id] && ans[p.id] !== "same" && p.critic !== "same");
  const agree = both.filter(p => ans[p.id] === p.critic).length;
  const r = document.getElementById("result"); r.style.display = "block";
  const pct = both.length ? Math.round(100 * agree / both.length) : 0;
  r.innerHTML = `<p><b>${{pct}}%</b> agreement with the critic on ${{both.length}} pairs where both of you chose a side (${{agree}} of ${{both.length}}).
    · 在双方都做出选择的 ${{both.length}} 组中与评分模型一致 ${{agree}} 组。</p>` + "<table><tr><th>Line</th><th>A</th><th>B</th><th>You</th><th>Critic</th></tr>" +
    D.pairs.map(p => `<tr><td>${{esc(p.id)}} <span class="tag">${{esc(p.mood)}}</span></td>
      <td>${{esc(p.a.model)}} <span class="ci">Δ ${{p.a.delta}}</span></td><td>${{esc(p.b.model)}} <span class="ci">Δ ${{p.b.delta}}</span></td>
      <td>${{ans[p.id] || "–"}}</td><td>${{p.critic}}</td></tr>`).join("") + "</table>";
}};
draw();
</script></main></body></html>"""


# ---------------------------------------------------------------- the whole run
def run(out, scenes, registry, pool, ready, embed=embed_child, models=None, seed=SEED, strength=None, say=make_reference, log=print) -> dict:
    """The arena into folder `out`; returns the leaderboard ({"models": [...], ...}). ready(plugin) -> bool: installed
    here. embed(paths, work) -> {path: vector}, or None to leave the voice out."""
    from kakapo import config

    out = Path(out)
    (out / "refs").mkdir(parents=True, exist_ok=True)
    strength = config.direction() if strength is None else float(strength)
    t0 = time.time()
    refs = {}
    for s in scenes:
        for who, c in s["characters"].items():
            f = out / "refs" / f"{s['id']}_{who}.wav"
            if not f.exists():
                say(c["say"], c["ref_text"], f)
            refs[(s["id"], who)] = str(f)
    keep, left = contestants(registry, ready)
    if models:
        left += [(p.id, "not asked for (--models)") for p in keep if p.id not in models]
        keep = [p for p in keep if p.id in models]
    log(f"contestants: {[p.id for p in keep]}; left out: {left}")
    rows, meta = [], {}
    for p in keep:  # one at a time: each worker is stopped before the next starts
        items = take_items(p, scenes, refs, out, seed, strength)
        log(f"{p.id}: {len(items)} takes")
        speed = speak_all(p, pool, items, log)
        pool.stop(p)
        rows += [row for _, row in items]
        lic = p.manifest.licence
        meta[p.id] = {"name": p.name, "licence": f"{lic.weights} (commercial use: {lic.commercial_use})", "takes_direction": bool(how_directed(p)),
                      "how": how_directed(p) or "takes no direction", "speed": speed}
    made = [r for r in rows if r["ok"]]
    lis = {}
    asr = listener(registry, "asr", ready)
    if asr is not None:
        log(f"words: {asr.id}")
        got = listen(pool, asr, "transcribe/1", [{"key": str(i), "audio": str((out / r["path"]).resolve()), "lang": r["lang"], "words": False} for i, r in enumerate(made)], log)
        pool.stop(asr)
        for i, r in enumerate(made):
            x = got.get(str(i))
            if x and x.get("ok"):
                r["heard"] = " ".join(s.get("text", "") for s in x.get("segments") or []).strip()
                r["cer"] = error_rate(r["text"], r["heard"], r["lang"])
        lis["words"] = asr.id
    emo = listener(registry, "emotion", ready)
    ref_moods = {}
    if emo is not None:
        log(f"moods: {emo.id}")
        items = [{"key": str(i), "audio": str((out / r["path"]).resolve())} for i, r in enumerate(made)]
        items += [{"key": f"ref|{s}|{w}", "audio": str(Path(f).resolve())} for (s, w), f in refs.items()]
        got = listen(pool, emo, "emotion/1", items, log)
        pool.stop(emo)
        for i, r in enumerate(made):
            x = got.get(str(i))
            if x and x.get("ok"):
                r["emotion"] = {m: float(x["scores"][m]) for m in LABELS}
        ref_moods = {k[4:]: x["scores"] for k, x in got.items() if k.startswith("ref|") and x.get("ok")}
        lis["moods"] = emo.id
    if embed is not None and made:
        log("voice: CAM++ (speech_models.Scorer.emb) in a child process")
        try:
            vec = embed([str((out / r["path"]).resolve()) for r in made] + list(refs.values()), out)
        except (OSError, subprocess.CalledProcessError) as ex:
            log(f"  the voice could not be measured: {ex}")
            vec = {}
        for r in made:
            a, b = vec.get(str((out / r["path"]).resolve())), vec.get(refs[(r["scene"], r["who"])])
            if a and b:
                r["sim"] = cosine(a, b)
        if vec:
            lis["voice"] = "CAM++ (speech_models.Scorer.emb, child process)"
    info = {"meta": meta, "made": time.strftime("%Y-%m-%d %H:%M"), "secs": round(time.time() - t0, 1), "scenes": len(scenes), "lines": sum(len(s["lines"]) for s in scenes),
            "left_out": left, "listeners": lis, "seed": seed, "strength": strength, "words_right_threshold": WORDS_RIGHT, "ref_moods": ref_moods,
            "how": {k: v["how"] for k, v in meta.items()}}
    (out / "scores.json").write_text(json.dumps({"info": info, "takes": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    return write_pages(out, info, rows, log)


def write_pages(out, info, rows, log=print) -> dict:
    """leaderboard.json, leaderboard.html and listen.html from the scored takes (also `--pages`: again from scores.json)."""
    out = Path(out)
    seed = info.get("seed", SEED)
    board = measures(rows, info["meta"], seed)
    (out / "leaderboard.json").write_text(json.dumps({"info": info, "models": board}, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "leaderboard.html").write_text(leaderboard_html(board, info), encoding="utf-8")
    (out / "listen.html").write_text(listen_html(critic_pairs(rows, seed)), encoding="utf-8")
    log(f"wrote {out} ({info['secs']} s)")
    return {"info": info, "models": board}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kakapo arena", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", help="folder to write (default <workspace>/work/arena/<time>)")
    ap.add_argument("--lines", type=int, help="only the first N lines of each scene")
    ap.add_argument("--models", help="only these plugin ids, comma separated")
    ap.add_argument("--scenes", default=str(SCENES), help="folder of scene files")
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--strength", type=float, help="the direction strength sent with each DIRECTED take (default: the studio's, config.direction())")
    ap.add_argument("--no-voice", action="store_true", help="leave out the CAM++ voice similarity")
    ap.add_argument("--embed", nargs=2, metavar=("IN", "OUT"), help=argparse.SUPPRESS)
    ap.add_argument("--pages", action="store_true", help="only write the leaderboard and listening pages again from --out's scores.json")
    a = ap.parse_args(argv)
    if a.embed:
        return _embed_main(*a.embed)
    if a.pages:
        d = json.loads((Path(a.out) / "scores.json").read_text(encoding="utf-8"))
        write_pages(a.out, d["info"], d["takes"])
        return 0
    from kakapo import config
    from kakapo.runtime import registry as rg
    from kakapo.runtime.pool import Pool
    from kakapo.services import steps

    out = Path(a.out or Path(config.workspace()) / "work" / "arena" / time.strftime("%Y%m%d-%H%M%S"))
    out.mkdir(parents=True, exist_ok=True)
    pool = Pool(workspace=config.workspace(), make_room=False, log_path=str(out / "workers.log"), settings_file=str(out / "plugin_settings.json"))
    try:
        run(out, load_scenes(a.scenes, a.lines), rg.load(workspace=config.workspace()), pool, steps.installed, None if a.no_voice else embed_child,
            models=set(a.models.split(",")) if a.models else None, seed=a.seed, strength=a.strength)
    finally:
        pool.stop_all()
    return 0


if __name__ == "__main__":
    sys.exit(main())
