"""Write the audio.cpp runtime's families.toml (src/kakapo/plugins/kakapo.audio-cpp) from audio.cpp's own
model specs and licence table, for the studio's operations: speech (speak/1), transcription (transcribe/1), music
(music/1), sound effects (sfx/1) and singing voice conversion (convert_voice/1).

audio.cpp says of each family, in model_specs/<family>.json (in its release archive), what it does (`tasks`,
`capabilities`), its languages, its built-in voices, and its packages: the files on Hugging Face that make one build
of it (a repository, often audio-cpp/audio.cpp-gguf, which holds many families, and the files of that build in it).
docs/model_licenses.md has each family's licence and whether it allows commercial use. Nothing here runs audio.cpp.

    python scripts/hub_families_audiocpp.py <model_specs folder> <model_licenses.md> [version]

Each family is written with its default package (the one its spec marks `default`, else the recommended one, else
its first GGUF): the repository, the files, the folder they are in (`folder`, what a model of it is called by:
<repo>/<folder>, as on its page on Hugging Face) and the file or folder the program is given (`path`), as audio.cpp
gives an installed package to its own server (resolve_package_load): the package's first GGUF, or, for a family whose
loader tells its parts apart by their names (PARTS), the package's folder and a session option naming each part
(`session`). Every other GGUF package its spec lists is written under the family too (`[[<kind>.<family>.packages]]`,
other quantisations and other repositories' builds), each called by its own ref; a package that is only a part of a
model (AuK's Qwen and VAE, YuE2's VAE) is not a model, and goes into each package that lacks it, from the same
repository. A package in another repository than the default's has that repository's licence, not the family's
(`own_licence`): the studio reads its tag when it is added. Run it again when the runtime's audio.cpp changes.

Everything that differs between families comes from their specs, read by the same rules for all of them (no table of
models): for families with SVC, a package whose name carries a task word (a task the spec lists, or an
alias in TASK_WORDS) serves only that task, so their row takes the first package that serves its task; an operation's route is the first of its
ROUTES the family's `route` option offers, else the program's own default for the task; a speak family whose `route`
option offers a route of SPEAK_ROUTES gets a second speak row for it (`family` names the program's family, `route` the
route, `sings` that it sings its text as lyrics), its model called by the family's ref with "#<route>" after it.
"""
from __future__ import annotations

import json
import os
import posixpath
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "src" / "kakapo" / "plugins" / "kakapo.audio-cpp" / "families.toml"
# the studio's operations, by the spec's tasks; the program's task for each (audiocpp_cli --task)
KINDS = (("speak", ("tts", "clone")), ("transcribe", ("asr",)), ("music", ("music",)), ("sfx", ("sfx",)),
         ("convert_voice", ("svc",)))
# the operations whose models were written before those after them: a later operation's model whose ref one of these
# already uses is called by that ref with "#<its task>" after it, so the two never share a model id
FIRST_KINDS = ("speak", "transcribe", "music", "sfx")
# words in a package's name that say which task it is for, besides the tasks themselves (SoulX-Singer's SVS packages
# sing from a score: its music task; its SVC packages convert a singing voice)
TASK_WORDS = {"svs": "music"}
# the route each operation asks for, the first of these the family's `route` option offers; none: the task's default
ROUTES = {"convert_voice": ("style_preserved_svc",)}
# routes of a speak family that make a model of their own, which sings the text it is given as lyrics
SPEAK_ROUTES = ("text_to_singing",)
# the request options that shift a conversion's pitch by semitones (convert_voice/1's pitch_shift), the first it names
PITCH = ("pitch_shift", "semitone_shift", "source_shift_steps")
SKIP_STATUS = {"deprecated", "broken"}
PICTURES = ("image", "video", "num_frames", "height", "width")  # a family that takes or makes pictures: a talking head, a video model
# the request options the worker may send, each only to a family that names it (an option it does not take is refused)
# voices named as Kokoro names them (af_heart: an American English female voice): their language, gender and accent
KOKORO = {"voice_langs": {"a": "en", "b": "en", "e": "es", "f": "fr", "h": "hi", "i": "it", "j": "ja", "p": "pt", "z": "zh"},
          "voice_genders": {"f": "female", "m": "male"}, "voice_accents": {"a": "American", "b": "British"}}
