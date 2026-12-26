# Test sample

`local_test.wav` is what a transcription model used in place is asked to hear when the user presses Test model
(`studio/local_models_api.py`). It says "The quick brown fox jumps over the lazy dog."

It is synthetic speech, made for Kakapo on 2026-12-25. No person was recorded.

- Model: [kakao-enterprise/vits-ljs](https://huggingface.co/kakao-enterprise/vits-ljs), revision
  `3bcb8321394f671bd948ebf0d086d694dda95464`, which its repository lists as MIT. The model's name says it was trained on
  LJ Speech, a dataset its authors place in the public domain.
- Weights: `model.safetensors`, SHA-256 `de49924f74cf25b071b27214f702ecf406e894cea1d16d9ef3308c7a84f30d6f`
- Made by: Kakapo's own `kakapo.transformers` worker (transformers 5.27.0), seed 0, then resampled from 22050 Hz to 16000 Hz.
- File: mono, 16-bit PCM, 3.135 s, SHA-256 `2605fd98e6a8a3e76a602d03ceb20a0a8bcded7e8c3dfbb560e30aeb56f9e265`
