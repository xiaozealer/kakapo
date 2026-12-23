"""Run inside a plugin runtime's environment as `python -I -B native_probe.py`, with a JSON request on stdin: what the
installed library itself says it supports (runtime/native_discovery.py). It imports only the standard library and the
library's own lightweight tables (never Studio, never a model repository's code, never weights) and answers on stdout
with one JSON object:

    request   {"runtime": "mlx-audio" | "transformers", "package": "mlx-audio", "configs": {"<digest>": {<config.json>}}}
    answer    {"version": "0.6.10", "commit": "<sha>|null", "python": "3.13.x", "registry": "native|source",
               "families": {...}, "types": {"<digest>": "<model_type>|null"}, "ambiguous": [...]}
              or {"error": "<one sentence>"}

With nonempty configs, mlx-audio only resolves those configs and skips the library scan.
mlx-audio: its registry (mlx_audio/registry.py, written to be import-free) names the families of each kind and the
model_type a config resolves to (model_type_from_config); each family's Model.generate parameters and the modules its
files import at their top are read from its source with `ast`, so no model code runs. An older mlx-audio without that
registry is read from its folders and MODEL_REMAPPING the same way ("registry": "source").
transformers: its auto tables of which model_type loads as which kind of audio model (models/auto/modeling_auto.py),
read as literals from that file: importing it starts PyTorch."""
import ast
import importlib.metadata
import importlib.util
import json
import platform
import sys
from pathlib import Path

KINDS = ("tts", "stt")


def _commit(package):
    try:
        raw = importlib.metadata.distribution(package).read_text("direct_url.json")
        return (json.loads(raw or "{}").get("vcs_info") or {}).get("commit_id")
    except (importlib.metadata.PackageNotFoundError, ValueError):
        return None


def _have(module):
    if module in sys.stdlib_module_names:
        return True
    try:
        return importlib.util.find_spec(module) is not None  # a top-level name: located, not run
    except (ImportError, ValueError):
        return False


def _parse(path):
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return None


def _model_class(folder, kind):
    """(the class the family calls Model, the family it borrows Model from)."""
    name, other = "Model", None
    tree = _parse(folder / "__init__.py")
    for n in tree.body if tree else ():
        if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "Model" and isinstance(n.value, ast.Name):
            name = n.value.id
        if isinstance(n, ast.ImportFrom):
            for a in n.names:
                if (a.asname or a.name) != "Model":
                    continue
                parts = (n.module or "").split(".")
                if n.level == 0 and parts[:3] == ["mlx_audio", kind, "models"] and len(parts) > 3 and parts[3] != folder.name:
                    other = parts[3]
                else:
                    name = a.name
    return name, other


def _generate_params(folder, kind):
    """The parameters of the family's Model.generate (on the class, else on a class of the family it derives from)."""
    classes, alias = {}, {}
    for f in sorted(folder.rglob("*.py")):
        tree = _parse(f)
        for c in tree.body if tree else ():
            if isinstance(c, ast.ClassDef):
                classes.setdefault(c.name, c)
            if isinstance(c, ast.Assign) and isinstance(c.value, ast.Name):
                for t in c.targets:
                    if isinstance(t, ast.Name):
                        alias[t.id] = c.value.id
    cls, seen = _model_class(folder, kind)[0], set()
    while cls and cls not in seen:
        seen.add(cls)
        cls = cls if cls in classes else alias.get(cls, cls)
        c = classes.get(cls)
        if c is None:
            return None
        for fn in c.body:
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name == "generate":
                a = fn.args
                return [x.arg for x in a.posonlyargs + a.args + a.kwonlyargs if x.arg != "self"] + (["**"] if a.kwarg else [])
        cls = next((b.id for b in c.bases if isinstance(b, ast.Name) and b.id in classes), None)
    return None


def _top_imports(folder):
    got = set()
    for f in folder.rglob("*.py"):
        if f.name == "convert.py" or "test" in f.name:
            continue
        tree = _parse(f)
        for n in tree.body if tree else ():
            if isinstance(n, ast.Import):
                got |= {a.name.split(".")[0] for a in n.names}
            elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
                got.add(n.module.split(".")[0])
    return got


def _source_remapping(root, kind):
    tree = _parse(root / kind / "utils.py")
    for n in ast.walk(tree) if tree else ():
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "MODEL_REMAPPING" for t in n.targets):
            try:
                return {str(k).lower(): str(v).lower() for k, v in ast.literal_eval(n.value).items()}
            except (ValueError, SyntaxError):
                return {}
    return {}


