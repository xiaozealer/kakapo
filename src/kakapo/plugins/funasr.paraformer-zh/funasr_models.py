"""FunASR's Paraformer-zh and CAM++ loaded as the studio loads them, for this plugin's worker, which imports nothing of the
studio's. Each piece below began as the studio's own code (named where it was, in the studio's direct path, which is
gone: this worker is now the only place these models run).

Where the networks run (as the studio's mlx_models funasr_device and install_funasr chose, config.pipeline_backend and device):
with the MLX backend of the audiobook steps (KAKAPO_PIPELINE_BACKEND, default mlx on a Mac) the Paraformer network
runs in MLX (paraformer_mlx.py) and FunASR's own PyTorch parts on the CPU, where they are faster than on the Apple GPU
with the same texts; otherwise everything stays in PyTorch on KAKAPO_DEVICE, else the Apple GPU, CUDA or the CPU.

CAM++ uses the PyTorch model supplied by FunASR on both backends.
"""
import os
import sys

SR = 16000


def mlx_missing():
    """'' when MLX can run in this environment, else the reason it cannot (mlx_models.mlx_missing)."""
    if sys.platform != "darwin":
        return "MLX runs on Apple silicon only"
    try:
        import mlx.core  # noqa: F401
    except ImportError:
        return "the package mlx is not installed in this environment"
    return ""


def pipeline_backend(variant):
    """mlx | pytorch: KAKAPO_PIPELINE_BACKEND, else mlx for the mlx variant (config.pipeline_backend)."""
    b = (os.environ.get("KAKAPO_PIPELINE_BACKEND") or ("mlx" if variant == "mlx" else "pytorch")).lower()
    if b not in ("mlx", "pytorch"):
        raise ValueError(f"KAKAPO_PIPELINE_BACKEND must be mlx or pytorch, not {b!r}")
    return b


def torch_device():
    """KAKAPO_DEVICE, else the Apple GPU, else CUDA, else the CPU (config.device)."""
    forced = os.environ.get("KAKAPO_DEVICE")
    if forced:
        return forced
    import torch

    if torch.backends.mps.is_available():
        return "mps"
    return "cuda" if torch.cuda.is_available() else "cpu"


def use_mlx(variant):
    """Whether the networks are switched to MLX (install_funasr's test); says why not when MLX was wanted."""
    if pipeline_backend(variant) != "mlx":
        return False
    why = mlx_missing()
    if why:
        print(f"MLX not available ({why}); FunASR runs in PyTorch", file=sys.stderr, flush=True)
        return False
    return True


def device(mlx):
    """FunASR's PyTorch parts: the CPU when the networks run in MLX (mlx_models.funasr_device), else torch_device()."""
    return "cpu" if mlx else torch_device()


_patched = []


def patch_paraformer_for_mps():
    """Paraformer sums per-frame weights in float64, which the Apple GPU does not support: do that one small sum on the
    CPU (as the studio's own call did)."""
    if _patched:
        return
    from funasr.models.paraformer import cif_predictor as cif

    orig = cif.cif_wo_hidden_v1

    def safe(alphas, threshold, return_fire_idxs=False):
        if alphas.device.type != "mps":
            return orig(alphas, threshold, return_fire_idxs)
        out = orig(alphas.cpu(), threshold, return_fire_idxs)
        return tuple(o.to(alphas.device) for o in out) if return_fire_idxs else out.to(alphas.device)

    cif.cif_wo_hidden_v1 = safe
    _patched.append(True)


def paraformer(dev, mlx):
    """FunASR's AutoModel "paraformer-zh" (as the studio's Scorer.asr loaded it), its encoder and decoder in MLX when `mlx`."""
    from funasr import AutoModel

    patch_paraformer_for_mps()
    model = AutoModel(model="paraformer-zh", device=dev, hub="hf", disable_update=True, disable_pbar=True)
    if mlx and type(model.model).__name__ == "Paraformer" and type(model.model.decoder).__name__ == "ParaformerSANMDecoder":
        import paraformer_mlx

        paraformer_mlx.install(model.model)
    return model


def campplus(dev, mlx):
    """CAM++ (as the studio's Scorer.campp loaded it): a function from fbank windows [n, 150, 80] (a torch tensor on `dev`) to their
    embeddings [n, 192], and where it runs ("mlx" or "pytorch")."""
    from funasr import AutoModel

    spk = AutoModel(model="cam++", device=dev, hub="hf", disable_update=True, disable_pbar=True)
    return spk.model.to(dev).eval(), "pytorch"


def pieces(n, energy_at, most, sr=SR):
    """Cut n samples into pieces of at most `most` seconds, each cut at the quietest 50 ms within 3 s of an even cut
    (as the studio's asr.pieces did). energy_at(lo, hi) -> the 50 ms energies of samples lo..hi. Returns [(start, end)] samples."""
    k = max(1, int(-(-n // int(most * sr))))
    cuts = []
    for j in range(1, k):
        c = n * j // k
        lo, hi = max(0, c - 3 * sr), min(n, c + 3 * sr)
        e = energy_at(lo, hi)
        cuts.append(lo + int(min(range(len(e)), key=e.__getitem__)) if len(e) else c)
    return list(zip([0] + cuts, cuts + [n]))


# ----- voiceprints (speech_models.Scorer.emb; pipeline/transcribe.py for parts of one recording)

WIN, HOP = 150, 75  # fbank frames of 10 ms: 1.5 s windows, 0.75 s apart
FRAME, SHIFT = 400, 160  # one fbank frame: 25 ms, every 10 ms (Kaldi's, snip_edges)


def read_16k(path):
    """Mono float32 at 16 kHz as Scorer._load reads it (librosa)."""
    import librosa

    return librosa.load(path, sr=SR, mono=True)[0]


def fbank(y, dev):
    """80 Kaldi filterbanks per 10 ms of the whole recording (computed once per recording, as pipeline/transcribe.py did)."""
    import torch
    import torchaudio

    with torch.inference_mode():
        return torchaudio.compliance.kaldi.fbank(torch.from_numpy(y).to(dev)[None], num_mel_bins=80)


def frames(n):
    """How many fbank frames n samples give."""
    return 0 if n < FRAME else 1 + (n - FRAME) // SHIFT


def span(n_frames, start, end):
    """The frames [a, b) of a part from start to end seconds (end None: to the recording's end), as pipeline/transcribe.py
    picked a sentence's frames out of the whole recording's."""
    a = max(0, int(float(start or 0.0) * 100))
    b = n_frames if end is None else min(int(float(end) * 100), n_frames)
    return a, b


def embed(net, f):
    """One unit-length voiceprint of frames f [T, 80]: the mean of CAM++ over 1.5 s windows (0.75 s apart), each window's
    mean taken off as FunASR does; a part shorter than one window is repeated to fill it (Scorer.emb)."""
    import numpy as np
    import torch

    with torch.inference_mode():
        if len(f) < WIN:
            f = f.repeat((WIN + len(f) - 1) // len(f), 1)[:WIN]
        w = torch.stack([f[s:s + WIN] for s in range(0, len(f) - WIN + 1, HOP)])
        v = net(w - w.mean(1, keepdim=True)).mean(0).cpu().numpy()
    return v / (np.linalg.norm(v) + 1e-9)
