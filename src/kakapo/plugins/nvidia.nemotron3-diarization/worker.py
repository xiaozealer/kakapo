"""diarize/1 with Nemotron 3 Diarization (nemotron_model.py, this folder's copy of the model code). Nothing of the
studio's is imported: this folder is the whole plugin.

nemotron_model.Diarizer loads the build of the variant's backend and that variant's repo, by name from the Hugging Face
cache (store = "cache": the host passes the snapshot folder, which is in that cache). The model reads a 16 kHz mono wav,
so each recording is read as 16 kHz mono (the shim's read_audio: soundfile, the channels' mean, scipy's resample_poly,
as the studio reads audio for its recognisers, asr.load_audio), written to a wav in the run's temporary folder (the
shim's self.tmp), diarized in one call and the wav removed. Diarizer sorts the turns by
start and, given a number, keeps that many speakers (nemotron_model.cap_speakers: the others' turns are labelled
"OTHER").

The model hears a recording in one call, so progress is reported before and after it and a cancel lands between items.
"""
import os
import uuid
from pathlib import Path

import nemotron_model as nm
from _vs_worker import Worker, WorkerError


def hub_cache(folder):
    """The Hugging Face cache a snapshot folder (<cache>/models--<org>--<name>/snapshots/<rev>) is in, or None."""
    p = Path(folder)
    for up in (p, *p.parents):
        if up.name.startswith("models--"):
            return str(up.parent)
    return None


def speakers_of(turns, extra):
    """The labels used in `turns` [(start, end, label)], the one with the most speech first (ties: the one heard first).
    `extra` (the label of speakers beyond max_speakers) is not one speaker but several, so it comes last."""
    speech, first = {}, {}
    for a, b, k in turns:
        speech[k] = speech.get(k, 0.0) + b - a
        first.setdefault(k, a)
    return sorted(speech, key=lambda k: (k == extra, -speech[k], first[k]))


class Nemotron3Diarization(Worker):
    preload = ("scipy.signal", "soundfile")  # read and written by every item: imported before load, out of a cancel's way

    def load(self, weights, cache, tmp, options, progress):
        hub = hub_cache(weights["diarizer"]) if weights.get("diarizer") else None
        if hub:  # the host's own cache (HF_HUB_CACHE) when it set one; before the libraries read it
            os.environ.setdefault("HF_HUB_CACHE", hub)
        progress(0.1, "loading the diarizer")
        self.model = nm.Diarizer(self.variant)  # this variant's build and repo, whatever the environment says
        return {"model": self.model.model_id, "threshold": nm.THRESHOLD, "rate": nm.RATE}

    def run_item(self, op, item, options, progress):
        import soundfile as sf

        self.input_path(item)  # no audio, or not there: said before a wrong max_speakers
        most = item.get("max_speakers")
        if most is not None and (isinstance(most, bool) or not isinstance(most, int) or most < 1):
            raise WorkerError("invalid", "max_speakers must be a whole number of at least 1, or null.")
        y, _ = self.read_audio(item, sr=nm.RATE, cut=False)
        turns = []
        if len(y):
            progress(0.1, "finding who speaks when")  # raises Cancelled if the studio cancelled
            # The file is named here and made only inside the try: a cancel is raised between any two statements, and
            # one landing after a file was made and before the try began would leave it behind.
            wav = os.path.join(self.tmp, f"diarize-{uuid.uuid4().hex}.wav")
            try:
                sf.write(wav, y, nm.RATE, subtype="PCM_16")  # as `kakapo speakers` makes it with ffmpeg
                turns = self.model(wav, most, threshold=options.get("threshold", nm.THRESHOLD))  # [(start, end, label)] sorted by start, capped to `most` speakers
            finally:
                if os.path.exists(wav):
                    os.remove(wav)
        progress(1.0, "found who speaks when")
        out = [{"start": float(a), "end": float(b), "speaker": str(k)} for a, b, k in turns]
        return {"turns": out, "speakers": speakers_of([(t["start"], t["end"], t["speaker"]) for t in out], nm.EXTRA),
                "flags": [] if out else ["no_speech"]}


if __name__ == "__main__":
    Nemotron3Diarization().serve()