SENT = ("duration_sec", "lyrics", "language", "seed", "speed", "instruct", "reference_text", "voice_id", "negative_prompt", "route",
        "style")
# the families whose loader tells a package's parts apart by their names (their resolve_package_load in audio.cpp
# 0.9.8): the program is given the package's folder, and each part by a session option, the first prefix its file's
# name starts with ("" is any). Every other family is given its package's first GGUF.
PARTS = {
    "auk": (("auk-base-", "auk.model_gguf"), ("auk-flash-", "auk.model_gguf"), ("qwen2.5-omni-3b-", "auk.qwen_gguf"),
            ("auk-vae-", "auk.vae_gguf")),
    "lfm2_audio": (("mmproj-", "lfm2_audio.mmproj_gguf"), ("vocoder-", "lfm2_audio.vocoder_gguf"),
                   ("tokenizer-", "lfm2_audio.detokenizer_gguf"), ("", "lfm2_audio.model_gguf")),
    "minimax_music3": (("language_model_", "minimax_music3.language_model_gguf"), ("rvq_depth_decoder_", "minimax_music3.rvq_depth_decoder_gguf"),
                       ("transformer_", "minimax_music3.flow_transformer_gguf")),
    "yue2": (("yue2-3b-", "yue2.model_gguf"), ("yue2-vae-", "yue2.vae_gguf")),
}
# of those, the part that makes a package a model: a package without it is a part of one (AuK's Qwen, YuE2's VAE),
# which goes into each model package lacking it (the spec's session option default names which)
MAIN = {"auk": "auk.model_gguf", "yue2": "yue2.model_gguf"}
NOT_MODELS = {"vocos_mel_24khz"}  # F5-TTS's: a vocoder for the original safetensors checkpoints, not a model
# music families with no length to ask for, which make a whole piece from a description and lyrics: the request option
# the description goes in. The studio cuts or pads what they make to the length asked (dur_s "emulated").
LENGTHLESS = {"yue2": "style"}
# GGUFs made for audio.cpp that its 0.9.8 specs do not list, each read on Hugging Face (2026-12-10, header bytes only):
# general.architecture = "audiocpp" and audiocpp.model_spec.family the family's. Hansda's embeds its sidecars;
# ngquocvinh's YuE2 has the same sidecars and VAE beside it as audio-cpp/Yue2-3B-GGUF.
_YUE2_SIDECARS = ["sidecars/yue2-model-config.json", "sidecars/yue2-generation-config.json", "sidecars/yue2-qwen.tiktoken",
                  "sidecars/yue2-vae-config.json"]
EXTRA = {
    "audio8_tts": [{"id": f"audio8_tts_realistic_air_{q.lower()}", "display_name": f"Audio8 TTS Realistic Air {q} GGUF (Hansda)",
                    "format": "gguf", "precision": q.lower(), "files": [f"Audio8-TTS-Realistic-Air-{q}.gguf"],
                    "download": {"kind": "huggingface_snapshot", "repo": "Hansda/Audio8-TTS-Realistic-Air-GGUF"}}
                   for q in ("Q8_0", "Q6_K", "Q4_K")],
    "yue2": [{"id": f"yue2_ngquocvinh_{q}", "display_name": f"Yue2 3B {q.upper()} GGUF (ngquocvinh)", "format": "gguf",
              "precision": q, "files": [*_YUE2_SIDECARS, f"yue2-3b-{q}.gguf"],
              "download": {"kind": "huggingface_snapshot", "repo": "ngquocvinh/YuE2-3B-GGUF"}}
             for q in ("q8_0", "q6_k", "q4_k_m", "bf16")]
            + [{"id": "yue2_ngquocvinh_vae_f16", "display_name": "Yue2 VAE F16 (ngquocvinh)", "format": "gguf", "precision": "f16",
                "files": [*_YUE2_SIDECARS, "yue2-vae-f16.gguf"], "download": {"kind": "huggingface_snapshot", "repo": "ngquocvinh/YuE2-3B-GGUF"}}],
}


def q(s) -> str:
    return json.dumps(str(s), ensure_ascii=False)


def qs(xs) -> str:
    return "[" + ", ".join(q(x) for x in xs) + "]"


