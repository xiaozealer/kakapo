"""What a model folder on this computer is, from its metadata alone, and hashing it when the user adds it.

    inspect(folder, workspace)      a Found: what the files are, what runs them, what is missing. Reads configs, the
                                    tokenizer's and the headers of the .safetensors. No network, no worker, no writing
    snapshots(caches, workspace)    the audio models in Hugging Face caches, inspected the same way
    hash_files(found, stop, ...)    the SHA-256 of every file the model would be loaded from
    register(found, ...)            remembers it (runtime/external.py)

Which family a model is and whether its runtime runs it here is the hub's own answer (hub.judge), given the folder's
files instead of a repository's. Only the families in LOCAL_FORMATS may run in place: their worker was read to load nothing but
the folder it is given and to write nothing into it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

from kakapo import config, hub
from kakapo.runtime import external

METADATA_MOST = 16 * 2**20  # a config or an index larger than this is not one
HEADER_MOST = 100 * 2**20  # the safetensors format's own limit
NAMES_MOST = 5000
LFS = b"version https://git-lfs"
ISO3 = {"eng": "en", "cmn": "zh", "zho": "zh", "spa": "es", "fra": "fr", "deu": "de", "por": "pt", "ita": "it", "nld": "nl",
        "rus": "ru", "ukr": "uk", "pol": "pl", "tur": "tr", "ara": "ar", "heb": "he", "hin": "hi", "ben": "bn", "tam": "ta",
        "tel": "te", "mar": "mr", "guj": "gu", "kan": "kn", "mal": "ml", "pan": "pa", "urd-script_arabic": "ur", "vie": "vi",
        "tha": "th", "ind": "id", "zlm": "ms", "tgl": "tl", "kor": "ko", "jpn": "ja", "swh": "sw", "ell": "el", "hun": "hu",
        "ron": "ro", "swe": "sv", "fin": "fi", "cat": "ca", "fas": "fa"}
LANGUAGE = re.compile(r"[a-z]{2,3}")


class NotUsable(Exception):
    """Why the folder cannot be used: status "incomplete" or "unsupported", a sentence, and the names of what is missing."""

    def __init__(self, status, en, zh, missing=()):
        super().__init__(en)
        self.status, self.problem, self.missing = status, {"en": en, "zh": zh}, list(missing)


class BadFolder(ValueError):
    """The path itself is not one Kakapo can look at."""


@dataclass
class Found:
    folder: str
    real: str
    name: str
    status: str = "ready"
    problem: dict | None = None
    missing: list = field(default_factory=list)
    origin: dict | None = None
    revisions: list = field(default_factory=list)
    task: str | None = None
    contract: str | None = None
    family: str | None = None
    runtime: str | None = None
    runtime_name: str | None = None
    languages: list = field(default_factory=list)
    needs_language: bool = False
    bytes: int = 0
    memory_gb: float | None = None
    files: dict = field(default_factory=dict)  # name -> stat of each file it would be loaded from
    facts: dict = field(default_factory=dict)  # what its descriptor is written from (hub.manifest)


def _absent(names):
    listed = ", ".join(names[:3]) + (f" (+{len(names) - 3})" if len(names) > 3 else "")
    return NotUsable("incomplete", f"Missing {listed}. Choose a folder with the whole model.",
                     f"缺少 {listed}。请选择包含完整模型的文件夹。", names)


def _broken(name):
    return NotUsable("incomplete", f"{name} is incomplete. Download it again.", f"{name} 不完整，请重新下载。", [name])


def _unsupported(en, zh):
    return NotUsable("unsupported", en, zh)


# ---------------- reading
def _file(real, name) -> Path:
    """The file, or NotUsable: gone, a link out of the folder, or the pointer Git LFS leaves for one never fetched."""
    try:
        path = external.target(real, name)
        with open(path, "rb") as f:
            start = f.read(len(LFS))
    except FileNotFoundError:
        raise _absent([name]) from None
    except ValueError:
        raise _unsupported(f"{name} is a link to somewhere else. Choose the folder that holds the real files.",
                           f"{name} 是指向别处的链接。请选择真正存放文件的文件夹。") from None
    except OSError:
        raise _unsupported(f"{name} cannot be read. Check the folder's permissions.", f"无法读取 {name}，请检查文件夹权限。") from None
    if not start or start == LFS:
        raise _broken(name)
    return path


def _json(real, name) -> dict:
    path = _file(real, name)
    try:
        if path.stat().st_size > METADATA_MOST:
            raise ValueError
        obj = json.loads(path.read_bytes().decode("utf-8"))
        if not isinstance(obj, dict):
            raise ValueError
        return obj
    except (OSError, ValueError, RecursionError):
        raise _unsupported(f"{name} is not a valid model file.", f"{name} 不是有效的模型文件。") from None


def _tensors(real, name) -> set:
    """The names in a .safetensors header, once the header is right and the file is as long as it says."""
    path = _file(real, name)
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            n = struct.unpack("<Q", f.read(8))[0]
            if not 2 <= n <= HEADER_MOST or 8 + n > size:
                raise _broken(name)
            head = json.loads(f.read(n))
        head.pop("__metadata__", None)
        end = 0
        for row in head.values():
            a, b = row["data_offsets"]
            if type(a) is not int or type(b) is not int or not 0 <= a <= b:
                raise ValueError
            end = max(end, b)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, struct.error):
        raise _broken(name) from None
    if not head or 8 + n + end != size:
        raise _broken(name)
    return set(head)


def _weights(real, names) -> list:
    """The .safetensors transformers would load, by its own order: the single file, else every shard of the index."""
    if "model.safetensors" in names:
        return ["model.safetensors"]
    index = "model.safetensors.index.json"
    if index not in names:
        if shards := sorted(n for n in names if re.fullmatch(r"model-\d+-of-\d+\.safetensors", n)):
            total = int(shards[0].rsplit("-", 1)[1].split(".")[0])
            every = [f"model-{i:05d}-of-{total:05d}.safetensors" for i in range(1, min(total, 1000) + 1)]
            raise _absent([index, *(n for n in every if n not in names)])
        if any(n.endswith(".gguf") for n in names):
            raise _unsupported("This is a GGUF model. Kakapo cannot open it in place yet. For chat, connect a local server that runs it.",
                               "这是 GGUF 模型，Kakapo 暂时不能就地打开。用于聊天时，请连接运行它的本机服务器。")
        if any(n.endswith((".bin", ".pt", ".pth", ".ckpt")) for n in names):
            raise _unsupported("Its weights are not in Safetensors format, the only one Kakapo opens in place.",
                               "它的权重不是 Safetensors 格式。Kakapo 只能就地打开这种格式。")
        raise _absent(["model.safetensors"])
    mapping = _json(real, index).get("weight_map")
    if not isinstance(mapping, dict) or not mapping or not all(
            isinstance(v, str) and Path(v).name == v and "\\" not in v and v.endswith(".safetensors") for v in mapping.values()):
        raise _unsupported("The list of weight files is not valid.", "权重文件列表无效。")
    shards = sorted(set(mapping.values()))
    if gone := [n for n in shards if n not in names]:
        raise _absent(gone)
    return shards


# ---------------- the folder
def _resolve(text) -> tuple:
    """(folder to use, [the other revisions]) from what was chosen: a model folder, or a cache's folder of a repository."""
    if not isinstance(text, str) or not text.strip() or len(text) > 4096 or "\0" in text:
        raise BadFolder("Choose a model folder.")
    try:
        text.encode("utf-8")
        folder = Path(text.strip()).expanduser()
        if not folder.is_absolute():
            raise BadFolder("Enter the folder's full path.")
        folder = Path(os.path.normpath(folder))
        if not folder.is_dir():
            raise BadFolder("There is no folder at that path." if not folder.is_file() else "Choose the folder that contains the model, not one of its files.")
        os.listdir(folder)
    except UnicodeError:
        raise BadFolder("Rename the folder to use standard characters.") from None
    except (OSError, RuntimeError):
        raise BadFolder("The folder cannot be read. Check its permissions.") from None
    if external.SNAPSHOT.fullmatch(folder.name) and (folder / "snapshots").is_dir():
        found = sorted((p for p in (folder / "snapshots").iterdir() if p.is_dir()), key=lambda p: (-p.stat().st_mtime, p.name))
        if not found:
            raise BadFolder("This download has no complete revision yet.")
        try:
            main = (folder / "refs" / "main").read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            main = ""
        return next((p for p in found if p.name == main), found[0]), found
    return folder, []


