"""Run inside a runtime's environment as `python -I runtime_probe.py`, with a JSON request on stdin. It imports only the
standard library and the environment's own packages (never Studio, never a model repository's code) and answers on
stdout with one JSON object:

    request   {"runtime": "mlx-lm", "package": "mlx-lm", "module": "mlx_lm", "requires": ["xgrammar"],
               "configs": {"<id>": {<config.json>}}}
    answer    {"version": "...", "commit": "<sha>|null", "python": "3.13.x", "imports": {"xgrammar": true},
               "packages": [["mlx", "0.33.0"], ...], "models": {"<id>": {"architecture": bool, "quantization": bool|null,
               "reason": "..."}}}

Only a model's configuration is read: no weights are loaded. A config naming its own code (model_file, auto_map) is
refused before the library sees it."""
import importlib
import importlib.metadata
import json
import platform
import re
import sys


def _commit(package):
    try:
        raw = importlib.metadata.distribution(package).read_text("direct_url.json")
        return (json.loads(raw or "{}").get("vcs_info") or {}).get("commit_id")
    except (importlib.metadata.PackageNotFoundError, ValueError):
        return None


def _architecture(runtime, cfg):
    if not isinstance(cfg, dict) or cfg.get("model_file") or cfg.get("auto_map") or not isinstance(cfg.get("model_type"), str):
        return False, "The configuration names custom code or no model type."
    try:
        if runtime == "mlx-lm":
            from mlx_lm import utils
            utils._get_classes(dict(cfg))
        elif runtime == "mlx-vlm":
            from mlx_vlm.utils import get_model_and_args
            get_model_and_args(dict(cfg), trust_remote_code=False)
        elif runtime == "transformers":
            from transformers.models.auto.configuration_auto import CONFIG_MAPPING_NAMES
            if cfg["model_type"] not in CONFIG_MAPPING_NAMES:
                raise ValueError("unknown model type")
        else:
            return None, "This runtime does not check architectures."
    except Exception as exc:  # the library's own refusal, reported as data
        return False, f"{type(exc).__name__}: {str(exc)[:200]}"
    return True, ""


def _quantization(cfg):
    q = cfg.get("quantization") if isinstance(cfg, dict) else None
    if not isinstance(q, dict):
        return None, ""
    # The config comes from a downloaded checkpoint: check the values before they size anything.
    group, bits, mode = q.get("group_size", 64), q.get("bits", 4), q.get("mode", "affine")
    shown = f"group_size={str(group)[:20]}, bits={str(bits)[:20]}, mode={str(mode)[:20]}"
    if not (_small_int(group, MAX_GROUP) and _small_int(bits, MAX_BITS)
            and isinstance(mode, str) and re.fullmatch(r"[a-z0-9_]{1,16}", mode)):
        return False, f"Quantization ({shown}) is outside what any runtime supports."
    try:
        import mlx.core as mx

        weights = mx.zeros((8, group * 4), dtype=mx.float32)  # at most 8 x 4 x MAX_GROUP floats
        mx.eval(*mx.quantize(weights, group_size=group, bits=bits, mode=mode))
    except Exception as exc:
        return False, f"Quantization ({shown}) is not supported here: {str(exc)[:160]}"
    return True, ""


MAX_GROUP, MAX_BITS = 1024, 16


def _small_int(value, limit):
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= limit


def main():
    request = json.loads(sys.stdin.read() or "{}")
    package, module = request["package"], request["module"]
    answer = {"python": platform.python_version(), "imports": {}, "models": {}}
    try:
        importlib.import_module(module)
        answer["version"] = importlib.metadata.version(package)
    except Exception as exc:
        answer["error"] = f"{package} does not import: {type(exc).__name__}: {str(exc)[:200]}"
        print(json.dumps(answer))
        return
    answer["commit"] = _commit(package)
    for name in request.get("requires", ()):
        try:
            importlib.import_module(name.replace("-", "_"))
            answer["imports"][name] = True
        except Exception:
            answer["imports"][name] = False
    answer["packages"] = sorted({(d.metadata["Name"], d.version) for d in importlib.metadata.distributions()
                                 if d.metadata["Name"]}, key=lambda p: p[0].lower())
    for key, cfg in (request.get("configs") or {}).items():
        ok, why = _architecture(request["runtime"], cfg)
        quant, qwhy = _quantization(cfg) if ok else (None, "")
        answer["models"][key] = {"architecture": ok, "quantization": quant, "reason": why or qwhy}
    print(json.dumps(answer))


if __name__ == "__main__":
    main()
