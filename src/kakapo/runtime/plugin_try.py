"""`kakapo plugins try <id or folder> [--op CONTRACT] FILE [FILE ...]` and
`kakapo plugins try <id or folder> --text "..." [--lang en] [-o out.wav]` and
`kakapo plugins try <id or folder> --text "..." --to zh [--lang en] [--context "..."]`: one plugin's worker on files,
or on a text, with each item's result in one readable line. It runs the plugin named, whether a step or a chapter would choose it
or not (`kakapo steps --try` runs the plugin a step chooses).

The worker is started as the studio starts it (runtime/pool.py: the plugin's identity, the cache and tmp folders the
studio gives it) with the Python `plugins check --run` would use (plugins_cli.run_how): an installed or linked plugin's
own environment and downloaded weights; a folder that is neither, with the studio's own Python, which it says. A
recording is handed over as the studio hands over one it made: a 32-bit float WAV (speech_models.write_float_wav), at
16 kHz mono for score_quality/1 and diarize/1 and 44.1 kHz stereo for separate/1, as the studio's callers of those
send it; the other operations get the file's own rate and channels. A text goes to speak/1 (as the text), sfx/1 and
music/1 (as the prompt), and translate/1 (each line of it one segment, into --to, from --lang or else from whatever
language it is in, as the dub step sends a transcript's segments). This STARTS THE PLUGIN'S WORKER on this computer: a real model loads."""
import os
import sys
import tempfile
from pathlib import Path

from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg

# op -> (sample rate, channels) a recording is handed over at, as the studio's own caller of it sends it (None: the
# file's own): speech_models.PluginUTMOS; emotion.PluginScorer; speech_models.Scorer.emb; asr.transcribe;
# diarizer.PluginDiarizer (after ffmpeg); pipeline/separate; ops/bindings.Enhance
HEARD = {"score_quality/1": (16000, 1), "emotion/1": (None, None), "embed_speaker/1": (None, None),
         "transcribe/1": (None, None), "diarize/1": (16000, 1), "separate/1": (44100, 2), "enhance/1": (None, None)}
SAID = ("speak/1", "sfx/1", "music/1", "translate/1")  # a text in: speak/1's text, sfx/1's and music/1's prompt, translate/1's segments
LONG = 6  # turns or segments shown in a line, at most


def _float_wav(src, dest, sr=None, channels=None) -> tuple:
    """A recording as a 32-bit float WAV at `sr` (None: its own) with `channels` (1, 2, or None: its own); returns
    (sample rate, channels, seconds)."""
    import librosa
    import numpy as np

    from kakapo import speech_models

    y, rate = librosa.load(src, sr=sr, mono=channels == 1)
    y = y.T if y.ndim == 2 else y  # frames by channels
    if channels == 2 and y.ndim == 1:
        y = np.stack([y, y], 1)
    speech_models.write_float_wav(dest, y, rate)
    return rate, 1 if y.ndim == 1 else y.shape[1], len(y) / rate


def _contract(op) -> str:
    return op if "/" in op else op + "/1"


def _pick_op(m, given, text) -> tuple:
    """(the op to run, a note or "") or raises ValueError with the sentence."""
    kind, takes = (SAID, "a text (--text)") if text else (tuple(HEARD), "recordings (files)")
    if given:
        op = _contract(given)
        if m.op(op) is None:
            raise ValueError(f"{m.name} does not do {op}; it does {', '.join(o.contract for o in m.ops)}.")
        if op not in (*SAID, *HEARD):
            raise ValueError(f"`plugins try` does not run {op} yet (it runs {', '.join((*HEARD, *SAID))}); "
                             f"`kakapo plugins check <id or folder> --run` runs it with the kit's requests.")
        if op not in kind:
            other = "--text \"...\"" if op in SAID else "one or more recordings"
            raise ValueError(f"{op} takes {other}, not {takes}.")
        return op, ""
    fits = [o.contract for o in m.ops if o.contract in kind]
    if not fits:
        raise ValueError(f"{m.name} has no operation that takes {takes} here (it does {', '.join(o.contract for o in m.ops)}); "
                         + ("give it recordings instead." if text else "give it --text \"...\" instead." if any(
                             o.contract in SAID for o in m.ops) else "`plugins try` runs " + ", ".join((*HEARD, *SAID)) + "."))
    note = f" (it also does {', '.join(fits[1:])}: --op chooses)" if len(fits) > 1 else ""
    return fits[0], note


def _where(target, folder) -> str:
    if target is None:
        return "a folder, neither installed nor linked here"
    if Path(target.folder).resolve() != Path(folder).resolve():
        return f"this folder, with the installed {target.id}'s environment"
    return "linked" if target.linked else target.source


def _n(k, word) -> str:
    return f"{k} {word}{'' if k == 1 else 's'}"