def owned(folder, workspace) -> bool:
    """Whether a folder is, contains or is inside something Kakapo manages and may delete. A snapshot in its Hugging
    Face cache is no such thing: nothing deletes one a model uses (external.guard)."""
    from kakapo.runtime import setup

    ws, models = setup._ws(workspace), setup._models_dir(setup._ws(workspace))
    caches = [models / "hub", config.hub_dir()]
    if external.repo_of(folder) and any(external.same(os.path.realpath(folder.parents[2]), os.path.realpath(c)) for c in caches):
        return False
    places = [models / "plugins", *caches, models / ".chat-downloads", ws / "studio", external.root(), config.runtimes_dir(),
              *(ws / "work" / x for x in ("plugins", "plugin_cache", "envs", "runtimes", "tmp"))]
    return external.within(os.path.realpath(models), os.path.realpath(folder)) or any(external.overlaps(folder, p) for p in places)


def _title(folder, origin, family="model") -> str:
    text = origin["repo"].split("/")[-1] if origin else folder.name
    return clean_name(text) or family


def clean_name(text) -> str:
    text = str(text).encode("utf-8", "replace").decode("utf-8")
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:80].strip()


def _whisper(real, names, cfg) -> tuple:
    lacks = [a for a, others in (("preprocessor_config.json", ["processor_config.json"]),) if a not in names and not any(o in names for o in others)]
    if "tokenizer.json" not in names and not {"vocab.json", "merges.txt"} <= names:
        lacks.append("tokenizer.json")
    if lacks:
        raise _absent(lacks)
    if type(cfg.get("d_model")) is not int:
        raise _unsupported("This Whisper model is laid out for another library, not for Transformers.",
                           "这个 Whisper 模型是为其他运行库准备的，不是 Transformers。")
    gen = _json(real, "generation_config.json") if "generation_config.json" in names else {}
    if gen.get("is_multilingual") is False:
        return ["en"], False
    known = gen.get("lang_to_id")
    heard = [m[1] for k in (known if isinstance(known, dict) else {}) if (m := re.fullmatch(r"<\|([a-z]{2,3})\|>", str(k)))]
    return heard, not heard


