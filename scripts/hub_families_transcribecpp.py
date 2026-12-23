"""Write the transcribe.cpp runtime's families.toml (src/kakapo/plugins/kakapo.transcribe-cpp) from
transcribe.cpp's own model catalog, for the studio's transcription (transcribe/1).

transcribe.cpp keeps one record per model it publishes, catalog/<variant>.json in its repository: its loader family
(`family`, the GGUF's general.architecture), the repository its GGUFs are in on Hugging Face (`published_repo`,
handy-computer/<name>-gguf), the file of each quantization and its size (`downloads`), the languages it transcribes,
how fine its times are (`capabilities.timestamps.granularities`), how long a recording it takes at once (`max_audio_s`)
and its licence. Each repository holds every quantization of one model (F32 or BF16 to Q4_K_M), so a model is listed
rather than searched for: the families file says which one file of it the studio downloads. Records of models that do
not transcribe (speaker diarization, language ID, voice activity, end of turn: `role`) are left out. Nothing here runs
transcribe.cpp.

    python scripts/hub_families_transcribecpp.py <transcribe.cpp checkout>

A model is written with its Q8_0 file (transcribe.cpp measures its accuracy on that one), else F16, else its first;
one whose Q8_0 file is larger than BIG bytes with its Q4_K_M. Run it again when the runtime's transcribe.cpp changes.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "src" / "kakapo" / "plugins" / "kakapo.transcribe-cpp" / "families.toml"
HF = "https://huggingface.co"
BIG = 8_000_000_000  # a Q8_0 file larger than this (Voxtral Small 24B): its Q4_K_M instead
PREFER = ("Q8_0", "F16")
# licences whose commercial use a program can answer; anything else is left for a person to read ("conditional")
COMMERCIAL = {"apache-2.0": "yes", "mit": "yes", "bsd-2-clause": "yes", "bsd-3-clause": "yes", "cc-by-4.0": "yes", "cc-by-sa-4.0": "yes"}
WORDS = ("word", "token")  # granularities that time each word (a token's times are made into words)


def q(s) -> str:
    return json.dumps(str(s), ensure_ascii=False)


def qs(xs) -> str:
    return "[" + ", ".join(q(x) for x in xs) + "]"


def version(checkout: Path) -> str:
    """transcribe.cpp's version, as its Python bindings give it."""
    m = re.search(r'^version\s*=\s*"([^"]+)"', (checkout / "bindings" / "python" / "pyproject.toml").read_text(encoding="utf-8"), re.M)
    return m.group(1) if m else ""


def chosen(rec: dict):
    """The one GGUF of the model the studio downloads: {quant, filename, size_bytes}, or None when it lists none."""
    files = {d["quant"]: d for d in rec.get("downloads") or [] if d.get("filename", "").endswith(".gguf")}
    if not files:
        return None
    pick = next((files[x] for x in PREFER if x in files), None) or next(iter(files.values()))
    if pick["quant"] == "Q8_0" and int(pick.get("size_bytes") or 0) > BIG and "Q4_K_M" in files:
        pick = files["Q4_K_M"]
    return pick


def row(rec: dict):
    """The families file's [transcribe."<variant>"] table for one catalog record, or None for one the studio does not
    run: not a transcription model, not published, or no GGUF listed."""
    caps = rec.get("capabilities") or {}
    if rec.get("role", "asr") != "asr" or not (caps.get("transcribe") or {}).get("supported") or not rec.get("published_repo"):
        return None
    f = chosen(rec)
    if f is None:
        return None
    lic = rec.get("license") or {}
    spdx = str(lic.get("spdx") or "").lower()
    commercial = COMMERCIAL.get(spdx) or ("no" if "-nc" in spdx else "")
    grains = list((caps.get("timestamps") or {}).get("granularities") or []) if (caps.get("timestamps") or {}).get("supported") else []
    langs = list(rec.get("languages") or [])
    out = {"name": rec.get("display_name") or rec["variant"], "ref": rec["published_repo"], "repo": rec["published_repo"],
           "files": [f["filename"]], "path": f["filename"], "precision": f["quant"].lower(), "arch": rec["family"], "langs": langs}
    codes = {}
    for x in langs:  # a locale it names ("en-US") for the studio's code ("en"), when it names no bare one
        base = x.split("-")[0].lower()
        if "-" in x and base not in langs:
            codes.setdefault(base, x)
    for x, canon in (rec.get("language_aliases") or {}).items():  # its own spelling of a language others name otherwise
        codes.setdefault(canon, x)
    if codes:
        out["lang_codes"] = codes
    if len(langs) > 1:
        out["options"] = ["language"]  # a hint of the language spoken; with none it finds it itself
    out["words"] = any(g in WORDS for g in grains)
    out["times"] = next((g for g in ("token", "word", "segment") if g in grains), "none")
    if rec.get("max_audio_s"):
        out["most_s"] = float(rec["max_audio_s"])  # the longest recording it takes at once: a longer one is sent in pieces
    if caps.get("diarize", {}).get("supported"):
        out["speakers"] = True
    out["status"] = "supported"  # every model transcribe.cpp publishes is checked against its reference by WER
    out["licence"] = lic.get("display") or spdx
    if commercial:
        out["commercial"] = commercial
    if lic.get("link"):
        out["licence_url"] = lic["link"]
    out["upstream"] = rec.get("upstream_url") or f"{HF}/{rec['upstream_repo']}"
    return out


def toml(rows: dict, ver: str) -> str:
    lines = [
        "# What each transcribe.cpp model is, for transcription (transcribe/1): written by scripts/hub_families_transcribecpp.py",
        "# from transcribe.cpp's model catalog (catalog/<variant>.json in its repository). Do not edit by hand. Each table is",
        "# one model transcribe.cpp publishes (handy-computer/<name>-gguf on Hugging Face), called by its repository (`ref`):",
        "# `files`, the one GGUF of it the studio downloads, and `path`, that file; `arch`, the family its loader knows it by;",
        "# `times`, the finest times it gives (token, word, segment or none); `most_s`, the longest recording it takes at once.",
        'runtime = "transcribe.cpp"',
        f"version = {q(ver)}",
    ]
    for key in sorted(rows):
        r = rows[key]
        lines += ["", f"[transcribe.{q(key)}]"]
        for k, v in r.items():
            if isinstance(v, bool):
                lines.append(f"{k} = {'true' if v else 'false'}")
            elif isinstance(v, (int, float)):
                lines.append(f"{k} = {v}")
            elif isinstance(v, list):
                lines.append(f"{k} = {qs(v)}")
            elif isinstance(v, dict):
                lines.append(f"{k} = {{" + ", ".join(f"{q(a)} = {q(b)}" for a, b in v.items()) + "}")
            else:
                lines.append(f"{k} = {q(v)}")
    return "\n".join(lines) + "\n"


def rows_of(catalog: Path) -> dict:
    out = {}
    for p in sorted(catalog.glob("*.json")):
        if p.name.startswith("_"):
            continue
        rec = json.loads(p.read_text(encoding="utf-8"))
        r = row(rec)
        if r is not None:
            out[rec["variant"]] = r
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        raise SystemExit(__doc__)
    checkout = Path(argv[0])
    rows = rows_of(checkout / "catalog")
    OUT.write_text(toml(rows, version(checkout)), encoding="utf-8")
    print(f"{OUT}: {len(rows)} models")


if __name__ == "__main__":
    main()