def _num(x) -> str:
    return f"{x:.3f}" if isinstance(x, (int, float)) and not isinstance(x, bool) else repr(x)


def _audio(path, a) -> str:
    """"<path> (2.35 s, 24000 Hz, 1 channel)" of an audio result, or what is wrong with it."""
    a = a if isinstance(a, dict) else {}
    facts = []
    if isinstance(a.get("dur"), (int, float)):
        facts.append(f"{a['dur']:.2f} s")
    if a.get("sample_rate"):
        facts.append(f"{a['sample_rate']} Hz")
    if a.get("channels"):
        facts.append(f"{a['channels']} channel{'s' if a['channels'] != 1 else ''}")
    there = "" if os.path.isfile(path) else "; there is no such file, though the worker said it wrote it"
    return f"{path} ({', '.join(facts) or 'no facts given'}{there})"


def said(op, o, item, r) -> str:
    """One item's result in one readable line."""
    if not r.get("ok"):
        e = r.get("error") or {}
        data = e.get("data")
        return f"failed: {e.get('message') or 'no answer'} ({e.get('code') or 'failed'}" + (f", {data}" if data else "") + ")"
    flags = f"; flags {', '.join(map(str, r['flags']))}" if r.get("flags") else ""
    if op == "score_quality/1":
        sc = o.scale
        scale = f" (on {sc.lowest:g} to {sc.highest:g}, {sc.better} is better; measure {o.measure})" if sc else ""
        return f"score {_num(r.get('score'))}{scale}{flags}"
    if op == "emotion/1":
        got = sorted((r.get("scores") or {}).items(), key=lambda kv: -kv[1] if isinstance(kv[1], (int, float)) else 0)
        return "moods " + ", ".join(f"{k} {_num(v)}" for k, v in got[:3]) + (f" (of {len(got)})" if len(got) > 3 else "") + flags
    if op == "embed_speaker/1":
        v = r.get("vector") or []
        return (f"a vector of {len(v)} numbers{' (normalised)' if r.get('normalised') else ''}, starting "
                f"{', '.join(_num(x) for x in v[:4])}{flags}")
    if op == "translate/1":
        segs = [s for s in r.get("segments") or [] if isinstance(s, dict)]
        shown = "; ".join(f"{s.get('id')} {s.get('text')!r}" for s in segs[:LONG])
        return f"into {item.get('to')}: {shown}" + (" ..." if len(segs) > LONG else "") + flags
    if op == "transcribe/1":
        segs = r.get("segments") or []
        text = r.get("text") if isinstance(r.get("text"), str) else " ".join(s.get("text", "") for s in segs)
        return f"heard {text!r} ({r.get('lang')}), {_n(len(segs), 'segment')}{flags}"
    if op == "diarize/1":
        turns = r.get("turns") or []
        shown = "; ".join(f"{_num(t.get('start'))}-{_num(t.get('end'))} {t.get('speaker')}" for t in turns[:LONG])
        return (f"{_n(len(turns), 'turn')}, {_n(len(r.get('speakers') or []), 'speaker')}" +(f": {shown}" if shown else "")
                + (" ..." if len(turns) > LONG else "") + flags)
    if op == "separate/1":
        stems = r.get("stems") or {}
        return "stems written: " + "; ".join(f"{s} {_audio(item['out'].get(s, '?'), a)}" for s, a in stems.items()) + flags
    out = item.get("out")
    low = r.get("lowering") or {}
    dropped = f"; dropped {', '.join(map(str, low['dropped']))}" if low.get("dropped") else ""
    return f"wrote {_audio(out, r.get('audio'))}{dropped}{flags}"


def resolve(spec, ws):
    """(manifest, folder, the installed plugin of its id or None) of an id or a folder; ValueError with the sentence."""
    from kakapo.runtime import plugins_cli as pc

    reg = rg.load(workspace=ws)
    if not Path(spec).expanduser().exists() and mf.ID.match(spec or ""):
        p = reg.get(spec)
        if p is None:
            raise ValueError(f"No folder or plugin is called {spec!r}; `kakapo plugins list` shows the plugins.")
        spec = p.folder
    src = Path(spec).expanduser()
    try:
        m = mf.load(src)
    except mf.ManifestError as e:
        raise ValueError(str(e)) from None
    if src.resolve().parent != rg.BUNDLED.resolve():
        why = pc._untrusted(src)
        if why:
            raise ValueError(why)
    return m, src.resolve(), reg.get(m.id), reg


