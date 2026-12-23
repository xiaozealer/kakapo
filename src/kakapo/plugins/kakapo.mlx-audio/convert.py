"""The mlx-audio runtime's converter ([runtime] convert): a family's original repository, published in a layout
mlx-audio does not load (PyTorch's .pth and .pt, ONNX), made into one it does, once, at set-up (runtime/setup.py),
in the model's own environment, after its weights were downloaded and before it is ready.

    python convert.py <converter> <the model's weights folder>

Each converter (families.toml [<kind>.<family>.convert] `converter`) reads the repository's files in the folder and
uses mlx-audio's own code for it: the family's converter where mlx-audio ships one (Chatterbox, Kitten TTS), else the
layout its sanitize() already maps, written as the safetensors its loader reads (Kokoro, VoxCPM2's audio VAE). What
it writes goes to a folder of its own inside the weights folder first; only once it is all there does it replace the
files of the same names, and the files it was converted from are removed, so the folder holds what mlx-audio loads.

A pickle (.pth, .pt) is read as tensors only: weights_only=True, and TORCH_FORCE_WEIGHTS_ONLY_LOAD for any PyTorch
call that does not say. Nothing is fetched: the converters run with Hugging Face offline, on the folder's files.
When it cannot convert, its last line is one sentence saying why, it exits with 1, and the folder is as it was.
"""
import os
import sys

# before anything imports PyTorch or Hugging Face's hub
os.environ["TORCH_FORCE_WEIGHTS_ONLY_LOAD"] = "1"
os.environ["HF_HUB_OFFLINE"] = "1"

import json  # noqa: E402
import shutil  # noqa: E402
from pathlib import Path  # noqa: E402

STAGE = ".vs-convert"  # inside the weights folder: what a converter writes, until it is all there


class Refused(Exception):
    """The folder is not what the converter reads; the message is the sentence that says so."""


def _load(path):
    import torch

    return torch.load(str(path), map_location="cpu", weights_only=True)


def kokoro_torch(folder: Path, out: Path) -> list:
    """Kokoro's .pth, a dict of its five parts' state dicts (bert, bert_encoder, predictor, text_encoder, decoder; each
    name perhaps under DataParallel's "module."), flattened to <part>.<name>, which kokoro.py's sanitize maps as it
    maps prince-canuma/Kokoro-82M's safetensors; and each voice, voices/<name>.pt, as the voices/<name>.safetensors
    (one tensor, "voice") its pipeline reads."""
    from safetensors.torch import save_file

    pth = sorted(folder.glob("*.pth"))
    if len(pth) != 1:
        raise Refused(f"Kokoro's weights should be one .pth file, and the folder has {len(pth)}.")
    flat = {}
    for part, state in _load(pth[0]).items():
        if not isinstance(state, dict):
            raise Refused(f"{pth[0].name} is not Kokoro's: its {part!r} is not a set of tensors.")
        for name, t in state.items():
            flat[f"{part}.{name.removeprefix('module.')}"] = t.contiguous()
    save_file(flat, str(out / f"{pth[0].stem}.safetensors"))
    voices = sorted((folder / "voices").glob("*.pt"))
    (out / "voices").mkdir()
    for v in voices:
        save_file({"voice": _load(v).contiguous()}, str(out / "voices" / f"{v.stem}.safetensors"))
    return [pth[0], *voices]


def chatterbox_torch(folder: Path, out: Path) -> list:
    """Chatterbox's three parts (ve, t3_cfg, s3gen: PyTorch's names, in safetensors), by mlx-audio's own
    chatterbox/scripts/convert.py, whose download is the folder itself: model.safetensors, config.json and
    tokenizer.json, as mlx-community/Chatterbox-TTS-fp16 is. Its parts must leave the folder, where mlx-audio would
    read every .safetensors as the model's."""
    from mlx_audio.tts.models.chatterbox.scripts import convert as cb

    parts = [folder / f"{p}.safetensors" for p in ("ve", "t3_cfg", "s3gen")]
    missing = [p.name for p in parts if not p.is_file()]
    if missing:
        raise Refused(f"Chatterbox's {missing[0]} is not in the folder.")
    cb.download_chatterbox_weights = lambda repo_id, cache_dir, variant: folder  # already downloaded
    cb.convert_all(repo_id="", output_dir=out, variant="english", cache_dir=out / ".cache")
    shutil.rmtree(out / ".cache", ignore_errors=True)
    return parts


