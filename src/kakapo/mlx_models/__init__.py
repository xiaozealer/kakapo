"""Whether MLX can run here, and where the audiobook steps' own PyTorch work runs. The MLX versions of the bank-building
models are in their plugins' folders, each checked against its PyTorch original (docs/VERIFIED.md has the numbers), and
run only in that plugin's worker: Paraformer-zh's networks and the CAM++ switch in plugins/funasr.paraformer-zh/
paraformer_mlx.py, the vocal Mel-Band RoFormer in plugins/kimberleyjensen.mel-band-roformer/roformer_mlx.py.
"""


def mlx_missing():
    """'' when MLX can run in this environment, else the reason it cannot."""
    import sys

    if sys.platform != "darwin":
        return "MLX runs on Apple silicon only"
    try:
        import mlx.core  # noqa: F401
    except ImportError:
        return "the package mlx is not installed in this environment"
    return ""


def funasr_device(default=None):
    """The device of `kakapo ingest`'s own PyTorch work (each sentence's pitch, pipeline/transcribe.py): with the
    MLX backend the CPU, where FunASR's PyTorch parts ran beside its MLX networks before they moved into the recognition
    plugin's worker (the pitch is the number it was); without it `default`, or config.device()."""
    from kakapo import config

    if config.pipeline_backend() == "mlx" and not mlx_missing():
        return "cpu"
    return default or config.device()
