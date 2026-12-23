"""emotion/1 with MERaLiON-SER-v1 (meralion_model.py, this folder's copy of the model code). Nothing of the studio's is
imported: this folder is the whole plugin.

meralion_model.EmotionModel is built on the shim's torch_device() (the device the studio picks for its PyTorch steps)
from the snapshot folder the host passes (store = "cache"). Each clip is read as 16 kHz mono (EmotionModel.load) and
scored alone (batch 1); the scores are the model's softmax over meralion_model.LABELS. Whisper's feature extractor would
cut a clip longer than 30 s without saying so; the worker cuts it to its first max_s seconds itself, scores that, and
flags the result "truncated". Progress before and after each clip; a cancel lands there or between two clips.
"""
import os
import tempfile
import uuid

import meralion_model as mm
from _vs_worker import Worker, WorkerError, torch_device

MAX_S = 30  # [[op]] max_s: Whisper's 30 s window


class MeralionSER(Worker):
    def load(self, weights, cache, tmp, options, progress):
        folder = weights.get("main")
        if not folder or not os.path.isdir(folder):
            raise WorkerError("failed", f"The weights of {mm.REPO} are not here: set the model up under Models.")
        device = torch_device()
        progress(0.1, "loading the emotion model")
        self.model = mm.EmotionModel(device, folder)
        self.tmp = tmp if tmp and os.path.isdir(tmp) else None
        return {"model": mm.NAME, "repo": mm.REPO, "device": device, "labels": list(mm.LABELS), "max_s": MAX_S}

    def run_item(self, op, item, options, progress):
        import soundfile as sf

        ref = item.get("audio")
        if not isinstance(ref, str) or not ref:
            raise WorkerError("invalid", "The item has no audio.")
        src = self.path(ref)
        if not os.path.isfile(src):
            raise WorkerError("invalid", "The input audio file does not exist.")
        try:
            y = mm.EmotionModel.load(src)  # 16 kHz mono, as the model reads it
        except Exception as ex:
            raise WorkerError("invalid", "The input audio could not be read.", {"type": type(ex).__name__}) from None
        flags, clip, cut = [], src, None
        most = MAX_S * mm.SR
        if len(y) > most:
            # Named here and made only inside the try: a cancel is raised between any two statements, and one landing
            # after the file was made and before the try began would leave it behind.
            cut = os.path.join(self.tmp or tempfile.gettempdir(), f"emotion-{uuid.uuid4().hex}.wav")
            flags.append("truncated")
        try:
            if cut:
                sf.write(cut, y[:most], mm.SR, subtype="FLOAT")  # the first 30 s, as read, without rounding
                clip = cut
            progress(0.1, "listening")  # raises Cancelled if the studio cancelled
            got = self.model.scores([clip], batch=1)[0]
        finally:
            if cut and os.path.exists(cut):
                os.remove(cut)
        missing = [m for m in mm.LABELS if m not in got]
        if missing:
            raise WorkerError("failed", f"The model gave no score for {', '.join(missing)}.")
        progress(1.0, "listened")
        return {"scores": {m: min(1.0, max(0.0, float(got[m]))) for m in mm.LABELS}, "flags": flags}


if __name__ == "__main__":
    MeralionSER().serve()
