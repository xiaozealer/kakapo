"""The Paraformer plugin's MLX SAN-M encoder (plugins/funasr.paraformer-zh/paraformer_mlx.py, loaded by path as its
worker loads it) against FunASR's on a small random network (with padding). The full-size checks against the real
weights are summarised in docs/VERIFIED.md."""
import importlib.util
import sys
import unittest
from pathlib import Path

from kakapo.mlx_models import mlx_missing

HAVE_MLX = not mlx_missing()
HAVE_FUNASR = importlib.util.find_spec("funasr") is not None and importlib.util.find_spec("torch") is not None
PLUGIN = Path(__file__).resolve().parent.parent / "src" / "kakapo" / "plugins" / "funasr.paraformer-zh"


def paraformer_mlx():
    sys.path.insert(0, str(PLUGIN))
    try:
        spec = importlib.util.spec_from_file_location("vs_test_paraformer_mlx", PLUGIN / "paraformer_mlx.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.path.remove(str(PLUGIN))


class Core(unittest.TestCase):
    def test_the_studio_keeps_no_copy_of_the_recognition_models(self):
        for gone in ("paraformer", "utmos", "ssl"):
            self.assertIsNone(importlib.util.find_spec(f"kakapo.mlx_models.{gone}"), gone)


@unittest.skipUnless(HAVE_MLX and HAVE_FUNASR, "needs mlx, torch and funasr")
class SanmEncoder(unittest.TestCase):
    def check(self, in_size):
        import numpy as np
        import torch
        from funasr.models.sanm.encoder import SANMEncoder

        pm = paraformer_mlx()
        torch.manual_seed(0)
        enc = SANMEncoder(input_size=in_size, output_size=32, attention_heads=4, linear_units=64, num_blocks=3,
                          input_layer="pe", kernel_size=5, sanm_shfit=0).eval()
        x = torch.randn(2, 23, in_size)
        lens = torch.tensor([23, 15])
        with torch.no_grad():
            ref = enc(x, lens)[0].numpy()
        out = pm.SANMEncoderMLX(enc)(x.numpy(), lens.numpy())
        self.assertLess(np.abs(out - ref)[0].max(), 1e-4)
        self.assertLess(np.abs(out - ref)[1, :15].max(), 1e-4)  # padded frames are not compared
        pm.install_encoder(enc)
        again = enc(x, lens)[0].numpy()
        self.assertLess(np.abs(again - ref)[1, :15].max(), 1e-4)

    def test_matches_funasr_paraformer_shape(self):  # first layer changes the width (no residual around its attention)
        self.check(in_size=40)

    def test_matches_funasr_punc_shape(self):  # every layer keeps the width
        self.check(in_size=32)


if __name__ == "__main__":
    unittest.main()
