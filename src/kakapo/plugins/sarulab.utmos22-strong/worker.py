"""score_quality/1 with UTMOS22 strong learner, loaded and run exactly as the studio's own call (speech_models) did it
before this worker became the only path.

The model is SpeechMOS v1.2.0's own code (torch.hub's copy of github.com/tarepan/SpeechMOS at that tag) with its
checkpoint, both in PyTorch's hub cache. The worker finds them there (or in the weights folder the host gives, laid out
as a hub cache) and loads them with torch.hub from that folder, so nothing is fetched: when either is missing the load
fails and says where it looked. Each clip is read as 16 kHz mono with librosa, as speech_models.Scorer reads it, and
scored alone on the device the studio's own call used (the shim's torch_device). Progress before and after each clip; a cancel lands there or
between two clips. Imports nothing of the studio's.
"""
import os
from pathlib import Path

from _vs_worker import Worker, WorkerError, torch_device

SR = 16000
CODE = "tarepan_SpeechMOS_v1.2.0"                # how torch.hub names "tarepan/SpeechMOS:v1.2.0" in its cache
CHECKPOINT = "utmos22_strong_step7459_v1.pt"     # what its hubconf fetches into <hub>/checkpoints
ENTRY = "utmos22_strong"
SHORTEST = 400  # samples at 16 kHz: wav2vec 2.0's feature encoder makes its first frame from 400


def hub_dirs(weights):
    """Where to look for the code and the checkpoint: the weights folder the host gives, then PyTorch's hub cache as
    torch.hub.get_dir() finds it (TORCH_HOME/hub; the studio sets TORCH_HOME to its models folder's torch/)."""
    torch_home = os.environ.get("TORCH_HOME") or os.path.join(os.environ.get("XDG_CACHE_HOME") or "~/.cache", "torch")
    out = []
    for d in ((weights or {}).get("main"), os.path.join(torch_home, "hub")):
        if d and str(Path(d).expanduser()) not in out:
            out.append(str(Path(d).expanduser()))
    return out


def find_hub(dirs):
    """The first folder that holds both the model's code and its checkpoint, or None."""
    for d in dirs:
        if (Path(d) / CODE / "hubconf.py").is_file() and (Path(d) / "checkpoints" / CHECKPOINT).is_file():
            return d
    return None


class UTMOS22(Worker):
    def load(self, weights, cache, tmp, options, progress):
        dirs = hub_dirs(weights)
        hub = find_hub(dirs)
        if hub is None:
            raise RuntimeError(f"UTMOS22's code ({CODE}) and checkpoint ({CHECKPOINT}) are not in {' or '.join(dirs)}; "
                               "set the quality model up under Models")
        dev = torch_device()  # the studio's PyTorch device (config.device), with the Apple GPU's missing ops on the CPU
        progress(0.1, "loading the quality model")
        self.score = self.build(hub, dev)
        return {"model": ENTRY, "code": CODE, "device": dev, "sample_rate": SR}

    def build(self, hub, dev):
        """The model as a function: 16 kHz mono float32 numpy -> its predicted MOS (speech_models.load_utmos gives the studio this)."""
        import torch

        torch.hub.set_dir(hub)  # where its hubconf finds the checkpoint (load_state_dict_from_url fetches only when it is missing)
        model = torch.hub.load(os.path.join(hub, CODE), ENTRY, source="local").eval()
        model = model.to(dev)

        def score(y):
            with torch.inference_mode():
                return float(model(torch.from_numpy(y)[None].to(dev), SR))

        return score

    def run_item(self, op, item, options, progress):
        import librosa

        ref = item.get("audio")
        if not isinstance(ref, str) or not ref:
            raise WorkerError("invalid", "The item has no audio.")
        src = self.path(ref)
        if not os.path.isfile(src):
            raise WorkerError("invalid", "The input audio file does not exist.")
        try:
            y = librosa.load(src, sr=SR, mono=True)[0]  # as speech_models.Scorer._load reads a clip
        except Exception as ex:
            raise WorkerError("invalid", "The input audio could not be read.", {"type": type(ex).__name__}) from None
        start, end = item.get("start") or 0.0, item.get("end")
        if start or end is not None:
            y = y[int(round(start * SR)):None if end is None else int(round(end * SR))]
        if len(y) < SHORTEST:
            raise WorkerError("invalid", "The recording is too short to score.", {"reason": "too_short", "dur": round(len(y) / SR, 4)})
        progress(0.1, "listening")  # raises Cancelled if the studio cancelled
        got = self.score(y)
        progress(1.0, "listened")
        return {"score": got, "flags": []}


if __name__ == "__main__":
    UTMOS22().serve()