def voxcpm2_torch(folder: Path, out: Path) -> list:
    """VoxCPM2's audio VAE, audiovae.pth, as safetensors of its names under "audio_vae.": mlx-audio reads every
    .safetensors of the folder as the model's, and voxcpm2.py's sanitize maps those as it maps the .pth when it reads
    one itself (with PyTorch, not tensors-only). Its tokenizer as mlx-community's copy has it: the class transformers
    knows (LlamaTokenizer), not the repository's own code, whose one change (Chinese words split into characters)
    mlx-audio makes itself."""
    from safetensors.torch import save_file

    pth = folder / "audiovae.pth"
    if not pth.is_file():
        raise Refused("VoxCPM2's audiovae.pth is not in the folder.")
    state = _load(pth)
    if isinstance(state, dict) and isinstance(state.get("state_dict"), dict):
        state = state["state_dict"]
    vae = {f"audio_vae.{k.removeprefix('module.')}": v.contiguous() for k, v in state.items() if hasattr(v, "contiguous")}
    if not vae:
        raise Refused("audiovae.pth holds no tensors.")
    save_file(vae, str(out / "audio_vae.safetensors"))
    tok = folder / "tokenizer_config.json"
    if tok.is_file():
        cfg = json.loads(tok.read_text(encoding="utf-8"))
        cfg.pop("auto_map", None)
        cfg["tokenizer_class"] = "LlamaTokenizer"
        (out / tok.name).write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return [pth]


def kitten_onnx(folder: Path, out: Path) -> list:
    """Kitten TTS 0.8's ONNX graph (the file its config.json names) by mlx-audio's own kitten_tts/convert.py, whose
    download is the folder itself: model.safetensors, config.json and voices.npz, as mlx-community's kitten-tts-*-0.8
    are."""
    from mlx_audio.tts.models.kitten_tts import convert as kc

    config = json.loads((folder / "config.json").read_text(encoding="utf-8"))
    graph = folder / str(config.get("model_file") or "")
    if not config.get("model_file") or not graph.is_file():
        raise Refused("Kitten TTS's ONNX file, which its config.json names, is not in the folder.")
    kc._load_onnx = lambda repo_id, token, revision: (graph, config)  # already downloaded
    kc.convert(str(folder), str(out))
    return [graph]


CONVERTERS = {"kokoro-torch": kokoro_torch, "chatterbox-torch": chatterbox_torch, "voxcpm2-torch": voxcpm2_torch,
              "kitten-onnx": kitten_onnx}


def convert(name: str, folder) -> list:
    """Convert the weights folder with the converter `name`: what it wrote replaces the files of the same names, and the
    files it was converted from go. Returns the files written (relative to the folder). Raises Refused, ImportError or
    the converter's own error; the folder is then as it was."""
    folder = Path(folder)
    if name not in CONVERTERS:
        raise Refused(f"mlx-audio's runtime has no converter named {name!r}.")
    if not folder.is_dir():
        raise Refused(f"The weights folder {folder} is not there.")
    stage = folder / STAGE
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir()
    try:
        sources = CONVERTERS[name](folder, stage)
        written = sorted(p.relative_to(stage) for p in stage.rglob("*") if p.is_file())
        if not written:
            raise Refused("The converter wrote nothing.")
        for rel in written:
            (folder / rel).parent.mkdir(parents=True, exist_ok=True)
            os.replace(stage / rel, folder / rel)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    for src in sources:  # what it was converted from, unless what it wrote took its place
        if Path(src).relative_to(folder) not in written:
            Path(src).unlink(missing_ok=True)
    return [str(x) for x in written]


def main(argv) -> int:
    if len(argv) != 2:
        print("Give a converter and a weights folder: convert.py <converter> <folder>.")
        return 2
    try:
        written = convert(argv[0], argv[1])
    except Refused as e:
        print(str(e))
        return 1
    except ImportError as e:
        print(f"Converting needs {e.name or e}, which this model's environment does not have.")
        return 1
    except Exception as e:  # noqa: BLE001 - whatever stopped mlx-audio's converter, said in one line
        why = " ".join(str(e).split())[:200]
        print(f"mlx-audio's converter stopped: {type(e).__name__}" + (f" {why}" if why else "") + ".")
        return 1
    print(f"converted: {len(written)} files written")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