def licences(md: str) -> dict:
    """{family: {"licence", "commercial", "upstream"}} from docs/model_licenses.md's table (its first row of a family)."""
    out = {}
    for line in md.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 4 or not cells[0].startswith("`"):
            continue
        fam = cells[0].split("`")[1]
        if fam in out:
            continue
        link = re.search(r"\((https://[^)]+)\)", cells[1])
        text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cells[2]).replace("<br>", "; ")
        out[fam] = {"licence": text, "commercial": cells[3].lower(), "upstream": link.group(1) if link else ""}
    return out


def _pack(spec: dict, p: dict):
    """One GGUF package of the spec, with the repository it is downloaded from; None when it is not on Hugging Face."""
    dl = p.get("download") or spec.get("package_defaults", {}).get("download") or {}
    if (p.get("format") or "gguf") != "gguf" or dl.get("kind") != "huggingface_snapshot" or not dl.get("repo") or not p.get("files"):
        return None
    files = list(p["files"])
    folder = p.get("strip_prefix") or os.path.commonpath([str(Path(f).parent) for f in files])  # the folder they share, else the top
    return {"package": p["id"], "name": re.sub(r"\s+GGUF\b", "", p.get("display_name") or p["id"]).strip(), "repo": dl["repo"],
            "gated": bool(dl.get("gated")), "files": files, "folder": "" if folder == "." else folder, "root": p.get("strip_prefix") or "",
            "precision": p.get("precision", "")}


def _session(fam: str, root: str, files) -> dict:
    """The session options that name a package's parts for a family of PARTS (the first of each, as audio.cpp's
    loader keeps it), relative to the package's folder."""
    out = {}
    for f in files:
        name = Path(f).name
        opt = next((o for pre, o in PARTS[fam] if name.endswith(".gguf") and name.startswith(pre)), None)
        if opt and opt not in out:
            out[opt] = posixpath.relpath(f, root) if root else f
        if fam == "auk" and name.startswith("auk-flash-") and name.endswith(".gguf"):
            out.setdefault("auk.variant", "flash")
    return out


def package_tasks(spec, package):
    """Explicit task metadata wins. Older specs encode task names only in the package id."""
    declared = package.get("tasks") or package.get("task")
    if declared:
        return {declared} if isinstance(declared, str) else set(declared)
    own = set(re.split(r"[_\W]+", str(spec["family"]).lower()))
    words = set(re.split(r"[_\W]+", str(package.get("id") or "").lower())) - own
    return {TASK_WORDS.get(w, w) for w in words if w in TASK_WORDS or w in spec.get("tasks", [])}


def packages(spec: dict, tasks=None) -> list:
    """The family's packages that are models, for `tasks` (None: any; see package_tasks), the default first (the one its spec
    marks `default`, else the recommended one, else its first GGUF, of those for the task): [] when that is not on
    Hugging Face. Each with the file or folder the program is given (`path`), the session options naming its parts
    (`session`), and the parts it lacks added from another package of the same repository."""
    fam = spec["family"]
    listed = [p for p in [*(spec.get("packages") or []), *EXTRA.get(fam, [])] if (p.get("format") or "gguf") == "gguf"]
    if tasks:
        tagged = [(p, package_tasks(spec, p)) for p in listed]
        # An explicitly matching build takes precedence over an unlabelled family default.
        listed = [p for p, tags in tagged if tags.intersection(tasks)] or [p for p, tags in tagged if not tags]
    rec = (spec.get("ui") or {}).get("recommended_package")
    first = next((p for p in listed if p.get("default")), None) or next((p for p in listed if p.get("id") == rec), None) or (listed[0] if listed else None)
    if first is None or _pack(spec, first) is None:
        return []
    packs = [x for x in (_pack(spec, p) for p in [first, *[p for p in listed if p is not first]]) if x]
    defaults = {o["name"]: o.get("default") for o in (spec.get("options") or {}).get("session") or []}
    own = {x["package"]: list(x["files"]) for x in packs}  # each package's own files, before parts are added
    out = []
    for pk in packs:
        if pk["package"] in NOT_MODELS:
            continue
        if fam in PARTS:
            pk["session"] = _session(fam, pk["root"], pk["files"])
            if fam in MAIN and MAIN[fam] not in pk["session"]:
                continue  # a part of a model, not one
            for _, opt in PARTS[fam]:
                want = defaults.get(opt.split(".", 1)[1])
                if opt in pk["session"] or not want:
                    continue
                part = next((x for x in packs if x["repo"] == pk["repo"] and x["root"] == pk["root"]
                             and any(Path(f).name == want for f in own[x["package"]])), None)
                if part:  # the part it lacks, as the family's loader picks it when it is not named
                    pk["files"] += [f for f in own[part["package"]] if f not in pk["files"] and (not f.endswith(".gguf") or Path(f).name == want)]
                    pk["session"][opt] = next(posixpath.relpath(f, pk["root"]) if pk["root"] else f for f in own[part["package"]] if Path(f).name == want)
            pk["path"] = pk["root"]
            pk["key"] = pk["session"].get(MAIN.get(fam, ""), "")
            pk["key"] = posixpath.join(pk["root"], pk["key"]) if pk["key"] and pk["root"] else pk["key"]
        else:
            ggufs = [f for f in pk["files"] if f.endswith(".gguf")]
            pk["path"] = ggufs[0] if ggufs else pk["folder"]
        pk["key"] = pk.get("key") or next((f for f in pk["files"] if f.endswith(".gguf")), pk["path"])
        pk["own_licence"] = pk["repo"] != packs[0]["repo"]
        out.append(pk)
    return out