def _vits(real, names, cfg) -> tuple:
    if lacks := [n for n in ("tokenizer_config.json", "vocab.json") if n not in names]:
        raise _absent(lacks)
    tok = _json(real, "tokenizer_config.json")
    if tok.get("is_uroman"):
        raise _unsupported("This voice needs its text romanized first, which Kakapo does not do yet.",
                           "这个声音需要先把文字转换成罗马字母，Kakapo 暂时不支持。")
    if (cfg.get("num_speakers") or 1) != 1:
        raise _unsupported("This model has several voices. Only single-voice VITS models can be used in place now.",
                           "这个模型有多个声音。目前只能就地使用单一声音的 VITS 模型。")
    if tok.get("phonemize", True):  # its tokenizer reads every text as American English
        return ["en"], False
    code = str(tok.get("language") or "").lower()
    code = ISO3.get(code, code)
    return ([code], False) if LANGUAGE.fullmatch(code) else ([], True)


@dataclass(frozen=True)
class LocalFormat:
    """The checks required before letting a reviewed worker read an external folder."""
    tensors: tuple[str, ...]
    languages: Callable[[str, set, dict], tuple]


# Keyed by runtime, operation and family. The runtime manifest supplies the task,
# library, aliases and supported builds. The folder never supplies executable code.
LOCAL_FORMATS = {
    ("kakapo.transformers", "transcribe/1", "whisper"): LocalFormat(("encoder.conv1.weight", "decoder.embed_tokens.weight"), _whisper),
    ("kakapo.transformers", "speak/1", "vits"): LocalFormat(("text_encoder.embed_tokens.weight", "decoder.conv_pre.weight"), _vits),
}