def cmd_try(args, out=None) -> int:
    from kakapo.runtime import plugins_cli as pc
    from kakapo.runtime import protocol

    out = out or sys.stdout
    ws = getattr(args, "workspace", None)
    text, files = args.text, list(args.files or [])
    if text is None and not files:
        print("Give one or more recordings, or --text \"...\" (speak/1, sfx/1, music/1, translate/1).", file=sys.stderr)
        return 2
    if text is not None and files:
        print("Give recordings or --text, not both.", file=sys.stderr)
        return 2
    if text is not None and not text.strip():
        print("--text is empty.", file=sys.stderr)
        return 2
    missing = [f for f in files if not os.path.isfile(f)]
    if missing:
        print(f"There is no file {missing[0]}.", file=sys.stderr)
        return 2
    try:
        m, folder, target, reg = resolve(args.plugin, ws)
        same = target is not None and Path(target.folder).resolve() == folder
        if same:  # the registry's: a model of a runtime ([model]) gets its runtime's worker, environment and program
            m = target.manifest
        op, note = _pick_op(m, args.op, text)
        how = pc.run_how(m, folder, target, ws, args.python, args.variant, args.weights or [], "`plugins try`")
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 1
    if op == "translate/1" and not (args.to or "").strip():
        print("translate/1 needs --to, the language to translate into (like --to zh).", file=sys.stderr)
        return 2
    v = next((x for x in m.variants if x.name == how["variant"]), None) if how["variant"] else m.variant_for(reg.backend, reg.platform)
    if v is None:
        print(f"{m.name} has no variant that runs on this computer; --variant names one.", file=sys.stderr)
        return 1
    o = m.op(op)
    plugin = target.using(v) if same else rg.Plugin(m, v, target.source if target is not None else "folder", str(folder), None)
    print("This runs the plugin's worker on this computer; run only a plugin you trust.", file=out)
    for n in how["notes"]:
        print(n, file=out)
    tmp = Path(tempfile.mkdtemp(prefix="vs-try-"))
    print(f"{m.name} ({m.id}, {_where(target, folder)}), {op}{note}, variant {v.name}. Its worker starts now, with "
          f"{how['python']} ({how['why']}).", file=out, flush=True)

    # the items, as the studio sends them
    items, shown = [], []
    try:
        if op == "translate/1":
            lines = [x.strip() for x in text.splitlines() if x.strip()]
            item = {"key": "0", "from": args.lang or None, "to": args.to.strip(),
                    "segments": [{"id": f"s{i + 1}", "text": x, "dur_s": None} for i, x in enumerate(lines)]}
            if args.context:
                item["context"] = args.context
            items.append(item)
            shown.append(f"{lines[0][:40]!r}" + ("..." if len(lines[0]) > 40 or len(lines) > 1 else ""))
        elif text is not None:
            dest = Path(args.out).expanduser() if args.out else tmp / f"{m.id}-{op.split('/')[0]}.wav"
            if dest.is_dir():
                dest = dest / f"{m.id}-{op.split('/')[0]}.wav"
            dest.parent.mkdir(parents=True, exist_ok=True)
            if op == "speak/1":
                lang = args.lang or (o.languages[0] if o.languages else "en")
                item = {"key": "0", "text": text, "lang": lang, "seed": args.seed, "out": str(dest)}
                if args.ref:
                    ref = tmp / "ref.wav"
                    _float_wav(args.ref, str(ref))
                    item["voice"] = {"refs": [{"audio": str(ref), "text": args.ref_text or ""}]}
            else:
                item = {"key": "0", "prompt": text, "dur_s": args.dur, "seed": args.seed, "out": str(dest)}
                if op == "music/1":
                    item["lyrics"] = None
            items.append(item)
            shown.append(f"{text[:40]!r}" + ("..." if len(text) > 40 else ""))
        else:
            folder_out = Path(args.out).expanduser() if args.out else tmp / "out"
            folder_out.mkdir(parents=True, exist_ok=True)
            sr, ch = HEARD[op]
            names = set()
            for i, f in enumerate(files):
                wav = tmp / f"{i:03d}-{Path(f).stem}.wav"
                stem = Path(f).stem if Path(f).stem not in names else f"{Path(f).stem}-{i + 1}"  # of the files it writes
                names.add(stem)
                _float_wav(f, str(wav), sr, ch)
                item = {"key": str(i), "audio": str(wav)}
                if op == "transcribe/1":
                    item["words"] = True
                    if args.lang:
                        item["lang"] = args.lang
                elif op == "separate/1":
                    stems = list(o.stems or ("speech",))
                    item.update(stems=stems, out={s: str(folder_out / f"{stem}-{s}.wav") for s in stems})
                elif op == "enhance/1":
                    item["out"] = str(folder_out / f"{stem}-enhanced.wav")
                items.append(item)
                shown.append(f)
    except Exception as e:  # a file the audio reader cannot read
        print(f"The recording could not be read as audio: {type(e).__name__}: {e}", file=sys.stderr)
        return 1

    # the worker, started as the studio starts it, with the Python and weights said above
    log = tmp / "worker.log"
    pool = start(plugin, how, ws, str(log))
    try:
        r = pool.run(plugin, op, items)
    except (RuntimeError, protocol.WorkerError, OSError) as e:
        print(f"{m.name}'s worker did not answer: {str(e).strip() or type(e).__name__}", file=sys.stderr)
        _tail(log)
        return 1
    finally:
        pool.stop_all()
    got = {x.get("key"): x for x in (r.get("items") or []) if isinstance(x, dict)}
    code = 0
    for item, name in zip(items, shown):
        res = got.get(item["key"]) or {"ok": False, "error": {"message": "the worker gave no answer for it"}}
        line = said(op, o, item, res)
        code = code or (0 if res.get("ok") else 1)
        print(f"{name}: {line}", file=out, flush=True)
    if code:
        _tail(log)
    return code


