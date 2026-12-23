"""chat/1 with a Kakapo Director model, answered by kakapo/llm_builtin.py exactly as the studio's text steps are.

llm_builtin runs the model folder config.llm_path() names, and that is KAKAPO_LLM_PATH when it is set. `load`
sets it to the weights folder the host passed, in this process only, so llm_builtin.load() and llm_builtin.complete()
both run that folder and nothing the studio's own settings choose. One item is one llm_builtin.complete() call: the
prompt as the user's turn, the item's schema (xgrammar keeps the answer to it; with none, the answer is free text),
temperature 0, no thinking. With `prose` (a top-level string field of the schema's answer), that field's decoded text is
sent as progress notifications with `text` while the model writes it (model_stream); the result is the same.

A cancel stops the answer under way at its next token: the shim's cancel is this request's stop signal inside
llm_builtin, whose model thread checks it with every token, so the thread is free again at once. Answers finished before
the cancel are kept (the shim returns them with the cancelled error).

The same file serves kakapo.director-0.8b and kakapo.director-2b (a test checks they are the same): which one
it is, the shim takes from the host or the plugin.toml beside it.
"""
import os
import sys
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path

from _vs_worker import Cancelled, Worker, WorkerError

HERE = Path(__file__).resolve().parent
DEFAULT_MAX_TOKENS = 800  # chat/1's default, and llm_builtin.complete's
TIMEOUT_S = 1200  # for one answer, as llm.ask allows it


def _kakapo():
    """Make the kakapo package importable: the host puts it on PYTHONPATH; a bundled plugin also finds it here."""
    try:
        import kakapo  # noqa: F401
    except ImportError:
        sys.path.insert(0, str(HERE.parents[2]))


def _sentence(text):
    """llm_builtin's reasons are written lower-case without a full stop; a result's message is a sentence."""
    text = " ".join(str(text).split()) or "The chat model cannot run here"
    return text[0].upper() + text[1:] + ("" if text.endswith((".", "!", "?")) else ".")


class _Stop:
    """The shim's cancel as a request's stop signal (kakapo.cancellation): llm_builtin's model thread checks it with
    every token it generates."""

    def __init__(self, worker):
        self._worker = worker

    def is_set(self):
        return self._worker.cancelled()


class Director(Worker):
    # Not an interrupt in the main thread: that would only end the wait and leave llm_builtin's model thread answering
    # while the next item queues behind it. The cancel reaches the model thread instead, which stops at the next token.
    interrupt_on_cancel = False

    def load(self, weights, cache, tmp, options, progress):
        _kakapo()
        from kakapo import config, llm_builtin

        folder = weights.get("main")
        if not folder:
            raise WorkerError("invalid", "The host passed no weights folder for the model.")
        os.environ["KAKAPO_LLM_PATH"] = str(folder)  # what config.llm_path() returns from now on, in this process
        path = config.llm_path()
        why = llm_builtin.problem(path)  # no folder there, not a model's folder, or packages missing
        if why:
            raise WorkerError("failed", _sentence(why))
        progress(0.1, "loading the chat model")
        try:
            llm_builtin.load(path)
        except llm_builtin.Unavailable as ex:
            raise WorkerError("failed", _sentence(str(ex))) from None
        self.folder = path
        return {"engine": llm_builtin.engine(), "model": path.name}

    def run_item(self, op, item, options, progress):
        from contextlib import ExitStack

        from kakapo import llm_builtin, model_stream

        prompt = item.get("prompt")
        if not isinstance(prompt, str) or not prompt:
            raise WorkerError("invalid", "The item's prompt must be some text.")
        schema = item.get("schema")
        if schema is not None and not isinstance(schema, dict):
            raise WorkerError("invalid", "The item's schema must be a JSON Schema object, or null for free text.")
        max_tokens = item.get("max_tokens", DEFAULT_MAX_TOKENS)
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1:
            raise WorkerError("invalid", "The item's max_tokens must be a whole number of at least 1.")
        prose = item.get("prose")  # chat/1: the top-level string field of the JSON answer to send as it is written
        if prose is not None and (not isinstance(prose, str) or not prose):
            raise WorkerError("invalid", "The item's prose must name a field of the answer.")
        progress(0.0, "answering")  # raises Cancelled if the host has cancelled; none after the answer, which is kept
        from kakapo import cancellation

        answer = None
        try:
            with ExitStack() as scope:
                scope.enter_context(cancellation.using(_Stop(self)))
                if prose:
                    scope.enter_context(model_stream.relay(lambda text: progress(text=text)))
                    scope.enter_context(model_stream.prose(prose))
                answer = llm_builtin.complete(prompt, schema, max_tokens, TIMEOUT_S)
        except cancellation.Stopped:
            if answer is None:  # stopped at a token: nothing of this answer is kept
                raise Cancelled() from None
            # The answer was whole when the cancel came: it is kept, and the shim stops before the next item.
        except llm_builtin.Unavailable as ex:
            raise WorkerError("failed", _sentence(str(ex))) from None
        except (TimeoutError, FutureTimeout) as ex:
            raise WorkerError("failed", f"The answer took longer than {TIMEOUT_S} s: {ex}") from None
        text, usage = answer
        usage = {"prompt_tokens": int(usage.get("prompt_tokens", 0)), "completion_tokens": int(usage.get("completion_tokens", 0))}
        # Cut off: the answer used every token it was allowed (completion_tokens >= max_tokens). llm_builtin does not
        # count the end-of-text token, and with transformers that token is one of the max_tokens, so an answer that ended
        # by itself has fewer; one that ran into the limit has exactly max_tokens. With mlx-lm an answer exactly
        # max_tokens long whose end-of-text token would have come next is flagged too. Whether the JSON is whole is not
        # used: free text has none to parse.
        flags = ["cut_off"] if usage["completion_tokens"] >= max_tokens else []
        return {"text": text, "usage": usage, "flags": flags}


if __name__ == "__main__":
    Director().serve()
