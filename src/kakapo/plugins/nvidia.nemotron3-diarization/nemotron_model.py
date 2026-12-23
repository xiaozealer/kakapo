"""NVIDIA Nemotron 3 Diarization, as this plugin's worker runs it (moved here from kakapo/diarizer.py, which keeps
what the studio reads of the turns).

One model, two builds (the variant's backend):
- mlx: mlx-community/Nemotron-3-Diarization through mlx-audio, on the Apple GPU.
- cuda: nvidia/Nemotron-3-Diarization through Hugging Face Transformers (Nemotron3DiarizationForAudioFrameClassification),
  on the NVIDIA GPU, or on the CPU when there is none.

The model labels up to 8 speakers per recording, overlapped speech included, with no clustering step and no speaker
count input. Offline mode (the whole recording, chunked by the model with 30.4 s of look-ahead, NVIDIA's most accurate
setting), activity threshold 0.5. NVIDIA reports AliMeeting Test DER 6.40% near-field and 10.47% far-field at collar 0
(https://huggingface.co/blog/nvidia/nemotron-diarization). Weights: OpenMDW-1.1, commercial use allowed.
"""
MODELS = {"mlx": "mlx-community/Nemotron-3-Diarization", "cuda": "nvidia/Nemotron-3-Diarization"}
THRESHOLD = 0.5
RATE = 16000
EXTRA = "OTHER"  # label of speakers beyond a given count (the studio's diarizer.EXTRA)


def cap_speakers(turns, n):
    """Keep the n speakers with the most speech; the others' turns are relabelled EXTRA (still speech, so the speakers
    step keeps clear of it and `diarize` labels its sentences OTHER). n = 0 or None: unchanged."""
    if not n:
        return turns
    speech = {}
    for a, b, k in turns:
        speech[k] = speech.get(k, 0.0) + b - a
    keep = set(sorted(speech, key=lambda k: -speech[k])[:n])
    return [(a, b, k if k in keep else EXTRA) for a, b, k in turns]


class Diarizer:
    """Loaded once; call with a 16 kHz mono wav path -> [(start, end, local speaker id)], sorted by start.
    num_speakers: at most this many (the model finds the count itself; extra speakers are labelled EXTRA).
    backend: "mlx" or "cuda"; the weights are MODELS[backend], read from the Hugging Face cache by name."""

    def __init__(self, backend):
        self.backend = backend
        self.model_id = MODELS[backend]
        if self.backend == "mlx":
            from mlx_audio.vad import load

            self.model = load(self.model_id)
            self.model.set_streaming_config("offline")
        else:
            import torch
            from transformers import AutoModelForAudioFrameClassification, AutoProcessor

            self.device = "cuda" if torch.cuda.is_available() else "cpu"
            self.processor = AutoProcessor.from_pretrained(self.model_id)
            self.model = AutoModelForAudioFrameClassification.from_pretrained(self.model_id).to(self.device).eval()

    def _segments(self, wav, threshold=THRESHOLD):
        if self.backend == "mlx":
            r = self.model.generate(wav, sample_rate=RATE, threshold=threshold)
            return [(s.start, s.end, s.speaker) for s in r.segments]
        import soundfile as sf
        import torch

        audio, sr = sf.read(wav, dtype="float32")
        if sr != RATE:
            raise ValueError(f"{wav}: {sr} Hz, the diarizer needs {RATE} Hz")
        inputs = self.processor(audio, sampling_rate=RATE).to(self.model.device, dtype=self.model.dtype)
        with torch.inference_mode():
            logits = self.model(**inputs).logits  # offline: the forward chunks the whole recording itself
        segs = self.processor.extract_speaker_dict(logits, inputs.attention_mask, threshold=threshold)[0]
        return [(s["Start"], s["End"], s["Speaker"]) for s in segs]

    def __call__(self, wav, num_speakers=None, *, threshold=THRESHOLD):
        segments = self._segments(wav) if threshold == THRESHOLD else self._segments(wav, threshold)
        turns = sorted((round(float(a), 3), round(float(b), 3), str(k)) for a, b, k in segments)
        return cap_speakers(turns, num_speakers)