def can_inspect(row: dict) -> bool:
    """Whether to offer local inspection for this Hub result. The actual folder still needs validation."""
    key = row.get("runtime"), row.get("contract"), row.get("family")
    formats = row.get("formats")
    return bool(row.get("runs") and not row.get("convert") and key in LOCAL_FORMATS and (not formats or ".safetensors" in formats))


def _match(cfg, names, registry, platform):
    """Read only audited runtimes, using the same rules as a Hub search."""
    from kakapo.runtime import registry as rg

    reg = registry if registry is not None else rg.load(platform=platform)
    for rid in dict.fromkeys(key[0] for key in LOCAL_FORMATS):
        plugin = reg.get(rid)
        if not plugin or plugin.source != "bundled" or not plugin.manifest.runtime:
            continue
        rt = hub.Runtime(plugin)
        for rule in rt.spec.search:
            family = rt.family_of(cfg, "", rule.contract)
            fmt = LOCAL_FORMATS.get((rid, rule.contract, family))
            if fmt is None:
                continue
            x = {"id": "", "library_name": rule.library, "siblings": [{"rfilename": n} for n in sorted(names)]}
            j = hub.judge(x, rt, config=cfg, platform=platform or reg.platform, task=rule.task)
            return rt, rule, fmt, j
    return None


def _audio(found, real, names, cfg, matched):
    rt, rule, fmt, j = matched
    contract, task, fam = rule.contract, rule.task, j["family"]
    found.task, found.contract, found.family, found.runtime, found.runtime_name = task, contract, fam, rt.id, rt.label
    if "adapter_config.json" in names:
        raise _unsupported("This folder holds an adapter. Merge it into its base model first.", "这个文件夹里是适配器（adapter），请先把它合并到基础模型。")
    if cfg.get("quantization_config") or cfg.get("custom_pipelines"):
        raise _unsupported("This model needs extra code or packages that Kakapo does not use for local folders.",
                           "这个模型需要额外的代码或软件包，Kakapo 不会对本机文件夹使用它们。")
    weights = _weights(real, names)
    if not j["runs"]:  # no build for this computer, say
        raise _unsupported(j["why"]["en"], j["why"]["zh"])
    tensors = set().union(*(_tensors(real, n) for n in weights))
    if not all(any(t == p or t.endswith("." + p) for t in tensors) for p in fmt.tensors):
        raise _unsupported(f"Its weights are not laid out as {rt.label} loads this family.", f"它的权重不是 {rt.label} 加载这类模型的格式。")
    found.languages, found.needs_language = fmt.languages(real, names, cfg)
    use = {n for n in names if external.watched(n)} | set(weights)
    for n in sorted(use - set(weights)):
        _file(real, n)
    found.files = {n: external.stat_of(external.target(real, n)) for n in sorted(use)}
    found.bytes = sum(s["size"] for s in found.files.values())
    found.memory_gb = hub.estimate_memory_gb(found.bytes)
    row = rt.families(contract)[fam]
    found.facts = {"external": True, "repo": "", "page": rt.plugin.manifest.homepage, "family": fam, "runtime": rt.label, "runtime_id": rt.id,
                   "contract": contract, "takes": {k: bool(row.get(k)) for k in hub.WRITES[contract]}, "requires": [], "langs": {},
                   "voice_langs": {}, "voices": [], "default_voice": "", "presets": [], "size_mb": max(1, round(found.bytes / 1e6)),
                   "memory_gb": found.memory_gb, "sample_rate": hub._find_rate(cfg) or int(row.get("sample_rate") or hub.DEFAULT_RATE),
                   "licence": "", "licence_files": [], "gated": False, "tried": bool(j["tried"]), "skip": [], "only": [], "convert": "",
                   "variants": rt.variants()}