def _mlx_audio(configs):
    spec = importlib.util.find_spec("mlx_audio")  # where the package is; its __init__ is not run
    if spec is None or not spec.submodule_search_locations:
        raise RuntimeError("mlx-audio is not installed in this environment")
    return read_mlx_audio(Path(list(spec.submodule_search_locations)[0]), configs)


def read_mlx_audio(root, configs=None, have=_have):
    """Shared reader for the live runtime and the offline catalog generator."""
    reg = None
    if (root / "registry.py").is_file():  # mlx-audio's own registry, import-free by design: loaded as the file it is
        loader = importlib.util.spec_from_file_location("_vs_mlx_audio_registry", root / "registry.py")
        reg = importlib.util.module_from_spec(loader)
        loader.loader.exec_module(reg)
    # An explicit Hub inspection already has a matching snapshot. Loading the registry is cheap.
    # Re-reading every model's source for each config would dominate the inspection time.
    families = {}
    for kind in (() if configs else KINDS):
        models = root / kind / "models"
        if reg is not None and hasattr(reg, "_families") and hasattr(reg, "_remapping"):
            names, remap = sorted(reg._families(kind)), dict(reg._remapping(kind))
        else:
            names = sorted(p.name for p in models.iterdir() if p.is_dir() and not p.name.startswith("__")) if models.is_dir() else []
            remap = _source_remapping(root, kind)
        rows = {}
        for name in names:
            folder = models / name
            other = _model_class(folder, kind)[1]
            params = None if other else _generate_params(folder, kind)
            rows[name] = {"borrows": other, "generate": params,
                          "missing": sorted(m for m in _top_imports(folder) if m != "mlx_audio" and not have(m))}
        families[kind] = {"families": rows, "remapping": remap}
    types = {}
    for key, cfg in (configs or {}).items():
        try:
            got = reg.model_type_from_config(dict(cfg)) if reg is not None and isinstance(cfg, dict) else None
            types[key] = got if isinstance(got, str) else None
        except Exception:
            types[key] = None
    ambiguous = sorted(getattr(reg, "_AMBIGUOUS_FAMILIES", ())) if reg is not None else []
    return {"families": families, "types": types, "ambiguous": ambiguous, "registry": "native" if reg else "source"}


TABLES = {"ctc": "MODEL_FOR_CTC_MAPPING_NAMES", "seq2seq": "MODEL_FOR_SPEECH_SEQ_2_SEQ_MAPPING_NAMES",
          "waveform": "MODEL_FOR_TEXT_TO_WAVEFORM_MAPPING_NAMES", "spectrogram": "MODEL_FOR_TEXT_TO_SPECTROGRAM_MAPPING_NAMES"}


def _auto_tables(source):
    """{kind: [model_type]} from modeling_auto.py's `NAME = OrderedDict([(model_type, class), ...])`, read as literals:
    importing it would start PyTorch (transformers 5 refuses it without), and none of it is needed to name the types."""
    tree = _parse(source)
    found = {}
    for n in tree.body if tree else ():
        if not (isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)):
            continue
        kind = next((k for k, v in TABLES.items() if v == n.targets[0].id), None)
        if kind and isinstance(n.value, ast.Call) and n.value.args:
            try:
                found[kind] = sorted({str(t[0]) for t in ast.literal_eval(n.value.args[0])})
            except (ValueError, SyntaxError, TypeError, IndexError):
                pass
    return found


def _transformers(configs):
    spec = importlib.util.find_spec("transformers")
    if spec is None or not spec.submodule_search_locations:
        raise RuntimeError("transformers is not installed in this environment")
    tables = _auto_tables(Path(list(spec.submodule_search_locations)[0]) / "models" / "auto" / "modeling_auto.py")
    if set(tables) != set(TABLES):
        raise RuntimeError("this transformers does not list its audio model tables where the studio reads them")
    return {"families": tables,
            "types": {k: cfg.get("model_type") if isinstance(cfg, dict) and isinstance(cfg.get("model_type"), str) else None
                      for k, cfg in (configs or {}).items()},
            "ambiguous": [], "registry": "source"}


READERS = {"mlx-audio": _mlx_audio, "transformers": _transformers}


def main():
    request = json.loads(sys.stdin.read() or "{}")
    runtime, package = request.get("runtime"), request.get("package")
    answer = {"python": platform.python_version()}
    try:
        answer["version"] = importlib.metadata.version(package)
        answer["commit"] = _commit(package)
        answer.update(READERS[runtime](request.get("configs") or {}))
    except Exception as exc:  # the library's own failure, reported as data
        answer = {"error": f"{type(exc).__name__}: {str(exc)[:200]}", "python": answer["python"]}
    print(json.dumps(answer))


if __name__ == "__main__":
    main()
