"""Trusted local language worker. The model supplies weights and a template only. It runs in the environment of one
runtime version (KAKAPO_CHAT_RUNTIME names the runtime: mlx-vlm, mlx-lm at a managed version, or torch) and judges the
checkpoint with that environment's own library. listen/1 lets the audio Reviewer listen there (chat_listen): through
Studio's verified adapter or the environment's own audio support, else it answers "unsupported"."""
import os
from contextlib import ExitStack
from pathlib import Path

from kakapo_plugin._vs_worker import Cancelled, Worker

from kakapo import cancellation, llm_builtin, model_stream, saved_prefixes
from kakapo.runtime import chat_listen, chat_runtimes


class Logits:
    """Bridge the MLX-VLM output envelope to MLX-LM's text sampler and tool parser."""
    def __init__(self, model):
        self.model = model
        self.layers = model.layers

    def make_cache(self):
        return self.model.make_cache()

    def __call__(self, inputs, cache=None, **kwargs):
        return self.model(inputs, cache=cache, **kwargs).logits


def load_vlm(folder):
    from mlx_vlm.utils import load_model

    cfg = chat_runtimes.metadata(folder / "config.json")
    return Logits(load_model(folder, trust_remote_code=False)), cfg


def load_lm(folder):
    from mlx_lm.utils import load_model

    return load_model(folder, get_model_classes=llm_builtin._classes)


LOADERS = {"mlx-vlm": load_vlm, "mlx-lm": load_lm}


class ChatWorker(Worker):
    plugin = "kakapo.local-chat@1"
    variant = os.environ.get("KAKAPO_CHAT_RUNTIME") or "mlx-vlm"
    ops = ["chat/1", "tool_chat/1", "listen/1"]
    interrupt_on_cancel = False

    def is_set(self):
        return self.cancelled()

    def load(self, weights, cache, tmp, options, progress):
        root = Path(weights["main"])
        if self.variant == chat_runtimes.TORCH:
            chat_runtimes.options(chat_runtimes.metadata(root / "config.json"), chat_runtimes.TORCH, managed=False)
            state, note = llm_builtin._read_model(root, bundled=True)  # in this process
            llm_builtin._STATE.update(path=root, **state)
            return {"runtime": self.variant, "memory": note}
        if self.variant not in LOADERS:
            raise ValueError("Unknown chat runtime.")
        if self.variant not in chat_runtimes.options(chat_runtimes.metadata(root / "config.json"), "mlx", managed=False):
            raise ValueError("The checkpoint is incompatible with this runtime.")
        state, note = llm_builtin._read_model(root, mlx_loader=LOADERS[self.variant])
        llm_builtin._STATE.update(path=root, **state)
        if cache:  # Studio names the folder; the worker keeps nothing on disk without one
            saved_prefixes.attach(state["model"], root, self.variant, where=Path(cache))
        return {"runtime": self.variant, "memory": note}

    def run_item(self, op, item, options, progress):
        if op == "listen/1":
            return self.listen(item)
        with ExitStack() as stack:
            stack.enter_context(cancellation.using(self))
            if item.get("stream"):
                stack.enter_context(model_stream.relay(lambda text: progress(text=text)))
            if item.get("prose"):
                stack.enter_context(model_stream.prose(item["prose"]))
            try:
                result = llm_builtin._complete_loaded(item["prompt"], item.get("schema"), item["max_tokens"],
                                                      item["deadline"], item.get("tools"), item.get("thinking", False))
            except cancellation.Stopped:
                raise Cancelled() from None
            if result is NotImplemented:
                return {"unsupported": True}
            used = llm_builtin._STATE.get("used_options")
            extra = {"used_options": used} if used else {}
            if op == "tool_chat/1":
                return {"message": result, **extra}
            text, usage = result
            return {"text": text, "usage": usage, **extra, "flags": ["cut_off"] if usage["completion_tokens"] >= item["max_tokens"] else []}

    def listen(self, item):
        """Scores for each lettered question about one clip: {"scores", "route"}, or {"unsupported", "reason"}."""
        clip = chat_listen.samples(item["audio"])
        asked = chat_listen.checks(item["checks"])
        root = llm_builtin._STATE.get("path")
        if root is None:
            raise ValueError("No model is loaded.")
        try:
            with cancellation.using(self):  # stopped between questions, and before and after them
                scores, how = chat_listen.Listening(root, llm_builtin._STATE)(clip, asked, cancellation.checkpoint)
        except chat_listen.Unsupported as exc:
            return {"unsupported": True, "reason": str(exc)[:300]}
        except cancellation.Stopped:
            raise Cancelled() from None
        if not chat_listen.valid_scores(scores, asked):
            raise ValueError("The model's answers were incomplete.")
        return {"scores": scores, "route": how}


if __name__ == "__main__":
    ChatWorker().serve()