def _chat(found, folder, names):
    """A folder the chat runtimes can open, by their own check of its metadata."""
    from kakapo.studio import chat_hub

    found.task = "chat"
    weights = _weights(found.real, names)
    for n in ("tokenizer.json", *weights):
        _tensors(found.real, n) if n in weights else _file(found.real, n)
    if strays := sorted(n for n in names if n.startswith("model") and n.endswith(".safetensors") and n not in weights):
        # MLX loads every model*.safetensors there is, so a second copy would be mixed into the first
        raise _unsupported(f"This folder mixes two sets of weights ({strays[0]}). Keep one set in its own folder.",
                           f"这个文件夹混有两套权重（{strays[0]}），请把其中一套单独放在一个文件夹。")
    try:
        found.runtime = found.runtime_name = chat_hub.local_runtime(folder)
        found.family = str(_json(found.real, "config.json").get("model_type") or "") or None
    except (ValueError, OSError, ImportError, RecursionError) as ex:
        said = str(ex) if isinstance(ex, ValueError) and str(ex) else "Kakapo has no runtime for this chat model."
        raise _unsupported(external.private(said, {"folder": str(folder), "real": found.real}), "Kakapo 无法使用这个聊天模型。") from None
    found.bytes = sum(external.target(found.real, n).stat().st_size for n in weights)
    from kakapo import llm_builtin

    found.memory_gb = llm_builtin.estimate_gb(found.bytes)


def inspect(folder, workspace=None, *, registry=None, platform=None, revisions=True) -> Found:
    """What the folder is. BadFolder when the path cannot be looked at; otherwise a Found, whose status says whether it
    can be used and whose problem says why not."""
    folder, others = _resolve(folder)
    real = os.path.realpath(folder)
    repo = external.repo_of(folder) or external.repo_of(real)
    origin = {"repo": repo[0], "revision": repo[1]} if repo else None
    found = Found(str(folder), real, _title(folder, origin), origin=origin)
    if revisions and len(others) > 1:
        for p in others:
            found.revisions.append({"folder": str(p), "revision": p.name,
                                    "complete": inspect(str(p), workspace, registry=registry, platform=platform, revisions=False).status == "ready"})
    try:
        names = set(os.listdir(real))
        if len(names) > NAMES_MOST:
            raise _unsupported("This folder has too many files to be one model.", "这个文件夹的文件太多，不像是单个模型。")
        if "config.json" not in names:
            if "adapter_config.json" in names:
                raise _unsupported("This folder holds an adapter. Merge it into its base model first.",
                                   "这个文件夹里是适配器（adapter），请先把它合并到基础模型。")
            if not any(n.endswith(".safetensors") for n in names):
                _weights(real, names - {"model.safetensors.index.json"})
            raise _absent(["config.json"])
        cfg = _json(real, "config.json")
        if matched := _match(cfg, names, registry, platform):
            _audio(found, real, names, cfg, matched)
            if owned(folder, workspace):
                raise BadFolder("Kakapo already manages this folder. Choose the model from the list instead.")
        elif config.is_llm_folder(folder) or any("CausalLM" in str(a) for a in cfg.get("architectures") or []):
            _chat(found, folder, names)
        else:
            kind = clean_name(cfg.get("model_type") or "")[:40]
            raise _unsupported(f"Kakapo cannot use this kind of model{f' ({kind})' if kind else ''} from a local folder yet.",
                               f"Kakapo 暂时不能从本机文件夹使用这类模型{f'（{kind}）' if kind else ''}。")
    except NotUsable as ex:
        found.status, found.problem, found.missing = ex.status, ex.problem, ex.missing
        found.files, found.facts = {}, {}
    except OSError:
        raise BadFolder("The folder cannot be read. Check that its drive is connected.") from None
    return found


