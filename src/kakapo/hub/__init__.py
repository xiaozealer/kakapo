"""Models found on Hugging Face for the runtimes here: search, whether one runs on this computer, and the folder of
data that adds it (docs/design/RUNTIMES.md).

    rows = search("kokoro", task="speech")      # what Hugging Face lists, each with `runs` and the sentence why not
    facts = inspect("mlx-community/Kokoro-82M-bf16")
    folder = make(facts, tmp_folder)              # plugin.toml ([model]), model.json, README: no code
    plugin_id = add("mlx-community/Kokoro-82M-bf16", workspace)   # inspect, make, and install it as `plugins add` does

No model on Hugging Face runs by being downloaded: something must load it. What loads one is a runtime, a plugin with a
[runtime] table (registry.runtimes(), the bundled one being mlx-audio): it says which kinds of work it finds models of
and how Hugging Face is asked for them ([[runtime.search]]), how a repository is recognised ([runtime.match]: the
weights files it needs, the config.json keys that name a family, then the repository's name), and what each family it
knows takes (its families file). A repository runs here when a runtime for its kind runs on this computer, has its
weights and knows its family; everything else is refused in one sentence, before anything is downloaded. Recognising
reads files; nothing of the runtime is run.

What is added is a folder of data, [model] runtime and family with its weights: it gets a row under Models, set-up
downloads its weights and makes (or reuses) the runtime's environment, a model that clones a voice is offered as a
chapter's speech model, and removing it is removing a plugin. Its worker is the runtime's, started for it.

The licence is the repo's licence tag, read by a program: `verified = false`, and the manifest says so.
Nothing here downloads weights. search and inspect ask huggingface.co (the words typed, and the repo's name).
"""
from __future__ import annotations

import fnmatch
import json
import re
import shutil
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

HF = "https://huggingface.co"
AGENT = "kakapo"  # nothing of the user or the project goes in a request
PUBLISHER = "hf"  # the generated plugins are hf.<owner>-<name>
MACOS = "14.0"  # the oldest macOS MLX has wheels for
RATE_OUT = ("out_sample_rate", "output_sample_rate")
RATE_KEYS = ("sample_rate", "sampling_rate")
DEFAULT_RATE = 24000
LANGS = ("en", "zh")  # the languages the studio writes its text in
# the operations a model found on Hugging Face is written for, and what its family's row says it takes
WRITES = {"speak/1": ("clone", "ref_text", "voice", "instruct", "lang", "speed", "sings"), "transcribe/1": ("lang", "words"),
          "music/1": ("lyrics",), "sfx/1": (), "convert_voice/1": ("clone", "sings", "pitch_as")}
INDEX = "model_index.json"  # a diffusers pipeline's: its class (_class_name) and its parts
# licence tags a program can read the answer from; anything else is "conditional" until a person reads it
PERMISSIVE = {"apache-2.0", "mit", "bsd-2-clause", "bsd-3-clause", "bsd-3-clause-clear", "cc0-1.0", "unlicense", "isc", "openrail"}
ATTRIBUTION = {"cc-by-4.0", "cc-by-3.0", "cc-by-sa-4.0", "cc-by-sa-3.0"}


class HubError(RuntimeError):
    """What could not be done, as a sentence for the user."""


class RepoNotFound(HubError):
    """A definite Hub 404, distinct from a failed query or access problem."""


# ----- the runtimes -----

class Runtime:
    """A runtime plugin as the hub reads it: its [runtime] table, its families file, and where it runs."""

    def __init__(self, plugin):
        from kakapo.runtime import native_discovery

        self.plugin, self.id, self.spec = plugin, plugin.id, plugin.manifest.runtime
        self.table = tomllib.loads((Path(plugin.folder) / self.spec.families).read_text(encoding="utf-8"))
        # the managed runtime this plugin is, when its installed versions say what they support
        # (runtime/native_discovery.py): its active version's snapshot comes first, the families file over it only
        # where a library cannot say; with no snapshot, the families file is all there is
        self.native = native_discovery.for_plugin(plugin.id)
        self._merged = {}
        facts = native_discovery.facts(self.native) if self.native else None
        self.native_version = (facts or {}).get("version") or ""
        self.ambiguous = set(self.table.get("ambiguous", [])) | set((facts or {}).get("ambiguous") or [])
        # what to say on a computer it does not run on, when "does not run on this computer" is not enough (its
        # families file's [not_here] {en, zh}: faster-whisper on a Mac, where other runtimes run the same models)
        nh = self.table.get("not_here")
        self._not_here = nh if isinstance(nh, dict) and nh.get("en") and nh.get("zh") else None
        self.label = f"{self.table.get('runtime', plugin.name)} {self.native_version or self.table.get('version', plugin.manifest.version)}"
        variants = plugin.manifest.variants
        self.platforms = sorted({x for v in variants for x in v.platforms}) if all(v.platforms for v in variants) else []
        tried = Path(plugin.folder) / "tried.toml"  # the families a maintainer verified (runtime/verify.py ship)
        self.tried = tomllib.loads(tried.read_text(encoding="utf-8")) if tried.is_file() else {}

    def not_here(self, here) -> dict:
        """Why it does not run on the platform `here`: its own sentence for that platform, else the builds there are."""
        from kakapo.runtime import manifest as mf

        own = self._not_here
        if own and here in own.get("platforms", [here]):
            return {"en": own["en"], "zh": own["zh"]}
        return mf.unavailable(self.label, self.plugin.manifest.variants, here)

    def variants(self) -> list:
        """What a model of it says of each of its builds: (name, backend), and the platforms when they are not the
        ones a manifest takes for that backend."""
        from kakapo.runtime.manifest_rules import PLATFORMS

        return [(v.name, v.backend, *([list(v.platforms)] if (v.preview or v.backend in PLATFORMS) and v.platforms != PLATFORMS.get(v.backend, ()) else []))
                for v in self.plugin.manifest.variants]

    def rule(self, task):
        """Its [[runtime.search]] for a kind of work, or None."""
        return next((x for x in self.spec.search if x.task == task), None)

    def families(self, contract="speak/1") -> dict:
        """The families of models of an operation the runtime knows: its families file's table of that name
        ([speak.<family>], [transcribe.<family>]), each `tried` when its tried.toml says it passed verify. With a
        snapshot of the active installed version, the families that version runs (native_discovery.overlay)."""
        from kakapo.runtime import native_discovery

        kind = str(contract).split("/")[0]
        if contract not in self._merged:
            curated = self.table.get(kind, {})
            rows = native_discovery.families(self.native, contract) if self.native else None
            self._merged[contract] = curated if rows is None else native_discovery.overlay(self.native, rows, curated)
        passed = {k for k, v in self.tried.get(kind, {}).items() if v.get("verdict") == "passed"}
        return {k: {**v, "tried": True} if k in passed else v for k, v in self._merged[contract].items()}

    def resolve(self, config: dict | None, native=False) -> dict:
        """The config with the model_type the runtime itself would load it as (mlx-audio's model_type_from_config:
        a Fluid Speech config says parakeet). native: ask the active installed version (an explicit inspection of one
        repository: once per exact config); else as the studio knows mlx-audio resolves it, without starting anything."""
        from kakapo.runtime import native_discovery

        c = dict(config or {})
        if self.native:
            t = native_discovery.model_type(self.native, c, native_check=native)
            if t and t != c.get("model_type"):
                c["model_type"] = t
        return c

    def listed(self, task) -> bool:
        """Whether the runtime lists its models of a kind of work itself (`listed` in its [[runtime.search]]): each
        family of its families file is one model, called by its `ref`, rather than a repo found by searching."""
        rule = self.rule(task)
        return bool(rule and rule.listed)

    def builds(self, contract="speak/1") -> list:
        """Each model a listing runtime has of an operation, [(family, row)]: each family's own package, then its others
        (families.toml [[<kind>.<family>.packages]]: other quantisations, other repositories' builds), each row the
        family's with that package's files, ref and session options. A package from another repository than the
        family's (`own_licence`) does not take the family's licence: its repository's own is read when it is added."""
        out = []
        for k, v in self.families(contract).items():
            fam = {x: y for x, y in v.items() if x != "packages"}
            out.append((k, fam))
            for pk in v.get("packages") or []:
                theirs = {x: y for x, y in fam.items() if not (pk.get("own_licence") and x in ("licence", "commercial", "upstream"))}
                out.append((k, {**theirs, "session": {}, **pk, "default": False}))
        return out

    def build_of(self, text, contract="speak/1"):
        """(family, row) of the model called `text` (its ref, <repo>/<folder> or <repo>/<file>, or its page's
        address), or None."""
        want = (ref_name(text) or "").lower()
        return next(((k, v) for k, v in self.builds(contract) if want and str(v.get("ref", "")).lower() == want), None)

    def ref_of(self, text, contract="speak/1") -> str | None:
        """The family whose model is called `text`, or None."""
        got = self.build_of(text, contract)
        return got[0] if got else None

    def family_of(self, config: dict | None, repo: str, contract="speak/1", native=False) -> str | None:
        """The family the runtime would load the repo as for an operation, or None: the config.json keys it names
        ([runtime.match] config), then the keys a family's config is known by when it names none (config_keys), then a
        part of the repo's name (split at dashes), each under its other names for a family (aliases). A generic name
        (the families file's `ambiguous`: "llama") is a family by its config only, never by the repo's name."""
        fams = self.families(contract)
        names = {a.lower(): k for k, v in fams.items() for a in v.get("aliases", [])}
        names.update({k.lower(): k for k in fams})
        c = self.resolve(config, native)
        for key in self.spec.config:
            v = c.get(key)
            if isinstance(v, str) and v.lower() in names:
                return names[v.lower()]
        for k, v in fams.items():
            if v.get("config_keys") and all(x in c for x in v["config_keys"]):
                return k
        if not self.spec.name:
            return None
        names = {a: k for a, k in names.items() if a not in self.ambiguous}
        parts = repo.lower().split("/")[-1].split("-")
        for n in range(len(parts), 0, -1):  # the longest run of parts first: "chatterbox_turbo" before "chatterbox"
            for i in range(len(parts) - n + 1):
                for sep in ("_", "-"):
                    got = sep.join(parts[i:i + n])
                    if got in names:
                        return names[got]
        return None