def langs(spec) -> list:
    """The spec's languages as two-letter codes where they are ("en-us" is en), in its order."""
    out = []
    for x in spec.get("languages") or []:
        m = re.match(r"^([a-z]{2,3})(?:[-_ ].*)?$", str(x).lower())
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out


def lang_codes(spec) -> dict:
    """{code: the spec's own name for it} where they differ (Kokoro's "en" is "en-us"): the first of each."""
    out = {}
    for x in spec.get("languages") or []:
        m = re.match(r"^([a-z]{2,3})[-_ ]", str(x).lower())
        if m and m.group(1) not in out and str(x).lower() not in [str(y).lower() for y in spec["languages"] if str(y).lower() == m.group(1)]:
            out[m.group(1)] = str(x)
    return {k: v for k, v in out.items() if k not in [str(y).lower() for y in spec["languages"]]}


def option(spec, name):
    return next((o for o in (spec.get("options") or {}).get("request") or [] if o.get("name") == name), None)


def rows(spec: dict, lic: dict) -> dict:
    """{kind: the family's row} for each studio operation it does (its routes' own rows: all_rows)."""
    return {kind: row for kind, key, row in all_rows(spec, lic) if key == spec["family"]}


def all_rows(spec: dict, lic: dict) -> list:
    """[(kind, key, row)]: the family's row for each studio operation it does, and for a speak family each route of
    SPEAK_ROUTES it offers, a row of its own (key "<family>_<route>")."""
    tasks, caps = set(spec.get("tasks") or []), spec.get("capabilities") or {}
    names = [o.get("name", "") for o in (spec.get("options") or {}).get("request") or []]
    if spec.get("status") in SKIP_STATUS or any(w in n for n in names for w in PICTURES):
        return []
    flat = {c for v in caps.values() for c in v}
    routes = list((option(spec, "route") or {}).get("values") or [])

    def base(packs):
        pk = {k: v for k, v in packs[0].items() if k not in ("name", "root", "key", "own_licence")}
        return {"name": spec.get("display_name") or spec["family"], **pk, "packages": packs[1:], "langs": langs(spec), "lang_codes": lang_codes(spec), "status": spec.get("status", ""),
                "options": [n for n in SENT if n in names and (n != "style" or spec["family"] in LENGTHLESS)],
                **{k: v for k, v in lic.get(spec["family"], {}).items() if v}}

    out = []
    for kind, want in KINDS:
        if not tasks & set(want):
            continue
        # Do not reinterpret legacy unscoped package names outside singing conversion.
        scoped = "svc" in tasks or any(p.get("tasks") or p.get("task") for p in spec.get("packages") or [])
        packs = packages(spec, tasks.intersection(want) if scoped else None)
        if not packs:
            continue
        row, after = base(packs), []
        if kind == "speak":
            # Some specs omit tts capabilities entirely. An explicit empty list is authoritative.
            speech = caps.get("tts", flat)
            row["clone"] = "clone" in tasks or "speaker_reference" in speech
            row["task"] = "clon" if "clone" in tasks else "tts"
            vid = option(spec, "voice_id")
            voices = (spec.get("ui") or {}).get("builtin_voices") or (vid or {}).get("values") or []
            if voices and not row["clone"]:
                row["voices"] = list(voices)
                row["default_voice"] = (vid or {}).get("default") or voices[0]
                if all(re.fullmatch(r"[abefhijpz][fm]_[a-z]+", v) for v in voices):
                    row.update(KOKORO)
            row["instruct"] = bool(option(spec, "instruct")) or "style_control" in flat
            row["speed"] = bool(option(spec, "speed"))
            row["ref_text"] = bool(option(spec, "reference_text")) or "reference_text" in flat
            for route in (r for r in SPEAK_ROUTES if r in routes and "tts" in tasks and row["clone"]):  # it sings in the voice of a clip
                after.append((kind, f"{spec['family']}_{route}", {**row, "name": f"{row['name']} ({route.replace('_', ' ')})",
                                                                "family": spec["family"], "task": "tts", "route": route, "sings": True,
                                                                "instruct": False, "speed": False, "voices": None}))
        elif kind == "transcribe":
            row["task"], row["words"] = "asr", "word_timestamps" in flat
        elif kind == "convert_voice":
            if "speaker_reference" not in caps.get("svc", []):
                continue  # convert_voice/1 converts to the voice of the item's clip
            row["task"], row["clone"], row["sings"] = "svc", True, True
            row["route"] = next((r for r in ROUTES.get(kind, ()) if r in routes), "")
            pitch = next((option(spec, n) for n in PITCH if n in names), None)
            row["pitch_as"] = pitch["name"] if pitch else ""
            if pitch:
                row["pitch_integer"] = pitch.get("type", "int") == "int"
                for bound in ("min", "max"):
                    if type(pitch.get(bound)) in (int, float):
                        row[f"pitch_{bound}"] = pitch[bound]
            row["options"].extend(n for n in ("use_pitch_shift", "auto_pitch_shift", "auto_f0_adjust") if n in names)
        else:
            lengthless = kind == "music" and spec["family"] in LENGTHLESS
            if ("duration_sec" not in names and not lengthless) or spec.get("category") == "voice_conversion":
                continue  # one the studio cannot give a length, or one that changes a recording
            row["task"] = "gen"
            if lengthless:  # the description goes in its own option; what it makes is cut or padded to the length asked
                row["prompt_as"], row["length"] = LENGTHLESS[spec["family"]], "emulated"
            d = option(spec, "duration_sec") or {}
            row["least_s"] = max(float(d.get("min") or 0), 0.5)
            row["most_s"] = float(d.get("max") or (d["default"] if (d.get("default") or 0) > 30 else 240 if kind == "music" else 30))
            row["lyrics"] = kind == "music" and "lyrics" in caps.get("music", [])
            row["route"] = "text2music" if kind == "music" and not lengthless else ""
        out += [(kind, spec["family"], row), *after]
    return out