def snapshots(caches, workspace=None, *, registry=None, platform=None) -> list:
    """The audio models of the audited families in Hugging Face caches, complete or not."""
    out, seen = [], set()
    for cache in caches:
        try:
            folders = sorted(Path(cache).glob("models--*/snapshots/*"))
        except OSError:
            continue
        for folder in folders:
            try:
                f = inspect(str(folder), workspace, registry=registry, platform=platform, revisions=False)
            except BadFolder:
                continue
            if f.task in ("speech", "listening") and f.status != "unsupported" and f.real not in seen:
                seen.add(f.real)
                out.append(f)
    return out


# ---------------- adding it
def current(found) -> bool:
    """Whether the files are still the ones that were inspected."""
    try:
        return found.files == {n: external.stat_of(external.target(found.real, n)) for n in found.files}
    except (OSError, ValueError):
        return False


def hash_files(real, stats, stop=lambda: False, progress=lambda frac: None) -> dict:
    """{name: stat + sha256 + target} of the files. Raises InterruptedError when stopped, ValueError when one changed
    while it was read."""
    total, done, out = sum(s["size"] for s in stats.values()) or 1, 0, {}
    for name, stat in stats.items():
        path = external.target(real, name)
        digest = hashlib.sha256()
        with open(path, "rb") as f:
            while chunk := f.read(4 * 2**20):
                if stop():
                    raise InterruptedError
                digest.update(chunk)
                done += len(chunk)
                progress(min(1.0, done / total))
        if external.stat_of(path) != stat:
            raise ValueError("A file changed while it was being checked. Try again.")
        out[name] = {**stat, "sha256": digest.hexdigest(), "target": str(path)}
    return out


def new_id(family) -> str:
    return f"local.{re.sub(r'[^a-z0-9]+', '-', family.lower()).strip('-') or 'model'}-{secrets.token_hex(4)}"


def register(found, files, workspace=None, *, plugin_id, name="", language="") -> str:
    """Remember an inspected and hashed model. Returns its id: another's when the same files are already registered."""
    digest = external.content_digest(files)
    name = clean_name(name) or found.name
    languages = [language] if found.needs_language else found.languages
    facts = {**found.facts, "id": plugin_id, "name": name, "ref": name, "revision": f"sha256:{digest}",
             "languages": languages, "languages_known": True, "read_on": time.strftime("%Y-%m-%d")}
    if found.contract == "speak/1":  # its one voice, listed so that a chapter's voices can be given it
        facts.update(presets=[{"id": "default", "label": name, "gender": "", "lang": languages[0]}], default_voice="default", voices=["default"])
    record = {"id": plugin_id, "name": name, "folder": found.folder, "real": found.real, "origin": found.origin, "task": found.task,
              "contract": found.contract, "family": found.family, "runtime": found.runtime, "languages": languages, "bytes": found.bytes,
              "digest": digest, "files": files, "added": datetime.now(UTC).isoformat(timespec="seconds"), "tested": None}
    return external.add(workspace, record, lambda folder: hub.make(facts, folder))


def runtime_ready(found, workspace=None, registry=None) -> bool:
    """Whether the runtime that would run it is installed, without anything being made."""
    from kakapo.runtime import registry as rg
    from kakapo.runtime import setup

    if found.task == "chat":
        from kakapo.runtime import chat_runtimes

        try:
            return bool(chat_runtimes.executable(found.runtime, Path(found.folder)))
        except (OSError, ValueError, KeyError):
            return False
    reg = registry if registry is not None else rg.load(workspace=workspace)
    provider = reg.get(found.runtime or "")
    if provider is None or provider.variant is None:
        return False
    p = replace(provider, code=provider.folder)
    if setup.env_ready(p, workspace):
        return True
    if not (setup._ws(workspace) / "work" / "envs").is_dir():
        return False  # asking for the shared environment's folder would make this one
    shared = setup.shared_env_dir(p, workspace)
    return shared is not None and (shared / setup.DONE).exists()
