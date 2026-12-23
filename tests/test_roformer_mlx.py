"""The MLX RoFormer port (the music-removal plugin's roformer_mlx.py) against audio-separator's PyTorch networks, on small random BS-RoFormer
and Mel-Band RoFormer models (stereo; the Mel-Band one with overlapping bands, so the gather, scatter-add and averaging
are checked). Needs audio-separator, torch and mlx: the music-removal environment. The full-size checks on real audio are
in docs/VERIFIED.md."""
import importlib.util
import sys
import unittest
from pathlib import Path

from kakapo.mlx_models import mlx_missing

PLUGIN = Path(__file__).resolve().parents[1] / "src" / "kakapo" / "plugins" / "kimberleyjensen.mel-band-roformer"

HAVE = (importlib.util.find_spec("audio_separator") is not None and importlib.util.find_spec("torch") is not None
        and not mlx_missing())


@unittest.skipUnless(HAVE, "needs audio-separator, torch and mlx (the music-removal environment)")
class RoformerParity(unittest.TestCase):
    def check(self, model):
        import torch

        if str(PLUGIN) not in sys.path:
            sys.path.insert(0, str(PLUGIN))
        from roformer_mlx import install

        torch.manual_seed(0)
        model = model.float().eval()
        x = torch.randn(1, 2, 44100 // 2) * 0.1
        with torch.no_grad():
            ref = model(x)
            install(model)
            out = model(x)
        n = min(ref.shape[-1], out.shape[-1])
        err = ((ref[..., :n] - out[..., :n]) ** 2).mean() / (ref[..., :n] ** 2).mean()
        self.assertEqual(ref.shape, out.shape)
        self.assertLess(float(err), 1e-8)  # 80 dB below the output

    def test_mel_band(self):
        from audio_separator.separator.uvr_lib_v5.roformer.mel_band_roformer import MelBandRoformer

        self.check(MelBandRoformer(dim=32, depth=2, stereo=True, num_bands=8, dim_head=16, heads=2, time_transformer_depth=1,
                                   freq_transformer_depth=1, attn_dropout=0, ff_dropout=0, mask_estimator_depth=2,
                                   stft_hop_length=441, flash_attn=False))

    def test_bs(self):
        from audio_separator.separator.uvr_lib_v5.roformer.bs_roformer import BSRoformer

        bands = (2,) * 24 + (4,) * 12 + (12,) * 8 + (24,) * 8 + (48,) * 8 + (128, 129)
        self.check(BSRoformer(dim=32, depth=2, stereo=True, freqs_per_bands=bands, dim_head=16, heads=2, time_transformer_depth=1,
                              freq_transformer_depth=1, attn_dropout=0, ff_dropout=0, mask_estimator_depth=2, stft_hop_length=441,
                              flash_attn=False))


if __name__ == "__main__":
    unittest.main()
