"""MERaLiON-SER-v1 (A*STAR's speech emotion model: a Whisper-medium encoder with an ECAPA-TDNN head; Chinese, English,
Malay, Tamil and more; MERaLiON Public Licence, MIT terms with attribution), as this plugin's worker runs it. Moved here
from kakapo/emotion.py, which keeps what the studio reads of the scores (its labels and its model name).

The model's code ships with its weights (Hugging Face remote code). It is loaded from the downloaded snapshot as it is,
with two changes that need no network and no extra packages: its weights are already merged, so the LoRA library it
imports (peft, with omegaconf) is not needed and stands in empty while its module loads; and the Whisper-medium shape it
reads from openai/whisper-medium is given here, so that repo is not fetched. The Whisper decoder in its weights is never
used and is dropped after loading.
"""
import contextlib
import importlib.util
import os
import sys
import types

REPO = "MERaLiON/MERaLiON-SER-v1"
NAME = "meralion-ser-v1"  # the studio saves it with each clip's scores (emotion.NAME)
LABELS = ["neutral", "happy", "sad", "angry", "fearful", "disgusted", "surprised"]  # the model's own order (config id2label)
SR = 16000
# openai/whisper-medium's config.json (its architecture: the weights come from MERaLiON's checkpoint)
WHISPER_MEDIUM = dict(d_model=1024, encoder_layers=24, encoder_attention_heads=16, encoder_ffn_dim=4096, decoder_layers=24,
                      decoder_attention_heads=16, decoder_ffn_dim=4096, num_mel_bins=80, vocab_size=51865, max_source_positions=1500,
                      max_target_positions=448, pad_token_id=50257, bos_token_id=50257, eos_token_id=50257, decoder_start_token_id=50258)


@contextlib.contextmanager
def _without(*names):
    """Empty stand-ins for modules that are imported but not used, only while the model's module loads."""
    saved = {n: sys.modules.get(n) for n in names}
    for n in names:
        m = types.ModuleType(n)
        m.get_peft_model = m.LoraConfig = m.DictConfig = None
        sys.modules[n] = m
    try:
        yield
    finally:
        for n, m in saved.items():
            if m is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = m


def _module(folder, name):
    spec = importlib.util.spec_from_file_location(f"kakapo_meralion.{name}", os.path.join(folder, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class EmotionModel:
    """scores(paths) -> [{mood: probability}] for clips of speech (any length up to 30 s; any sample rate). `folder`:
    the downloaded snapshot of REPO."""

    def __init__(self, device, folder):
        import torch
        from safetensors.torch import load_file
        from transformers import WhisperConfig, WhisperFeatureExtractor

        pkg = types.ModuleType("kakapo_meralion")
        pkg.__path__ = [folder]
        sys.modules["kakapo_meralion"] = pkg  # the model's module imports its configuration relatively
        cfg_mod = _module(folder, "configuration_ser_whisper_ecapa")
        with _without("peft", "omegaconf"):
            mod = _module(folder, "modeling_ser_whisper_ecapa")
        mod.WhisperConfig = types.SimpleNamespace(from_pretrained=lambda name, **kw: WhisperConfig(**WHISPER_MEDIUM))
        cfg = cfg_mod.SERConfig.from_pretrained(folder)
        with torch.device("cpu"):  # its pooling layer reads a tensor's value while being built: not on the meta device
            model = mod.SERWhisperECAPAForAudioClassification(cfg)
        model.load_state_dict(load_file(os.path.join(folder, "model.safetensors")), strict=True)
        model.whisper.decoder = None  # never used (SER reads the encoder only): half the memory
        labels = [cfg.id2label.get(i, cfg.id2label.get(str(i))) for i in range(cfg.num_emotions)]
        if labels != LABELS:
            raise ValueError(f"{REPO} has other moods than expected: {labels}")
        self.device, self.torch = device, torch
        self.model = model.to(device).eval()
        self.features = WhisperFeatureExtractor.from_pretrained(folder)

    @staticmethod
    def load(path):
        import librosa
        import numpy as np
        import soundfile as sf

        y, sr = sf.read(path, dtype="float32", always_2d=True)
        y = y.mean(1)
        return np.ascontiguousarray(librosa.resample(y, orig_sr=sr, target_sr=SR) if sr != SR else y)

    def scores(self, paths, batch=8):
        out = []
        for k in range(0, len(paths), batch):
            x = self.features([self.load(p) for p in paths[k:k + batch]], sampling_rate=SR, return_tensors="pt", return_attention_mask=True)
            with self.torch.inference_mode():
                logits = self.model(input_features=x["input_features"].to(self.device), attention_mask=x["attention_mask"].to(self.device))["logits"]
            for p in self.torch.softmax(logits.float(), -1).cpu().tolist():
                out.append({m: round(float(v), 3) for m, v in zip(LABELS, p)})
        return out