def runtimes(task=None, registry=None) -> list:
    """The runtimes here (registry.runtimes), each read once: those that find models of `task` when it is given."""
    from kakapo.runtime import registry as rg

    reg = registry if registry is not None else rg.load()
    return [Runtime(p) for p in reg.runtimes(task)]


def findable(registry=None) -> list:
    """Audio search categories. Chat has its own snapshot inspector and installer."""
    from kakapo.runtime.registry import TASKS

    tasks = set(TASKS.values()) | {"other"} | {t for r in runtimes(registry=registry) for t in r.spec.tasks()}
    return sorted(tasks - {"llm"})


def searchable(task, registry=None) -> bool:
    return task in findable(registry)


def labels(registry=None) -> str:
    """The runtimes here by name and version, for a sentence: "mlx-audio 0.6.5"."""
    return ", ".join(r.label for r in runtimes(registry=registry))


def packages(requires) -> str:
    """The packages of a family's `requires`, by name: "misaki, spacy" for "misaki==0.9.4", "spacy", "x @ https://...". """
    return ", ".join(dict.fromkeys(re.split(r"[\s=<>!~\[@;]", r.strip(), maxsplit=1)[0] for r in requires))


# ----- asking Hugging Face -----

def _get(url, timeout=30, *, limit=None):
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read(limit + 1) if limit else r.read()
            if limit and len(data) > limit:
                raise HubError("The model configuration is too large to preview.")
            return json.loads(data.decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise HubError("Hugging Face does not show that repository without signing in; it may be private or gated.") from None
        if e.code == 404:
            raise RepoNotFound("Hugging Face has no such repository.") from None
        raise HubError(f"Hugging Face answered with an error ({e.code}); try again in a while.") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise HubError("Hugging Face could not be reached; check the connection and try again.") from None
    except ValueError:
        raise HubError("Hugging Face's answer could not be read.") from None


_SIGNED = """import json, sys, tempfile
from huggingface_hub import hf_hub_download
with tempfile.TemporaryDirectory() as d:
    with open(hf_hub_download(sys.argv[1], sys.argv[2], revision=sys.argv[3] or None, local_dir=d), encoding="utf-8") as f:
        print(json.dumps(json.load(f)))
"""


def signed_in(repo, name, revision="", timeout=60):
    """A small JSON file of a gated repo (its model_index.json, its config.json), read with this computer's Hugging
    Face sign-in, as set-up downloads the repo's weights: in the studio's main environment, by huggingface_hub, into a
    folder of its own that is deleted after. None when it cannot be read (not signed in, the terms not agreed to on the
    repo's page, offline)."""
    import subprocess

    from kakapo import config, models

    try:
        p = subprocess.run([models.env_python("main"), "-c", _SIGNED, repo, name, revision or ""], capture_output=True, text=True,
                           timeout=timeout, env=config.child_env())
        got = json.loads((p.stdout or "").strip().splitlines()[-1]) if p.returncode == 0 and (p.stdout or "").strip() else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    return got if isinstance(got, dict) else None


def repo_name(text: str) -> str | None:
    """owner/name from what was typed or pasted (a repo's name or its page's address), or None."""
    t = re.split(r"[?#]", (text or "").strip(), maxsplit=1)[0]
    t = re.sub(r"^https?://(www\.)?huggingface\.co/", "", t).strip("/")
    m = re.fullmatch(r"([A-Za-z0-9][\w.-]*)/([\w.-]+)(/.*)?", t)
    return f"{m.group(1)}/{m.group(2)}" if m else None


def ref_name(text: str) -> str | None:
    """What a model in a repository's folder is called, <owner>/<name>/<folder...>, from what was typed or pasted (its
    name, or its page's address, with tree/<revision> or blob/<revision> in it), or None."""
    # Bare package refs can use a #task suffix to distinguish builds in the same folder.
    t = (text or "").strip()
    if t.startswith(("https://", "http://")):
        t = re.split(r"[?#]", t, maxsplit=1)[0]
    t = re.sub(r"^https?://(www\.)?huggingface\.co/", "", t).strip("/")
    t = re.sub(r"^([^/]+/[^/]+)/(tree|blob|resolve)/[^/]+", r"\1", t)
    return t if re.fullmatch(r"[A-Za-z0-9][\w.-]*/[\w.-]+(/[^/]+)*", t) else None


def _licence_tag(x) -> str:
    """The repo's licence as its card or its tags give it, in lowercase; "" when it gives none."""
    lic = (x.get("cardData") or {}).get("license")
    if isinstance(lic, list):
        lic = lic[0] if lic else ""
    if not lic:
        lic = next((t.split(":", 1)[1] for t in x.get("tags") or [] if isinstance(t, str) and t.startswith("license:")), "")
    return str(lic or "").strip().lower()


def _langs(x, every=False) -> list:
    """The languages the repo's card names: the studio's own two among them, or (every) all it names."""
    card = x.get("cardData") or {}
    got = card.get("language") or [t for t in x.get("tags") or [] if re.fullmatch(r"[a-z]{2}", t)]
    got = [got] if isinstance(got, str) else list(got or [])
    if every:
        return list(dict.fromkeys(str(l).lower() for l in got if re.fullmatch(r"[a-z]{2,3}", str(l).lower())))
    return [l for l in LANGS if l in got]


def judge(x, rt, config=None, platform=None, task="speech", native=False) -> dict:
    """Whether the repo Hugging Face describes as `x` runs here with the runtime `rt`, for a kind of work: {"family",
    "runs", "why" {en, zh} when it does not, "notes" [{en, zh}] to know before adding}. platform: this computer's by
    default. native: an explicit inspection, which may ask the installed runtime how it reads the config."""
    from kakapo.runtime import manifest as mf

    repo = x.get("id") or ""
    files = [s.get("rfilename", "") for s in x.get("siblings") or []]
    rule = rt.rule(task)
    contract = rule.contract if rule else "speak/1"
    fam = rt.family_of(_config(x, config), repo, contract, native=native)
    row = rt.families(contract).get(fam or "", {})
    out = {"family": fam, "runs": False, "why": None, "notes": [], "clone": bool(row.get("clone")), "tried": bool(row.get("tried")),
           "runtime": rt.id, "contract": contract, "convert": ""}
    if row.get("native"):
        out.update(native=True, runtime_version=rt.native_version)
    here = platform or mf.current_platform()
    runtime = rt.label

    def no(en, zh):
        out["why"] = {"en": en, "zh": zh}
        return out

    if x.get("private"):
        return no("It is a private repository.", "这是一个私有仓库。")
    if rt.platforms and here not in rt.platforms:
        out["why"] = rt.not_here(here)
        return out
    libs = {str(x.get("library_name") or "").lower()} | {str(t).lower() for t in x.get("tags") or []}
    conv = converted(x, rt, fam, contract, config)
    if rule and rule.library and rule.library not in libs and not original(x, rt, fam, contract, config) and not conv:
        # the same family in another library's layout (MLX, PyTorch), unless the family's original repos load as
        # published or once set-up converted them
        other = str(x.get("library_name") or "") or "another library"
        return no(f"Its weights are laid out for {other}, not for {runtime}.", f"它的权重是为 {other} 准备的，不是 {runtime}。")
    if files and not conv and not any(fnmatch.fnmatch(f, g) for f in files for g in rt.spec.weights):
        kinds = ", ".join(g.lstrip("*") for g in rt.spec.weights)
        return no(f"It has none of the weights {runtime} loads ({kinds}): another format, which needs a plugin with code.",
                  f"它没有 {runtime} 能加载的权重（{kinds}）：是另一种格式，需要带代码的插件。")
    lacks = [f for f in row.get("layout") or [] if files and f not in files]
    if lacks:  # the family's model_type in another layout: its makers' own (Qwen's Qwen3-ASR is thinker.*), not this runtime's
        return no(f"It is laid out as its makers publish it, not as {runtime} loads this family (it has no {', '.join(lacks)}).",
                  f"它是按发布者自己的格式存放的，不是 {runtime} 加载这类模型的格式（没有 {', '.join(lacks)}）。")
    if aligner(x, row, config):
        return no("It is a forced aligner: it times a transcript it is given rather than writing one, so it is not offered for listening.",
                  "这是强制对齐模型：它给已有的文字稿标时间，而不是把声音写成文字，所以不提供给听写使用。")
    if fam is None and "_class_name" in rt.spec.config and INDEX in files and x.get("gated") and "_class_name" not in _config(x, config):
        return no("Hugging Face shows which pipeline it is (its model_index.json) only to those who agreed to its terms on its page: "
                  "agree there, sign in to Hugging Face on this computer (`hf auth login`), then add it by its name.",
                  "Hugging Face 只向在其页面上同意条款的人显示它是哪种管线（model_index.json）：先在那里同意，"
                  "在这台电脑上登录 Hugging Face（`hf auth login`），再按名称添加它。")
    if fam is None:
        return no(f"The studio's runtime ({runtime}) has no family for this model, so it needs a plugin with code.",
                  f"工作室的运行库（{runtime}）里没有这个模型的类型，需要带代码的插件。")
    if row.get("unsupported"):
        return no(f"{runtime} knows this family, but the studio does not run it yet: it needs more than {runtime} gives.",
                  f"{runtime} 认识这类模型，但工作室暂时还不能运行它：它需要 {runtime} 之外的更多部分。")
    if row.get("missing"):
        pk = ", ".join(row["missing"])
        return no(f"It needs packages the studio does not add yet ({pk}).", f"它需要工作室暂时不会安装的软件包（{pk}）。")
    if row.get("requires") and fam not in rt.spec.locks:
        pk = packages(row["requires"])
        return no(f"It needs packages its runtime has no environment for yet ({pk}).", f"它需要的软件包（{pk}）在运行库里还没有对应的运行环境。")
    if conv and (conv["converter"] not in rt.spec.locks or not rt.spec.convert):
        pk = packages(conv.get("requires") or []) or "?"
        return no(f"Its weights must be converted first, which needs packages its runtime has no environment for yet ({pk}).",
                  f"它的权重要先转换，而转换所需的软件包（{pk}）在运行库里还没有对应的运行环境。")
    out["runs"] = True
    out["convert"] = conv["converter"] if conv else ""
    out["notes"] = _notes(contract, row, runtime, conv)
    return out


def aligner(x, row, config=None) -> bool:
    """Whether x is a forced aligner its family's runtime files under transcription (families.toml `aligners`: model
    types, or words of a repo's name with dashes and underscores left out)."""
    names = [str(n).lower() for n in row.get("aligners") or []]
    if not names:
        return False
    kind = str(_config(x, config).get("model_type") or "").lower()
    name = re.sub(r"[-_]", "", str(x.get("id") or "").split("/")[-1].lower())
    return kind in names or any(re.sub(r"[-_]", "", n) in name for n in names)


def original(x, rt, fam, contract, config=None) -> bool:
    """Whether x is an original repository of its family (Qwen's Qwen3-TTS, NVIDIA's Parakeet) that rt loads as
    published, though it is not in rt's library: its config.json names the family (not only the repo's name), and the
    library Hugging Face names for it ("" for none) is one of the family's `originals` (families.toml, checked against
    the repos' weights)."""
    row = rt.families(contract).get(fam or "", {})
    lib = str(x.get("library_name") or "").lower()
    return bool(row.get("originals")) and lib in row["originals"] and rt.family_of(_config(x, config), "", contract) == fam


def converted(x, rt, fam, contract, config=None) -> dict | None:
    """The conversion of x's family (families.toml [<kind>.<family>.convert]) when x is one of the family's original
    repositories that rt runs once set-up converted its weights (Kokoro's .pth, Chatterbox's PyTorch safetensors,
    Kitten's ONNX), else None. Such a repo: the library Hugging Face names for it ("" for none) is one of the
    conversion's `libraries`, it has a file of each of its `files` patterns, and its config.json names the family or
    has each of its `config` keys; the last is checked only when a config.json was read (`config`), as a search's
    listing says too little of one."""
    conv = rt.families(contract).get(fam or "", {}).get("convert")
    if not isinstance(conv, dict) or not conv.get("converter"):
        return None
    lib, files = str(x.get("library_name") or "").lower(), _files(x)
    if lib not in conv.get("libraries", []) or not all(any(fnmatch.fnmatch(f, g) for f in files) for g in conv.get("files", [])):
        return None
    if config is not None:
        c = _config(x, config)
        if rt.family_of(c, "", contract) != fam and not all(k in c for k in conv.get("config", [])):
            return None
    return conv


def _notes(contract, row, runtime, conv=None) -> list:
    """What to know of a family before adding a model of it, [{en, zh}]; conv: its conversion, for an original
    repository whose weights set-up converts."""
    out = {"notes": []}
    if contract == "music/1" and not row.get("lyrics"):
        out["notes"].append({"en": "It makes music without singing: words to sing are left out.",
                             "zh": "它只生成不带演唱的音乐：要唱的歌词会被略过。"})
    elif contract == "transcribe/1":
        if not row.get("words"):
            out["notes"].append({"en": "It is not known to time each word: the studio times what it hears as the model gives it.",
                                 "zh": "不确定它能否给出每个词的时间：工作室按模型给出的时间使用。"})
    elif contract == "speak/1" and not row.get("clone") and row.get("voices"):
        out["notes"].append({"en": "It speaks in voices of its own: each voice of a chapter is given one of them, which you can change in that voice's clips.",
                             "zh": "它用自带的声音朗读：章节里的每个声音会分到其中一个，可以在该声音的片段里更换。"})
    elif contract == "speak/1" and not row.get("clone"):
        out["notes"].append({"en": "It speaks in a voice of its own that it does not list, so it is not offered as a chapter's speech model.",
                             "zh": "它用自带的声音朗读，但没有列出这些声音，所以不能选作章节的语音模型。"})
    elif contract == "speak/1" and row.get("sings"):
        out["notes"].append({"en": "It sings the text it is given as lyrics, in the voice of a clip.",
                             "zh": "它用录音片段里的声音，把给出的文字当作歌词演唱。"})
    elif contract == "convert_voice/1" and not row.get("pitch_as"):
        out["notes"].append({"en": "Keep pitch shift at zero. This model cannot transpose a vocal.",
                             "zh": "请将移调设为零。此模型不支持人声移调。"})
    if row.get("requires"):
        out["notes"].append({"en": "It needs a few packages of its own, so it runs in an environment of its family's, made at set-up.",
                             "zh": "它需要几个自己的软件包，所以在它这一类模型共用的运行环境里运行，安装时建好。"})
    if conv:
        pk = packages(conv.get("requires") or [])
        out["notes"].append({"en": f"Its weights are published in another layout: set-up converts them once for {runtime}, after the download, "
                                   f"in an environment that also has {pk}.",
                             "zh": f"它的权重是以另一种格式发布的：下载后，安装时会把它们转换成 {runtime} 能加载的格式（只转换一次），"
                                   f"所用的运行环境里另有 {pk}。"})
    if not row.get("tried"):
        out["notes"].append({"en": f"Not tried with the studio: {runtime} knows this family, and that is all that is known.",
                             "zh": f"尚未在工作室里试过：只知道 {runtime} 支持这类模型。"})
    if row.get("status") == "experimental":
        out["notes"].append({"en": f"{runtime} calls its support for this family experimental.",
                             "zh": f"{runtime} 对这类模型的支持还处于试验阶段。"})
    if row.get("commercial") == "no":
        out["notes"].append({"en": f"Its licence ({row.get('licence', 'its own')}) does not allow commercial use.",
                             "zh": f"它的许可（{row.get('licence', '自有许可')}）不允许商业使用。"})
    return out["notes"]


def _listed(rt, fam, row, task, platform=None, installed=None) -> dict:
    """A search row for a family of a runtime that lists its models: the model its families file names, as a repo's
    row is (no request to Hugging Face: the row says what the files are)."""
    from kakapo.runtime import manifest as mf

    ref, here = row["ref"], platform or mf.current_platform()
    contract = rt.rule(task).contract
    pid = plugin_id(ref)
    file = ref[len(row["repo"]):].strip("/")  # a package called by its file (several share its folder): that file's page
    page = f"{HF}/{row['repo']}" + (f"/blob/main/{file}" if file.endswith(".gguf") else f"/tree/main/{row['folder']}" if row.get("folder") else "")
    out = {"repo": ref, "name": row.get("name") or fam, "owner": ref.split("/")[0], "url": page, "downloads": 0,
           "licence": str(row.get("licence") or "").lower(), "gated": bool(row.get("gated")), "plugin": pid,
           "added": pid in (installed or ()), "family": fam, "runs": True, "why": None, "notes": [],
           "clone": bool(row.get("clone")), "tried": bool(row.get("tried")), "runtime": rt.id, "contract": contract}
    if rt.platforms and here not in rt.platforms:
        out["runs"] = False
        out["why"] = rt.not_here(here)
        return out
    out["notes"] = _notes(contract, row, rt.label)
    return out


def _listed_rows(rt, task, words, platform=None, installed=None) -> list:
    """The models a listing runtime has of a kind of work that match `words` (each of them in the family's key, name
    or ref), those it calls supported first: each family's own package, and another of its packages when the words
    name it and not the family's own ("ace step xl", "q4", a repository's name)."""
    ws = [w for w in (words or "").lower().split() if w]

    def hit(k, v):
        capability = "singing" if v.get("sings") else ""
        return all(w in f"{k} {capability} {v.get('name', '')} {v.get('ref', '')} {v.get('package', '')}".lower() for w in ws)

    builds = rt.builds(rt.rule(task).contract)
    own = {k for k, v in builds if v.get("default") is not False and hit(k, v)}
    hits = [(k, v) for k, v in builds if (k in own and v.get("default") is not False) or (ws and k not in own and v.get("default") is False and hit(k, v))]
    hits.sort(key=lambda kv: (kv[1].get("status") != "supported", not kv[1].get("tried"), kv[1].get("default") is False, kv[1].get("name", kv[0]).lower()))
    return [_listed(rt, k, v, task, platform, installed) for k, v in hits]


def _config(x, config=None) -> dict:
    """The config a family is named by: the one given (config.json or model_index.json, read by inspect), else what
    Hugging Face's listing has of it, with a diffusers pipeline's class (config.diffusers, or a "diffusers:<class>" tag)
    as its `_class_name`."""
    c = dict(config if config is not None else x.get("config") or {})
    d = c.get("diffusers")
    if isinstance(d, dict):
        c = {**d, **c}
    if "_class_name" not in c:
        tag = next((t.split(":", 1)[1] for t in x.get("tags") or [] if isinstance(t, str) and t.startswith("diffusers:")), None)
        if tag:
            c["_class_name"] = tag
    return c


def _files(x) -> list:
    return [s.get("rfilename", "") for s in x.get("siblings") or []]


def _best(x, rts, config=None, platform=None, task="speech", native=False) -> dict:
    """judge() with the first runtime that runs the repo; else the answer of the runtime whose library the repo is laid
    out for (Hugging Face's library_name and tags: faster-whisper's sentence for a CTranslate2 Whisper on a Mac, not
    mlx-audio's), else of the first that runs on this computer, else the first one's."""
    from kakapo.runtime import manifest as mf

    answers = [judge(x, rt, config=config, platform=platform, task=task, native=native) for rt in rts]
    ran = next((j for j in answers if j["runs"]), None)
    if ran is not None:
        return ran
    libs = {str(x.get("library_name") or "").lower()} | {str(t).lower() for t in x.get("tags") or []}
    here = platform or mf.current_platform()

    def rank(pair):
        rule = pair[1].rule(task)
        return (not (rule and rule.library and rule.library in libs), bool(pair[1].platforms) and here not in pair[1].platforms)

    return min(zip(answers, rts), key=rank)[0]


def _row(x, rts, installed=None, platform=None, task="speech", *, native=False, listing=()) -> dict:
    repo = x.get("id") or ""
    if rts:
        j = _best(x, rts, platform=platform, task=task, native=native)
    else:
        # A catalogue only accepts its declared builds. A similarly named repo is never a build.
        labels = ", ".join(rt.label for rt in listing)
        why = ({"en": f"Only packaged builds listed by {labels} can be installed for this task.",
                "zh": f"此任务只能安装 {labels} 目录中列出的模型包。"} if listing else
               {"en": "Studio has no runtime for importing Hub repositories in this category.",
                "zh": "工作室暂无可在此类别中导入 Hugging Face 仓库的运行库。"})
        j = dict(runs=False, why=why, notes=[], family=None, runtime=None, tried=False, clone=False,
                 contract=listing[0].rule(task).contract if listing else None, task=task, compatibility="unsupported")
    pid = plugin_id(repo)
    formats = sorted({Path(f).suffix.lower() for f in _files(x)} & {".pt", ".pth", ".ckpt", ".gguf", ".safetensors", ".onnx", ".bin"})
    return {"formats": formats, "repo": repo, "name": repo.split("/")[-1], "owner": repo.split("/")[0], "url": f"{HF}/{repo}",
            "downloads": int(x.get("downloads") or 0), "licence": _licence_tag(x), "gated": bool(x.get("gated")),
            "plugin": pid, "added": pid in (installed or ()), **j}


class Catalogue:
    """Resolve model names locally. Only an exact repository can redirect a download.

    A converted build also answers to its upstream repository. A fork with the same
    name stays independent and must pass the normal runtime compatibility checks.
    """

    def __init__(self, registry, task):
        from kakapo.runtime.registry import task_of

        self.models = {}
        self.repos = {}
        for p in registry.plugins():
            m = p.manifest
            if not p.variant or not m.ops or (m.catalogue.get("task") or task_of(m.ops[0].name) or "other") != task:
                continue
            main = next((w for w in p.variant.weights if w.name == "main"), None)
            refs = [x for x in (main.repo, main.upstream) if x] if main else []
            self.models[p.id] = [p.name, p.id, m.catalogue.get("id", ""), *refs]
            if p.source == "bundled" and m.catalogue:
                for ref in refs:
                    self.repos.setdefault(ref.casefold(), p)

    def bundled(self, text):
        return self.repos.get((repo_name(text) or "").casefold())

    def matches(self, text):
        def key(value):
            return re.sub(r"[\W_]+", "", value.casefold())

        if repo := repo_name(text):
            return [pid for pid, names in self.models.items() if any(repo.casefold() == name.casefold() for name in names)]
        query = key(text)
        return [pid for pid, names in self.models.items() if any(query in key(name) for name in names)]


def search(words: str, task="speech", limit=20, get=None, installed=None, platform=None, registry=None, signed=None,
           warnings=None) -> list:
    """Merge catalogue builds and task-specific results with unrestricted repository discovery.
    Only an explicit query searches outside the task. Each hit still has to pass the runtime's
    checks for that task. Preserve usable results if one of the Hub requests fails.
    """
    signed = signed or (signed_in if get is None else None)  # Hugging Face itself; not a source given instead
    every = runtimes(task, registry)
    if not every and not searchable(task, registry):
        return []
    listing = [rt for rt in every if rt.listed(task)]
    rts = [rt for rt in every if not rt.listed(task)]
    words = (words or "").strip()
    for rt in listing:  # one of the models a runtime lists, by its name or its page's address
        got = rt.build_of(words, rt.rule(task).contract)
        if got:
            return [_listed(rt, *got, task, platform, installed)]
    exact = repo_name(words)
    listed = [r for rt in listing for r in _listed_rows(rt, task, exact or words, platform, installed)]
    if exact:
        listed = [r for r in listed if repo_name(r["repo"]).casefold() == exact.casefold()]
        if listed and ref_name(words) == exact:  # a repo containing multiple installable packages, including when offline
            return listed
    get = get or _get
    if exact:
        try:
            x = get(f"{HF}/api/models/{urllib.parse.quote(exact)}?config=true")
        except RepoNotFound:
            return []
        if not isinstance(x, dict) or not isinstance(x.get("id"), str) or not x["id"]:
            raise HubError("Hugging Face's answer could not be read.")
        for rt in rts:  # its model_index.json, whatever library Hugging Face names for it; a gated one's with the sign-in
            x = _indexed(x, rt, get, signed)
        # An exact repository is an explicit inspection. Hub summaries can omit the
        # nested keys the installed registry uses to disambiguate architectures.
        revision = x.get("sha")
        if (any(rt.native_version for rt in rts) and not x.get("private") and not x.get("gated")
                and isinstance(revision, str) and re.fullmatch("[a-f0-9]{40}", revision)
                and any(f.get("rfilename") == "config.json" for f in x.get("siblings") or [])):
            try:
                url = f"{HF}/{exact}/resolve/{revision}/config.json"
                cfg = _get(url, limit=1 << 20) if get is _get else get(url)
            except HubError:
                cfg = None
            if isinstance(cfg, dict):
                x = {**x, "config": {**_config(x), **cfg}}
        return [_row(x, rts, installed, platform, task, native=True, listing=listing)]
    base = {**({"search": words} if words else {}), "sort": "downloads", "direction": "-1", "limit": str(int(limit)),
            "full": "true", "config": "true"}
    queries = []
    for rt in rts:
        rule = rt.rule(task)
        asks = [{**({"filter": rule.library} if rule.library else {}), "pipeline_tag": rule.pipeline_tag}]
        if rule.library and any(r.get("originals") or r.get("convert") for r in rt.families(rule.contract).values()):
            asks.append({"pipeline_tag": rule.pipeline_tag})  # the original repos it loads, in whatever library
        asks += [{"filter": t} for t in rule.tags]  # models that name no task, by their pipeline's tag
        queries.extend(asks)
    if words:
        queries.append({})  # A public repository may have no task, tags or library at all.
    rows, errors = {}, []
    # Several packages may share a repository. Keep distinct package refs, but do not
    # append a second, non-installable result for the repository containing them.
    covered = {repo_name(v["repo"]).casefold() for v in listed}
    for query in dict.fromkeys(urllib.parse.urlencode({**base, **ask}) for ask in queries):
        try:
            hits = get(f"{HF}/api/models?{query}")
            if not isinstance(hits, list):
                raise HubError("Hugging Face's answer could not be read.")
        except HubError as exc:
            errors.append(exc)
            continue
        for x in hits:
            if not isinstance(x, dict) or not isinstance(x.get("id"), str) or not x["id"]:
                continue
            key = x["id"].casefold()
            if key in covered or key in rows:
                continue
            for rt in rts:
                x = _indexed(x, rt, get)
            rows[key] = _row(x, rts, installed, platform, task, listing=listing)
    if errors:
        if not listed and not rows:
            raise errors[0]
        if warnings is not None:
            warnings.append(str(errors[0]))
    found = sorted(rows.values(), key=lambda r: -r["downloads"])
    return [r for r in found if r["runs"]] + listed + [r for r in found if not r["runs"]]


def _indexed(x, rt, get, signed=None) -> dict:
    """The listing's repo, with its model_index.json read as its config when it has one, the runtime names a family by
    a pipeline's class, and the listing does not name it: a repo whatever library Hugging Face names for it (Stability's
    Stable Audio Open is stable-audio-tools' and diffusers'). A gated repo shows it only to those who agreed to its
    terms: signed(repo, file, revision) reads it with this computer's Hugging Face sign-in, when given."""
    if "_class_name" not in rt.spec.config or "_class_name" in _config(x) or INDEX not in _files(x):
        return x
    try:
        idx = get(f"{HF}/{x['id']}/resolve/{x.get('sha') or 'main'}/{INDEX}")
    except HubError:
        idx = signed(x["id"], INDEX, x.get("sha") or "") if signed and x.get("gated") else None
    return {**x, "config": {**(x.get("config") or {}), **idx}} if isinstance(idx, dict) else x


def _find_rate(config) -> int | None:
    """The rate of the audio the model makes, as far as its config.json says: a key that names the output's rate,
    wherever it is, else a sample rate at the top (one further down is often the rate of what the model listens to)."""
    def ok(v):
        return isinstance(v, int) and not isinstance(v, bool) and 8000 <= v <= 96000

    def deep(d):
        for k in RATE_OUT:
            if ok(d.get(k)):
                return d[k]
        return next((r for v in d.values() if isinstance(v, dict) and (r := deep(v))), None)

    if not isinstance(config, dict):
        return None
    return deep(config) or next((config[k] for k in RATE_KEYS if ok(config.get(k))), None)


def licence_facts(tag: str) -> dict:
    """The manifest's [licence] answers a program can give from a licence tag: yes for the permissive ones, no for a
    non-commercial one, conditional for the rest (and for no tag). Never verified."""
    t = (tag or "").lower()
    if t in PERMISSIVE:
        return {"commercial_use": "yes", "outputs": "unrestricted"}
    if t in ATTRIBUTION:
        return {"commercial_use": "yes", "outputs": "attribution"}
    if "-nc" in t or "non-commercial" in t or "noncommercial" in t:
        return {"commercial_use": "no", "outputs": "non-commercial"}
    return {"commercial_use": "conditional", "outputs": "conditional"}


def plugin_id(repo: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", repo.lower()).strip("-")
    return f"{PUBLISHER}.{slug}"


def model_id(text: str, task="speech", registry=None) -> str:
    """The id a model added from what was typed or pasted gets: of one a runtime lists (its ref), else of the repo."""
    if registry is not None and (existing := Catalogue(registry, task).bundled(text)):
        return existing.id
    for rt in runtimes(task, registry):
        got = rt.listed(task) and rt.build_of(text, rt.rule(task).contract)
        if got:
            return plugin_id(got[1]["ref"])
    return plugin_id(repo_name(text) or text)


def estimate_memory_gb(size_bytes: int) -> int:
    """Shared estimate for audio weights from the Hub and local folders. Advisory only."""
    return max(2, round(size_bytes / 1e9 * 1.5 + 1))


def preview_memory(repo, task, registry, get=None):
    """Estimate using the same files and runtime as installation. Never sign in or fetch weights for search."""
    from kakapo.runtime.local_weights import offline

    if offline() and get is None:
        return None
    if not repo_name(repo) or len(repo) > 512 or not searchable(task, registry):
        return None

    def public(url):
        # inspect reads the public file inventory first, then small configuration files.
        data = get(url) if get else _get(url, timeout=8, limit=2 << 20)
        if not isinstance(data, dict):
            raise HubError("Missing model metadata.")
        if url.startswith(f"{HF}/api/models/"):
            if data.get("private") or data.get("gated"):
                raise HubError("No public model metadata.")
            files = data.get("siblings") or []
            if not files or any(type(f.get("size")) is not int or f["size"] < 0 for f in files):
                raise HubError("Incomplete file sizes.")
        return data

    try:
        facts = inspect(repo, task=task, registry=registry, platform=registry.platform, get=public)
    except (HubError, TypeError, ValueError, AttributeError, KeyError, OverflowError, OSError):
        return None
    # The importer uses a minimum placeholder for unknown sizes. Don't label that as a small model.
    return facts["memory_gb"] if facts["size_mb"] > 1 and not facts.get("gated") else None


def inspect(repo: str, get=None, platform=None, task="speech", registry=None, signed=None) -> dict:
    """Everything the model's folder is written from, read from Hugging Face: the repo's facts (its commit, files and
    sizes, licence tag, languages, whether it is gated), its config.json (or a pipeline's model_index.json), and the
    answer of the runtime that runs it. A gated repo's are read with this computer's Hugging Face sign-in
    (signed(repo, file, revision), signed_in when `get` is Hugging Face's). Raises HubError when the repo cannot be read or does not run
    here."""
    signed = signed or (signed_in if get is None else None)  # Hugging Face itself; not a source given instead
    every = runtimes(task, registry)
    if not every:
        raise HubError("No runtime here finds models of this kind on Hugging Face.")
    get = get or _get
    for rt in every:
        got = rt.listed(task) and rt.build_of(repo, rt.rule(task).contract)
        if got:
            return _inspect_listed(rt, *got, task, get, platform)
    rts = [rt for rt in every if not rt.listed(task)]
    name = repo_name(repo)
    if not rts or not name:
        raise HubError("Write the repository as owner/name, as on its Hugging Face page." if not name else
                       "That is not one of the models the runtimes here list.")
    x = get(f"{HF}/api/models/{urllib.parse.quote(name)}?blobs=true")
    files = [s for s in x.get("siblings") or [] if s.get("rfilename")]
    config, unread = {}, False
    for f in ("config.json", INDEX):  # a model's config, a diffusers pipeline's index
        if any(s["rfilename"] == f for s in files):
            try:
                got = get(f"{HF}/{name}/resolve/{x.get('sha') or 'main'}/{f}")
            except HubError:
                got = signed(name, f, x.get("sha") or "") if signed and x.get("gated") else None
                unread = unread or got is None
            config.update(got if isinstance(got, dict) else {})
    j = _best(x, rts, config=_config(x, config) if config else None, platform=platform, task=task, native=True)
    if not j["runs"] and j["family"] is None and unread and x.get("gated"):
        raise HubError("Hugging Face shows this repository's files only to those who accepted its terms on its page, so the "
                       "studio cannot read which model it is: agree there, sign in to Hugging Face on this computer "
                       "(`hf auth login`), then try again.")
    if not j["runs"]:
        raise HubError(j["why"]["en"])
    rt = next(r for r in rts if r.id == j["runtime"])
    contract = rt.rule(task).contract
    if contract not in WRITES:
        raise HubError(f"The studio cannot write a model of {contract} from Hugging Face yet.")
    row = rt.families(contract)[j["family"]]
    names = [s["rfilename"] for s in files]
    conv = row["convert"] if j["convert"] else {}
    only = list(conv.get("only") or [])
    skip = skipped(rt, names)
    if conv:  # an original converted at set-up: what its converter reads is downloaded, whatever the runtime skips
        need = [n for n in names if any(fnmatch.fnmatch(n, g) for g in only + list(conv.get("files") or []))]
        skip = [g for g in skip if not any(fnmatch.fnmatch(n, g) for n in need)]

    def fetched(n):
        return not any(fnmatch.fnmatch(n, g) for g in skip) and (not only or any(fnmatch.fnmatch(n, g) for g in only))

    size = sum(int(s.get("size") or 0) for s in files if fetched(s["rfilename"]))
    tag = _licence_tag(x)
    mine = conv.get("voices") or row.get("voices")  # an original's voices, before they are converted
    voices = sorted({Path(n).stem for n in names if mine and fnmatch.fnmatch(n, mine)})
    langs = _langs(x, every=True)
    if row.get("langs"):
        langs = [l for l in LANGS if l in row["langs"] and (l in langs or not langs)] or langs
    presets = presets_of(voices, row, langs or list(LANGS))
    return {"repo": name, "revision": x.get("sha") or "", "id": plugin_id(name), "name": name.split("/")[-1], "presets": presets,
            "family": j["family"], "takes": {k: bool(row.get(k)) for k in WRITES[contract]},
            "requires": list(row.get("requires", [])), "langs": dict(row.get("langs", {})), "voice_langs": dict(row.get("voice_langs", {})),
            "default_voice": row.get("default_voice", ""), "voices": voices,
            "least_s": float(row.get("least_s") or 0), "most_s": float(row.get("most_s") or 30),
            "size_mb": max(1, round(size / 1e6)), "memory_gb": estimate_memory_gb(size),
            "sample_rate": _find_rate(config) or int(row.get("sample_rate") or DEFAULT_RATE), "languages": langs or list(LANGS), "languages_known": bool(langs),
            "licence": tag, "licence_files": sorted(s["rfilename"] for s in files if re.fullmatch(r"(LICEN[CS]E|NOTICE)(\.(md|txt))?", s["rfilename"], re.I)),
            "gated": bool(x.get("gated")), "tried": j["tried"], "notes": j["notes"], "read_on": date.today().isoformat(),
            "runtime": rt.label, "runtime_id": rt.id, "contract": contract, "skip": skip, "only": only, "convert": j["convert"],
            **({"native": True, "runtime_version": rt.native_version} if row.get("native") else {}),
            "variants": rt.variants()}


def skipped(rt, names) -> list:
    """The repo's files a model of rt leaves out of its download. rt's [runtime.match] `weights` are in its order of
    preference, so the first kind the repo has is the one downloaded (transformers: its .safetensors, else its
    pytorch_model.bin, which PyTorch loads refusing anything but tensors); the runtime's `skip` patterns are left out,
    except those the chosen weights match, and so are the other kinds it has."""
    chosen = next((g for g in rt.spec.weights if any(fnmatch.fnmatch(n, g) for n in names)), None)
    if chosen is None:
        return list(rt.spec.skip)
    mine = [n for n in names if fnmatch.fnmatch(n, chosen)]
    out = [g for g in rt.spec.skip if not any(fnmatch.fnmatch(n, g) for n in mine)]
    return out + [g for g in rt.spec.weights if g != chosen and g not in out
                  and any(fnmatch.fnmatch(n, g) and not fnmatch.fnmatch(n, chosen) for n in names)]


def _listed_stems(row, revision, sizes, get):
    """For a listed separator, read its small configuration at the same revision as the weights."""
    from kakapo.runtime.manifest_rules import MOST_STEMS, STEM

    stems = row.get("stems")
    if path := row.get("stems_path"):
        filename = row.get("config_file", "")
        if (not re.fullmatch(r"[a-f0-9]{40}", revision) or filename not in row["files"]
                or not filename.endswith(".json") or not 0 < sizes.get(filename, 0) <= 2**20):
            raise HubError("This separation model needs a small versioned JSON configuration.")
        stems = get(f"{HF}/{urllib.parse.quote(row['repo'])}/resolve/{revision}/{urllib.parse.quote(filename)}")
        for key in path.split("."):
            stems = stems.get(key) if isinstance(stems, dict) else None
    if (not isinstance(stems, list) or not 1 <= len(stems) <= MOST_STEMS
            or not all(isinstance(s, str) and STEM.fullmatch(s) for s in stems) or len(set(stems)) != len(stems)):
        raise HubError("This separation model does not declare a valid list of output tracks.")
    return stems


def _inspect_listed(rt, fam, row, task, get, platform=None) -> dict:
    """inspect() for a model a runtime lists: its row (Runtime.builds: its family's, with its package's files) says
    what it is and which files make it; Hugging Face gives the repository's commit, the files' sizes, whether it is
    gated, and, for a package from another repository than its family's, that repository's licence tag."""
    contract = rt.rule(task).contract
    if contract not in WRITES and contract != "separate/1":
        raise HubError(f"The studio cannot write a model of {contract} from Hugging Face yet.")
    j = _listed(rt, fam, row, task, platform)
    if not j["runs"]:
        raise HubError(j["why"]["en"])
    x = get(f"{HF}/api/models/{urllib.parse.quote(row['repo'])}?blobs=true")
    sizes = {s.get("rfilename"): int(s.get("size") or 0) for s in x.get("siblings") or []}
    missing = [f for f in row["files"] if f not in sizes]
    if missing:
        raise HubError(f"{row['repo']} on Hugging Face no longer has {missing[0]}, which this model needs.")
    size = sum(sizes[f] for f in row["files"])
    stems = _listed_stems(row, x.get("sha") or "", sizes, get) if contract == "separate/1" else None
    langs = list(row.get("langs") or [])
    ours = [l for l in LANGS if l in langs]
    commercial = {"yes": "yes", "no": "no"}.get(row.get("commercial"), "conditional")
    licence, answers = str(row.get("licence") or ""), {"commercial_use": commercial, "outputs": {"yes": "unrestricted", "no": "non-commercial"}.get(commercial, "conditional")}
    if row.get("own_licence"):  # another repository's build: its own licence tag, as for any repository
        licence = _licence_tag(x)
        answers = licence_facts(licence)
    presets = presets_of(list(row.get("voices") or []), row, ours or langs or list(LANGS))
    return {"repo": row["repo"], "ref": row["ref"], "page": j["url"], "revision": x.get("sha") or "", "id": plugin_id(row["ref"]),
            "name": row.get("name") or fam, "presets": presets, "family": fam,
            "takes": {k: bool(row.get(k)) or (k == "voice" and bool(row.get("voices"))) or (k == "lang" and "language" in row.get("options", []))
                      for k in WRITES.get(contract, ())},
            **({"stems": stems} if stems else {}),
            "requires": [], "langs": {}, "voice_langs": dict(row.get("voice_langs", {})), "default_voice": row.get("default_voice", ""),
            "voices": list(row.get("voices") or []), "least_s": float(row.get("least_s") or 0), "most_s": float(row.get("most_s") or 30),
            "size_mb": max(1, round(size / 1e6)), "memory_gb": estimate_memory_gb(size),
            "sample_rate": None if stems else 48000 if contract in ("music/1", "sfx/1") else 16000 if contract == "transcribe/1"
                           else 44100 if contract == "convert_voice/1" else 24000,
            "languages": [] if stems else ours or langs or list(LANGS), "languages_known": bool(langs),
            "licence": licence, "licence_url": row.get("upstream") or j["url"], "licence_answers": answers,
            "licence_from": "repo" if row.get("own_licence") else "family",
            "licence_files": [], "gated": bool(row.get("gated") or x.get("gated")), "tried": j["tried"], "notes": j["notes"],
            "read_on": date.today().isoformat(), "runtime": rt.label, "runtime_id": rt.id, "contract": contract, "skip": [],
            "only": list(row["files"]), "path": row["path"] if "path" in row else row.get("folder") or "",
            "session": dict(row.get("session") or {}), "dur_s": "emulated" if row.get("length") == "emulated" else "native",
            "variants": rt.variants()}


def presets_of(voices, row, langs) -> list:
    """The model's own voices as a chapter's voices are given them ([op.voice] presets): [{id, label, gender, lang}],
    read from their names as the family names them (families.toml voice_langs, voice_genders: the name's first and
    second letters; voice_accents: the accent a language letter stands for), those of the plugin's languages only. A
    family whose names say nothing: every voice, its name as its label."""
    vl, vg, va = row.get("voice_langs") or {}, row.get("voice_genders") or {}, row.get("voice_accents") or {}
    out = []
    for v in voices:
        lang = vl.get(v[:1], "") if vl else ""
        if vl and lang not in langs:
            continue
        name = v.split("_", 1)[1] if "_" in v and vl else v
        label = name.replace("_", " ").title() + (f" ({va[v[:1]]})" if v[:1] in va else "")
        out.append({"id": v, "label": label, "gender": vg.get(v[1:2], "") if vg else "", "lang": lang})
    return out


# ----- the plugin folder -----

def _q(s) -> str:
    return json.dumps(str(s), ensure_ascii=False)


def _list(xs) -> str:
    return "[" + ", ".join(_q(x) for x in xs) + "]"


def _task_recipe(f: dict) -> str | None:
    """A dedicated task reusing an existing wire contract is only invoked by name."""
    if f["contract"] == "speak/1" and f["takes"].get("sings"):
        return "sing"
    return None


def manifest(f: dict) -> str:
    """The plugin.toml of a model inspect() described: data only ([model]); its runtime brings the code."""
    t, lic = f["takes"], f.get("licence_answers") or licence_facts(f["licence"])
    ref, page = f.get("ref") or f["repo"], f.get("page") or f"{HF}/{f['repo']}"
    hears, music, sfx = f["contract"] == "transcribe/1", f["contract"] == "music/1", f["contract"] == "sfx/1"
    clone, sings = t.get("clone"), t.get("lyrics")
    converts = f["contract"] == "convert_voice/1"
    if f["contract"] == "separate/1":
        what = "Separates a recording into tracks for " + ", ".join(f["stems"])
        what_zh = "将录音分离为独立音轨：" + "、".join(f["stems"])
    elif music and sings:
        what, what_zh = "Makes music from a description, singing the lyrics given", "根据描述生成音乐，并演唱给出的歌词"
    elif music:
        what, what_zh = "Makes music from a description, without singing", "根据描述生成不带演唱的音乐"
    elif sfx:
        what, what_zh = "Makes sound effects from a description", "根据描述生成音效"
    elif hears:
        what = "Transcribes speech" + (", with the time of each word" if t.get("words") else "")
        what_zh = "把语音转写成文字" + ("，并给出每个词的时间" if t.get("words") else "")
    elif converts:
        what = "Converts a " + ("singing " if t.get("sings") else "") + "performance into the voice of a clip, keeping its length"
        what_zh = "把" + ("演唱的" if t.get("sings") else "") + "表演转换成录音片段里的声音，长度不变"
    elif t.get("sings"):
        what, what_zh = "Sings the text it is given as lyrics, in a voice cloned from a clip", "用从录音片段克隆的声音，把给出的文字当作歌词演唱"
    else:
        what = "Speaks " + ("in a voice cloned from a clip" if clone else "in its own voices only")
        what_zh = ("用从录音片段克隆的声音" if clone else "只用它自带的声音") + "朗读"
    local = f.get("external")  # a folder of this computer, used in place (runtime/external.py): its path is never written here
    if local:
        about_en = f"{what}. Uses local files with {f['runtime']}."
        about_zh = f"{what_zh}。使用 {f['runtime']} 直接加载本地文件。"
    else:
        about_en = f"{what}. A model from Hugging Face ({ref}), run by {f['runtime']}." + ("" if f["tried"] else " Not tried with the studio.")
        about_zh = f"{what_zh}。来自 Hugging Face 的模型（{ref}），由 {f['runtime']} 运行。" + ("" if f["tried"] else "尚未在工作室里试过。")
    family = f.get("ref") and f.get("licence_from") != "repo"  # the licence is its family's, as the runtime's docs give it
    said = ("the model's own configuration" if local else "what its runtime's families file says of it (a licence summary, from the runtime's own docs)" if family
            else "what the repository says of itself")
    lines = [
        f"# {ref} {'on this computer' if local else 'from Hugging Face'}, added by the studio ({f['read_on']}): data only, run by the runtime",
        f"# {f['runtime_id']} ({f['runtime']}) as its family \"{f['family']}\"; model.json has what its worker runs it by.",
        f"# Written by a program from {said}; nobody checked the licence.",
        *([f"# What its family takes was read from the installed {f['runtime']} itself (its registry and signatures)."]
          if f.get("native") else []),
        "",
        "[plugin]",
        f"id = {_q(f['id'])}",
        f"name = {_q(f['name'])}",
        'version = "1.0.0"',
        "protocol = 1",
        f"homepage = {_q(page)}",
        'code_licence = "Apache-2.0"',
        "",
        "[about]",
        f"en = {_q(about_en)}",
        f"zh = {_q(about_zh)}",
        "",
        "[model]",
        f"runtime = {_q(f['runtime_id'])}",
        f"family = {_q(f['family'])}",
        *([f"convert = {_q(f['convert'])}               # its weights are published in another layout: converted at set-up"] if f.get("convert") else []),
        "",
        "[licence]",
        f"weights = {_q(f['licence'] or ('unknown' if local else 'not stated on the repository'))}",
        f"url = {_q(f.get('licence_url') or page)}",
        f"commercial_use = {_q(lic['commercial_use'])}",
        f"outputs = {_q(lic['outputs'])}",
        "verified = false                 # " + ("its family's licence, as the runtime's docs give it" if family else "the repository's own licence tag, read by a program"),
    ]
    if f["licence_files"]:
        lines.append(f"files = {_list(f['licence_files'])}")
    for name, backend, *platforms in f.get("variants") or [("mlx", "mlx")]:  # one per build of the runtime; its code is the runtime's
        lines += [
            "",
            "[[variant]]",
            f"name = {_q(name)}",
            f"backend = {_q(backend)}",
            *(f"platforms = {_list(x)}" for x in platforms),
            f"memory_gb = {f['memory_gb']}                   # a guess from the size of the weights",
            "measured = false",
            "[[variant.weights]]",
            'name = "main"',
            *(['source = "external"               # external folder: read, never written, moved or deleted'] if local else
              ['source = "huggingface"', f"repo = {_q(f['repo'])}"]),
        ]
        if f["revision"]:
            lines.append(f"revision = {_q(f['revision'])}")
        lines.append(f"size_mb = {f['size_mb']}")
        if f.get("skip"):
            lines.append(f"skip = {_list(f['skip'])}   # other copies of the weights, never downloaded")
        if f.get("only"):
            lines.append(f"only = {_list(f['only'])}   # this model's files; the repository holds others too")
        if f["gated"]:
            lines.append("gated = true")
    langs = f"languages = {_list(f['languages'])}" + ("" if f["languages_known"] else "          # the repository does not say; the studio's own two")
    if f["contract"] == "separate/1":
        lines += ["", "[[op]]", 'contract = "separate/1"', f"stems = {_list(f['stems'])}", "batch = 1"]
        return "\n".join(lines) + "\n"
    if music or sfx:
        least, most = f.get("least_s") or 0, f.get("most_s") or 30
        span = (f"{least:g} to {most:g} s; a length outside is moved inside" if least else f"up to {most:g} s; a longer piece is made {most:g} s long")
        sung = [x for x in f["languages"] if x in LANGS] or ["en"] if sings else ["en"]
        lines += ["", "[[op]]", f"contract = {_q(f['contract'])}",
                  f"languages = {_list(sung)}" + ("               # of the description and the lyrics" if sings else "               # of the description"),
                  f"sample_rate = {f['sample_rate']}", "batch = 1"]
        if music:
            dur = ('dur_s = "emulated"               # it takes no length: what it makes is cut or padded to the length asked'
                   if f.get("dur_s") == "emulated" else f'dur_s = "native"                 # {span}')
            lines += ["[op.controls]", 'lyrics = "native"                # it sings them' if sings else 'lyrics = "none"                  # it does not sing', dur]
        return "\n".join(lines) + "\n"
    if converts:
        lines += ["", "[[op]]", f"contract = {_q(f['contract'])}",
                  f"sample_rate = {f['sample_rate']}               # the worker writes this rate whatever the model makes",
                  "batch = 1", "[op.voice]", 'modes = ["clone"]                 # it converts to the voice of the item\'s clip',
                  "refs = {min = 1, max = 1}"]
        return "\n".join(lines) + "\n"
    if hears:
        lines += ["", "[[op]]", f"contract = {_q(f['contract'])}", *(["auto = false"] if local else []), langs, "batch = 1",
                  "untimed = true                   # times = false: the words only, segments [] and the flag \"untimed\"",
                  "own_text = true                  # text in every answer: the model's own"]
        return "\n".join(lines) + "\n"
    lines += [
        "",
        "[[op]]",
        f"contract = {_q(f['contract'])}",
        *(["auto = false"] if local or _task_recipe(f) else []),
        langs,
        f"sample_rate = {f['sample_rate']}               # the worker writes this rate whatever the model makes",
        "batch = 1",
        "[op.voice]",
    ]
    if clone:
        lines += ['modes = ["clone"]', f"refs = {{min = 1, max = 1, needs_text = {'true' if t['ref_text'] else 'false'}}}"]
    elif f.get("presets"):
        default = f["default_voice"] if f["default_voice"] in {x["id"] for x in f["presets"]} else f["presets"][0]["id"]
        lines += ['modes = ["preset"]             # its own voices: each voice of a chapter is given one of these',
                  f'default_preset = "{default}"', "presets = ["]
        lines += ["  {" + ", ".join(f'{k} = "{x[k]}"' for k in ("id", "label", "gender", "lang") if x[k]) + "}," for x in f["presets"]]
        lines += ["]"]
    else:
        lines += ['modes = ["preset"]             # its own voice, which it does not list: never a chapter\'s narrator']
    lines += ["[op.direction]", 'takes = "native"                 # another seed per take']
    if t["instruct"]:
        lines.append('style_text = "native"            # the words go to the model as its instruction')
    return "\n".join(lines) + "\n"


def readme(f: dict) -> str:
    if f.get("external"):
        return (f"# {f['name']}\n\nA model on this computer, added on {f['read_on']} and used where it is.\n\n"
                f"- Run by the runtime `{f['runtime_id']}` ({f['runtime']}) as its family `{f['family']}`.\n"
                "- Its files belong to you. Removing it from Kakapo leaves them as they are.\n")
    ref, page = f.get("ref") or f["repo"], f.get("page") or f"{HF}/{f['repo']}"
    return (f"# {f['name']}\n\n"
            f"[{ref}]({page}) from Hugging Face, added by Kakapo on {f['read_on']}.\n\n"
            f"- Data only: run by the runtime `{f['runtime_id']}` ({f['runtime']}) as its family `{f['family']}`, with that\n"
            f"  runtime's worker and environment. `model.json` is what the worker runs it by.\n"
            + (f"- The licence in `plugin.toml` ({f['licence'] or 'none'}) is its family's, as the runtime's own docs summarise it.\n"
               if f.get("ref") and f.get("licence_from") != "repo" else
               f"- The licence in `plugin.toml` is the repository's own licence tag (`{f['licence'] or 'none'}`), read by a program.\n")
            + "  Read the repository's page before you rely on it.\n"
            + (f"- Its weights are published in another layout: set-up converts them once, after the download, with the\n"
               f"  runtime's converter `{f['convert']}`.\n" if f.get("convert") else "")
            + ("" if f["tried"] else "- This family was not tried with the studio.\n")
            + "- Some families fetch a small helper model (a codec, a tokenizer) from Hugging Face the first time they\n"
              "  load; it goes into the studio's own model folder.\n")


def compile_lock(runtime_folder, family, requires, run=None) -> Path:
    """For a runtime's maintainer: locks/<family>.txt in a runtime's folder, for a family that needs more packages
    than the runtime's own lock: locks/<family>.in (the runtime's library at its version and the family's packages)
    compiled with uv, held to the runtime's locks/mlx.txt, as `kakapo plugins lock` does. Name it in the
    manifest's [runtime.locks]."""
    from kakapo import models
    from kakapo.runtime import manifest as mf
    from kakapo.runtime import plugins_cli
    from kakapo.runtime import setup as su

    folder = Path(runtime_folder)
    m = mf.load(folder)
    v = next(v for v in m.variants if v.backend == "mlx")
    table = tomllib.loads((folder / m.runtime.families).read_text(encoding="utf-8"))
    src, out = folder / "locks" / f"{family}.in", folder / "locks" / f"{family}.txt"
    src.write_text(f"mlx-audio=={table['version']}\n" + "".join(f"{r}\n" for r in requires), encoding="utf-8")
    # uv resolves for macOS 13 unless told otherwise, and MLX publishes wheels for 14 and later
    from dataclasses import replace

    fam = replace(v, lock=f"locks/{family}.txt")  # written there, held to the runtime's own lock
    cmd = ["/usr/bin/env", f"MACOSX_DEPLOYMENT_TARGET={MACOS}", *plugins_cli.lock_command(folder, fam, src, folder / v.lock, models.uv() or "uv")]
    try:
        (run or su.run_command)(cmd)
    except Exception as e:
        raise HubError(f"The extra packages this family needs ({packages(requires)}) could not be worked out: "
                       + (str(e).strip().splitlines() or ["uv failed"])[-1]) from None
    return out


def make(f: dict, folder) -> Path:
    """Write the folder of a model inspect() described: plugin.toml ([model]), model.json and a README. No code."""
    folder = Path(folder)
    if folder.exists() and any(folder.iterdir()):
        raise HubError(f"{folder} exists and is not empty.")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "plugin.toml").write_text(manifest(f), encoding="utf-8")
    keep = ("repo", "revision", "family", "contract", "takes", "langs", "voice_langs", "default_voice", "voices", "sample_rate", "runtime")
    facts = {k: f[k] for k in keep} | {k: f[k] for k in ("ref", "path", "session", "least_s", "most_s", "stems") if f.get(k)}
    (folder / "model.json").write_text(json.dumps(facts, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (folder / "README.md").write_text(readme(f), encoding="utf-8")
    if task := _task_recipe(f):
        # A local template only. The repository supplies neither executable code nor plan steps.
        (folder / "recipes").mkdir()
        shutil.copyfile(Path(__file__).parent / "tasks" / f"{task}.toml", folder / "recipes" / f"{task}.toml")
    return folder


def add(repo: str, workspace=None, get=None, replace=False, platform=None, task="speech"):
    """Add a Hugging Face repo as a model of a runtime here: inspect it, write its folder, and install that as
    `kakapo plugins add` does (the same checks and refusals). Returns (manifest, facts). Nothing is set up: that
    is the model's own step."""
    from kakapo import config
    from kakapo.runtime import plugins_cli
    from kakapo.runtime import registry as rg

    ws = Path(workspace).resolve() if workspace else config.workspace()
    reg = rg.load(workspace=ws, platform=platform)
    if existing := Catalogue(reg, task).bundled(repo):
        return existing.manifest, {"repo": repo_name(repo), "bundled": True, "notes": []}
    f = inspect(repo, get=get, platform=platform, task=task, registry=reg)
    tmp = ws / "work" / "tmp" / "hub" / f["id"]
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        make(f, tmp)
        m, _ = plugins_cli.install(tmp, ws, replace=replace)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return m, f
