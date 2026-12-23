"""Kimberley Jensen's vocal Mel-Band RoFormer through audio-separator, as this plugin's worker runs it (moved here from
kakapo/pipeline/separate.py, which keeps what the studio does around the model: cutting the audio and keeping the
voice at 32 kHz mono).

audio-separator's MDXC settings: segment size 256, overlap 2, `batch` chunks at once. With the mlx backend the network
between the STFT and the inverse STFT runs in MLX (roformer_mlx.py; on an 8 s stereo chunk 128 dB below PyTorch's on the
CPU, in 0.50 s against 2.25 s); PyTorch when mlx is not installed in this environment, and with the cuda variant.
"""
import os

MODEL = "vocals_mel_band_roformer.ckpt"  # the file audio-separator knows the model by (the studio's models.SEPARATOR_MODEL)


def load_separator(model_dir, tmp, batch=4, backend="mlx", model=MODEL):
    """The vocal RoFormer (vocals stem) from `model_dir`/`model`, writing its outputs to `tmp`, with its network in MLX
    when the backend is mlx and mlx is installed. Returns (the separator, the backend it runs on)."""
    from audio_separator.separator import Separator

    sep = Separator(model_file_dir=str(model_dir), output_dir=tmp, output_format="WAV", output_single_stem="Vocals",
                    mdxc_params={"segment_size": 256, "overlap": 2, "batch_size": batch, "override_model_segment_size": False, "pitch_shift": 0})
    sep.load_model(model)
    if backend == "mlx":
        try:
            from roformer_mlx import install

            install(sep.model_instance.model_run)
        except ImportError:
            print("mlx is not installed in this environment: separating with PyTorch", flush=True)
            backend = "pytorch"
    print(f"{model} runs on {backend}", flush=True)
    return sep, backend


def vocals(sep, raw, tmp):
    """Separate one 44.1 kHz file; returns the path of its vocals stem."""
    outs = sep.separate(raw)
    return outs[0] if os.path.isabs(outs[0]) else os.path.join(tmp, outs[0])