def start(plugin, how, ws, log):
    """A pool that starts the plugin's worker as the studio starts it, with the Python and weights run_how gave: the
    studio's cache and tmp folders for the plugin, and an empty folder for weights not downloaded (as the kit gives)."""
    from kakapo.runtime import setup as su
    from kakapo.runtime.pool import Pool

    pool = Pool(env_python=lambda p: how["python"], workspace=su._ws(ws), log_path=str(log))
    empty = Path(tempfile.mkdtemp(prefix="vs-weights-"))

    def params(p):
        base = su._ws(ws) / "work" / "plugin_cache" / p.id  # where the studio keeps its cache and tmp folders
        (base / "cache").mkdir(parents=True, exist_ok=True)
        (base / "tmp").mkdir(parents=True, exist_ok=True)
        weights = {}
        for w in plugin.variant.weights:
            got = how["weights"].get(w.name)
            if not got:
                got = empty / w.name
                got.mkdir(parents=True, exist_ok=True)
            weights[w.name] = str(got)
        return {"weights": {**weights, **how["weights"]}, "cache": str(base / "cache"), "tmp": str(base / "tmp"), "options": {}}

    pool.load_params = params
    return pool


def _tail(log, n=8):
    """The last lines the worker wrote on stderr, after a failure."""
    try:
        lines = [x for x in Path(log).read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()]
    except OSError:
        return
    if lines:
        print(f"The last lines of the worker's stderr ({log}):", file=sys.stderr)
        for x in lines[-n:]:
            print("  " + x, file=sys.stderr)


def add_parser(sub):
    """`plugins try`'s arguments, on the plugins command's subparsers."""
    p = sub.add_parser("try", help="run one plugin's worker on recordings, or on a text, and print each result in a line "
                                   "(STARTS ITS WORKER on this computer: a real model loads)",
                       description="Run one plugin's worker on recordings, or on a text (speak/1, sfx/1, music/1, "
                                   "translate/1), as the "
                                   "studio asks it, and print each item's result and any file written. This STARTS ITS "
                                   "WORKER on this computer: a real model loads. An installed or linked plugin runs in its "
                                   "own environment; a folder that is neither, with this Python (it says which).")
    p.add_argument("plugin", help="an installed plugin's id, or a plugin folder")
    p.add_argument("files", nargs="*", metavar="FILE", help="recordings, each handed over as a 32-bit float WAV")
    p.add_argument("--op", default=None, metavar="CONTRACT", help="the operation to run, like score_quality/1 (default: "
                                                                  "the plugin's first that takes what is given)")
    p.add_argument("--text", default=None, help="the text to say (speak/1), the prompt (sfx/1, music/1), or the lines to "
                                                "translate, one segment each (translate/1)")
    p.add_argument("--lang", default=None, help="the text's language (speak/1; default the op's first; translate/1: "
                                                "default unknown), or the recording's (transcribe/1)")
    p.add_argument("--to", default=None, help="translate/1: the language to translate into, like zh")
    p.add_argument("--context", default=None, help="translate/1: a few words on what is being said")
    p.add_argument("-o", "--out", default=None, help="with --text: the WAV to write; with recordings: the folder for "
                                                     "files it writes (default: a new temporary folder)")
    p.add_argument("--ref", default=None, metavar="FILE", help="speak/1: a clip of the voice to speak in (voice.refs)")
    p.add_argument("--ref-text", default=None, help="speak/1: what --ref says")
    p.add_argument("--dur", type=float, default=5.0, help="sfx/1, music/1: seconds to make (default 5)")
    p.add_argument("--seed", type=int, default=0, help="the item's seed (default 0)")
    p.add_argument("--python", default=None, help="the Python to start the worker with (default: as check --run)")
    p.add_argument("--variant", default=None, help="the [[variant]] to start (default: the one for this computer)")
    p.add_argument("--weights", action="append", default=[], metavar="NAME=FOLDER",
                   help="a folder holding the weights of that name (repeatable)")
    return p
