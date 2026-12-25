"""The Kakapo Director plugins' worker with stand-ins for the model inside kakapo/llm_builtin.py.

Only the heavy parts of llm_builtin are replaced: _load (reading the weights) and _answer (generating), plus the checks
that need a real model folder and installed packages (any existing folder counts as a model's folder; no packages are
needed). llm_builtin.load, complete, problem, its model thread and the shipped worker are the real code.

The stand-in's answer is JSON that says what reached the model: {"prompt", "schema", "max_tokens", "path" (the folder
loaded when it answered), "loads" (every folder _load was given)}. Its prompt_tokens is the prompt's length in words;
completion_tokens is 5, or max_tokens when the prompt contains LONG. A prompt containing SLOW raises TimeoutError as
llm_builtin does past its deadline; one containing QUICK is answered without the delay.
VS_STANDIN_PLUGIN: which plugin folder's worker.py to run (default kakapo.director-0.8b).
VS_STANDIN_DELAY: seconds per answer, spent as the real runtimes spend it: one step per token, each checking the
request's stop signal (cancellation.checkpoint) as llm_builtin's MLX and torch loops do.
"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import plugin_worker  # noqa: E402

mod = plugin_worker(os.environ.get("VS_STANDIN_PLUGIN", "kakapo.director-0.8b"))

from kakapo import cancellation, config, llm_builtin  # noqa: E402

LOADS = []


def _load(path):
    if llm_builtin._STATE["model"] is not None and llm_builtin._STATE["path"] == path:
        return
    LOADS.append(str(path))
    llm_builtin._STATE.update(path=path, engine=llm_builtin.engine(), model="stand-in", tokenizer=None, compiler=None, eos=())


def _answer(prompt, schema, max_tokens, deadline):
    delay = float(os.environ.get("VS_STANDIN_DELAY", "0"))
    steps = 50
    for _ in range(steps if delay and "QUICK" not in prompt else 0):  # tokens
        cancellation.checkpoint()
        time.sleep(delay / steps)
    if "SLOW" in prompt:
        raise TimeoutError("the chat model did not finish its answer in time (3 tokens so far)")
    text = json.dumps({"prompt": prompt, "schema": schema, "max_tokens": max_tokens, "path": str(llm_builtin._STATE["path"]), "loads": LOADS})
    return text, {"prompt_tokens": len(prompt.split()), "completion_tokens": max_tokens if "LONG" in prompt else 5}


llm_builtin._load = _load
llm_builtin._answer = _answer
llm_builtin.PACKAGES = {"mlx": (), "torch": ()}
llm_builtin.chat_runtimes.checked_label = lambda folder: None  # the kit supplies an empty weights folder
config.is_llm_folder = lambda p: Path(p).is_dir()


if __name__ == "__main__":
    mod.Director().serve()
