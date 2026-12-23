"""The dots.tts.edit worker: edit_speech/1 over protocol 1 (docs/design/CONTRACTS.md section 8), started by the studio as
`<edit env python> <this folder>/worker.py`. The model runs in this process: mlx_backend.py (MLX, the model code in
dots_mlx/) on a Mac, torch_backend.py (the makers' PyTorch runtime) with the cuda variant. Nothing of the studio is
imported: this folder is the whole plugin.

An item's edits (kinds over character offsets into its text) are turned into the model's tagged instructions by
lowering.py: edits that overlap are made in passes, each on the result of the one before (at most 3). The run's options
are the model's own, declared in plugin.toml's [op.options]: num_steps, guidance_scale, speaker_scale, use_xvector,
ode_method (the makers' defaults, but speaker guidance on); `instructions`, written by hand in the model's tags, one per
pass, are run exactly as written instead of the edits; `enhance` cleans up the whole recording in the last pass;
`speaker_audio` (mlx only) are recordings of the voice whose mean voice print speaker guidance keeps. The seed is the
item's. Output: the model's rate (48 kHz), mono, 16-bit. The result's `said` is what the new recording says;
lowering.native has the instruction the model was given (one line per pass), the passes and use_xvector as resolved.

A cancel stops the pass being made (the shim raises Cancelled in this thread, as SIGINT did); the model stays loaded.
"""
import os
import tempfile

import lowering as L
from _vs_worker import Worker, WorkerError, is_out_of_memory

MAX_SOURCE_S = 40.0  # the makers' playground edits at most 40 s at once
SETTINGS = ("num_steps", "guidance_scale", "speaker_scale", "use_xvector", "ode_method")


class DotsEdit(Worker):
    # ---------------- the model (a test's stand-in replaces these three)
    def load_model(self, weights):
        """Load the model; the settings it reports."""
        if self.variant == "mlx":
            from mlx_backend import MlxEditor

            self.model = MlxEditor(weights.get("main"))
        else:
            from torch_backend import TorchEditor

            self.model = TorchEditor()
        return dict(self.model.settings)

    def edit_pass(self, req, progress):
        """One pass of an edit (the request mlx_backend.py describes): {"dur", "target_text", "use_xvector"}."""
        return self.model.edit(req, progress)

    def release(self):
        self.model.release()

    def duration(self, path):
        return self.sf.info(path).duration

    # ---------------- the protocol
    def load(self, weights, cache, tmp, options, progress):
        self.tmp = tmp or tempfile.gettempdir()
        # imported here, never while an item runs: a cancel lands in this thread between two statements, and one that
        # lands inside a first import leaves the library half-imported for every later item
        import soundfile

        self.sf = soundfile
        progress(0.1, "loading the editing model")
        return self.load_model(weights)

    def run_item(self, op, item, options, progress):
        for k in ("audio", "text", "out"):
            if not item.get(k):
                raise WorkerError("invalid", f"The item has no {k}.")
        src, out = self.path(item["audio"]), self.path(item["out"])
        if not os.path.isfile(src):
            raise WorkerError("invalid", "The recording to edit is not there.")
        text = item["text"]
        try:
            hand = options.get("instructions")
            c = L.compile_code(text, hand) if hand else L.compile_edit(text, item.get("edits") or [], bool(options.get("enhance")))
            o = L.options({**{k: options[k] for k in SETTINGS if k in options}, **({"seed": item["seed"]} if item.get("seed") is not None else {})})
        except L.EditError as ex:
            raise WorkerError("invalid", str(ex)[:1].upper() + str(ex)[1:] + ".") from None
        dur = self.duration(src)
        if dur > MAX_SOURCE_S:
            raise WorkerError("invalid", f"The recording is {dur:.0f} s; the editing model takes at most {MAX_SOURCE_S:.0f} s.")
        spk = [self.path(p) for p in options.get("speaker_audio") or []] if self.variant == "mlx" else []
        passes, n = c["passes"], len(c["passes"])
        temps, cur, r = [], src, {}
        try:
            for k, p in enumerate(passes):  # each pass edits the result of the one before (the words stay until the last)
                if k == n - 1:
                    dst = out
                else:
                    fd, dst = tempfile.mkstemp(suffix=f"_p{k + 1}.wav", dir=self.tmp)
                    os.close(fd)
                    temps.append(dst)
                stage = f"editing, pass {k + 1} of {n}" if n > 1 else "editing"
                req = {"source": cur, "instruction": p["instruction"], "source_text": p.get("text", text), "out": dst, **o,
                       **({"speaker_audio": spk} if spk else {})}
                try:
                    r = self.edit_pass(req, lambda f, k=k, stage=stage: progress((k + min(1.0, max(0.0, f))) / n, stage))
                except (WorkerError, MemoryError):
                    raise
                except Exception as ex:
                    if is_out_of_memory(ex):
                        raise
                    raise WorkerError("failed", f"{type(ex).__name__}: {ex}" + (f" (pass {k + 1} of {n})" if n > 1 else "")) from None
                finally:
                    self.release()
                cur = dst
        finally:
            for t in temps + [out + ".part.wav"]:
                if os.path.exists(t):
                    os.remove(t)
        progress(1.0, "done")
        kinds = sorted({x["kind"] for x in c["ops"]} | ({"enhance"} if c.get("enhance") or options.get("enhance") else set()))
        native = {"instruction": c["instruction"], "passes": n, "use_xvector": r.get("use_xvector"), **o}
        return {"audio": self.audio_facts(out, uri=item["out"]), "said": r.get("target_text") or c["target_text"], "flags": [],
                "lowering": {"applied": kinds, "approximated": {}, "dropped": [], "native": native}}


if __name__ == "__main__":
    DotsEdit().serve()