def table(specs: Path, md: str, version: str) -> str:
    lic = licences(md)
    found = {k: {} for k, _ in KINDS}
    for f in sorted(specs.glob("*.json")):
        spec = json.loads(f.read_text(encoding="utf-8"))
        for kind, key, row in all_rows(spec, lic):
            found[kind][key] = row
    earlier = set()  # the refs of FIRST_KINDS' models, in any case
    for kind, krows in found.items():  # what a model of each is called: <repo>/<folder>, else <repo>/<its file> when two share a folder
        fams = {k: v for k, v in krows.items() if "family" not in v}  # a route's own row: below
        seen = {}
        for row in fams.values():
            seen[(row["repo"], row["folder"])] = seen.get((row["repo"], row["folder"]), 0) + 1
        for row in fams.values():
            row["ref"] = "/".join(x for x in (row["repo"], row["folder"] if seen[(row["repo"], row["folder"])] == 1 else row["path"]) if x)
        taken = {row["ref"] for row in fams.values()}
        others = [pk for row in fams.values() for pk in row["packages"]]
        for pk in others:
            seen[(pk["repo"], pk["folder"])] = seen.get((pk["repo"], pk["folder"]), 0) + 1
        for row in fams.values():  # its other packages: by their folder when it is theirs alone, else by their model's file
            keep = []
            for pk in row["packages"]:
                ref = "/".join(x for x in (pk["repo"], pk["folder"] if seen[(pk["repo"], pk["folder"])] == 1 else pk["key"]) if x)
                if ref in taken:
                    print(f"skipped {kind}.{row['package']}: {pk['package']} would be called {ref}, as another is", file=sys.stderr)
                    continue
                taken.add(ref)
                keep.append({**pk, "ref": ref})
            row["packages"] = keep
        for key, row in krows.items():  # a route's own row: its family's model, by its ref with "#<route>" after it
            if key in fams:
                continue
            parent = fams.get(row["family"])
            if parent is None:
                print(f"skipped {kind}.{key}: its family has no {kind} row", file=sys.stderr)
                continue
            row["ref"] = f"{parent['ref']}#{row['route']}"
            row["packages"] = [{**pk, "ref": f"{pk['ref']}#{row['route']}"} for pk in parent["packages"]]
        found[kind] = {k: v for k, v in krows.items() if v.get("ref")}
        if kind in FIRST_KINDS:
            earlier |= {r.lower() for v in found[kind].values() for r in [v["ref"], *(pk["ref"] for pk in v["packages"])]}
            continue
        for row in found[kind].values():  # never the id of an earlier operation's model
            if row["ref"].lower() in earlier:
                row["ref"] = f"{row['ref']}#{row['task']}"
            for pk in row["packages"]:
                if pk["ref"].lower() in earlier:
                    pk["ref"] = f"{pk['ref']}#{row['task']}"
    lines = ["# What each audio.cpp family does for the studio, by operation: written by scripts/hub_families_audiocpp.py from",
             "# audio.cpp's model specs (model_specs/*.json in its release) and its docs/model_licenses.md. Do not edit by hand.",
             "# A family's package is the build of it the studio downloads: `repo`, its `files` in it, `folder`, `path` (what the",
             "# program is given, inside the download), `session` (the session options that name its parts) and `ref`, what a",
             "# model of it is called (<repo>/<folder>, as on its page). [[<kind>.<family>.packages]] are its other packages, each",
             "# a model of the family too; one with `own_licence` is in another repository, which says its licence.",
             "# `specs` is where the runtime's own model specs are, in its weights entry `specs_in`: the studio reads each family's",
             "# safe tuning settings from them when asked (runtime/runtime_settings.py), so they are not copied here.",
             'runtime = "audio.cpp"', f'version = "{version}"', 'specs = "audio.cpp/model_specs"', 'specs_in = "program"', ""]
    keys = ("name", "ref", "family", "package", "repo", "gated", "files", "folder", "path", "session", "precision", "task", "route",
            "prompt_as", "length", "langs", "lang_codes", "clone", "ref_text", "instruct", "speed", "voices", "default_voice", "words",
            "lyrics", "sings", "pitch_as", "pitch_integer", "pitch_min", "pitch_max",
            "least_s", "most_s", "voice_langs", "voice_genders", "voice_accents", "options", "status", "licence", "commercial", "upstream")
    pkeys = ("name", "ref", "package", "repo", "gated", "files", "folder", "path", "session", "precision", "own_licence")

    def write(row, ks, speak=False):
        for k in ks:
            v = row.get(k)
            if v is None or v == "" or v == [] or v == {} or (v is False and not (k == "clone" and speak)):
                continue
            lines.append(f"{k} = " + (qs(v) if isinstance(v, list) else ("true" if v is True else "false") if isinstance(v, bool)
                                      else "{" + ", ".join(f"{a if re.fullmatch(r'[A-Za-z0-9_-]+', a) else q(a)} = {q(b)}" for a, b in v.items()) + "}"
                                      if isinstance(v, dict) else f"{v:g}" if isinstance(v, (int, float)) else q(v)))

    for kind, fams in found.items():
        for fam, row in fams.items():
            lines.append(f"[{kind}.{fam}]")
            write(row, keys, kind in ("speak", "convert_voice"))
            lines.append("")
            for pk in row["packages"]:
                lines.append(f"[[{kind}.{fam}.packages]]")
                write(pk, pkeys)
                lines.append("")
    return "\n".join(lines)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 2:
        raise SystemExit(__doc__)
    text = table(Path(argv[0]), Path(argv[1]).read_text(encoding="utf-8"), argv[2] if len(argv) > 2 else "0.9.8")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    counts = {k: text.count(f"\n[{k}.") + text.startswith(f"[{k}.") for k, _ in KINDS}
    builds = {k: text.count(f"\n[[{k}.") for k, _ in KINDS}
    print(f"wrote {OUT.relative_to(ROOT)}: families {counts}, other packages {builds}")


if __name__ == "__main__":
    main()
