"""Local chat generation for Studio.

The selected chat engine declares its loaders and capabilities in runtime/chat_runtimes.py.
Studio uses an in-process loader or an isolated worker, depending on its installed packages.
Structured text steps request greedy decoding with an xgrammar constraint. Free text can
use sampling preferences saved for the selected checkpoint.

One thread owns the model and does all the work on it (MLX arrays belong to the thread that made them); requests from
other threads wait in its queue and are answered in turn, so the director's parallel calls are safe. The model stays
loaded (the 0.8B takes about 1.5 GB next to the speech model) until unload(), which memory.py calls when another model
needs the room.

Only llm.py uses this module; the text steps call llm.ask()."""
import importlib.util
import json
import os
import queue
import threading
import time
from concurrent.futures import Future
from contextvars import copy_context
from pathlib import Path

from kakapo import activity, cancellation, config, director_profile, model_stream, response_parser
from kakapo.runtime import chat_runtimes

PACKAGES = {name: spec.packages for name, spec in chat_runtimes.ENGINES.items()}
WORKING_GB = 1.2  # memory beside the weights while answering a long passage (measured: 1.4 GB loaded, 2.6 GB at the peak)
LAST_USED = {"t": 0.0}
_STATE = {"path": None, "identity": None, "engine": None, "model": None, "tokenizer": None, "compiler": None, "eos": (),
          "audio_encoder": None, "bundled": False, "overlay": None}
_QUEUE = queue.Queue()
_START = threading.Lock()
_THREAD = {"t": None}


class Unavailable(RuntimeError):
    """The built-in model cannot run here; asking again would not help."""


def engine() -> str:
    """The local engine selected for this host."""
    return chat_runtimes.default_engine()


def capabilities():
    """What the selected implementation can attempt. Individual models may support less."""
    return chat_runtimes.profile(engine())


def problem(path=None) -> str:
    """Why the chat model cannot run ("" when it can): the folder, or the packages."""
    path = config.llm_path() if path is None else Path(path)
    if path is None:
        return f"there is no chat model in {config.llm_dir()}: download one under Models, or put a model's folder there"
    if not config.is_llm_folder(path):
        return f"{path} is not a chat model's folder"  # config.json, tokenizer.json and safetensors weights
    try:
        runtime = chat_runtimes.checked_label(path)
    except (OSError, json.JSONDecodeError, UnicodeError, RecursionError):
        return "Cannot read the chat model configuration."
    except ValueError as exc:
        return str(exc)
    if runtime and chat_runtimes.isolated(runtime, path):
        # Dependencies belong to the isolated worker, not the host interpreter.
        if not chat_runtimes.executable(runtime, path):
            return chat_runtimes.setup_message(runtime)
        return ""
    missing = [p for p in PACKAGES[engine()] if importlib.util.find_spec(p) is None]
    if missing:
        if os.environ.get("KAKAPO_RUNTIME", "").endswith("/editor"):
            return "Choose Kakapo → Download AI Tools… and reopen the app to use a local chat model."
        return f"the chat model needs the Python packages {' and '.join(m.replace('_', '-') for m in missing)}: run scripts/install.sh again"
    return ""


def loaded() -> bool:
    return _STATE["model"] is not None and (_STATE["engine"] != "worker" or _STATE["model"].loaded)


def loaded_path():
    """The folder of the model loaded now, or None."""
    return _STATE["path"]


def loaded_for(path):
    """Compare with the files seen at load, including when a symlink has since moved."""
    return loaded() and _STATE["identity"] is not None and _STATE["identity"] == director_profile.identity(path)


def weight_bytes(folder: Path) -> int:
    """Account for both the language shards and an optional separate audio tower."""
    weights = sum(f.stat().st_size for f in folder.glob("*.safetensors"))
    encoder = folder / "audio/model.safetensors"
    return weights + (encoder.stat().st_size if encoder.is_file() else 0)


def estimate_gb(weights: int) -> float:
    """The same estimate for an inspected Hub snapshot and its downloaded weights."""
    return round(weights / 2 ** 30 + WORKING_GB, 1)


def need_gb(path=None) -> float:
    """What the model at `path` (default: the one set) takes loaded and answering: its weights on disk plus working memory."""
    path = config.llm_path() if path is None else Path(path)
    try:
        weights = weight_bytes(Path(path))
    except (OSError, TypeError):
        weights = 0
    return estimate_gb(weights)


def _worker():
    while True:
        fn, fut = _QUEUE.get()
        if not fut.set_running_or_notify_cancel():
            continue
        try:
            fut.set_result(fn())
        except BaseException as ex:  # handed to the thread that asked
            fut.set_exception(ex)


def _run(fn, timeout=None):
    """fn() on the model's thread, after the requests already waiting; its result (or what it raised)."""
    with _START:
        if _THREAD["t"] is None or not _THREAD["t"].is_alive():
            _THREAD["t"] = threading.Thread(target=_worker, name="llm-builtin", daemon=True)
            _THREAD["t"].start()
    fut = Future()
    # Inference runs on one MLX thread. Carry only this request's context into the call.
    context = copy_context()
    _QUEUE.put((lambda: context.run(fn), fut))
    return fut.result(timeout)


def _classes(config):
    """mlx-lm's model class for this config, taking a checkpoint as Hugging Face saves a fine-tune: the output layer is
    saved beside the embedding it is tied to, which mlx-lm's Qwen3.5 model does not expect at the top level."""
    from mlx_lm import utils

    Model, Args = utils._get_classes(config)
    tied = bool((config.get("text_config") or config).get("tie_word_embeddings"))

    class Tied(Model):
        def sanitize(self, weights):
            return super().sanitize({k: v for k, v in weights.items() if not (tied and k == "lm_head.weight")})

    return (Tied if tied else Model), Args


def _load_mlx(path, loader=None):
    import mlx.core as mx
    from mlx_lm.utils import load_model

    model, cfg = loader(path) if loader else load_model(path, get_model_classes=_classes)
    tokenizer = _tokenizer(path, cfg, "mlx")
    return model, tokenizer, tokenizer._tokenizer, sorted(tokenizer.eos_token_ids), None, f"{mx.get_active_memory() / 2 ** 30:.1f} GB"


def _tokenizer(path, cfg, eng):
    """The tokenizer as a load keeps it in _STATE["tokenizer"]: MLX-LM's wrapper on MLX, else Transformers' own. The
    install check (chat_validation) loads it the same way, without weights."""
    if eng == "mlx":
        from mlx_lm.tokenizer_utils import load as load_tokenizer

        return load_tokenizer(Path(path), tokenizer_config_extra={"trust_remote_code": False, "local_files_only": True},
                              eos_token_ids=(cfg or {}).get("eos_token_id"))
    from transformers import AutoTokenizer

    return AutoTokenizer.from_pretrained(path, trust_remote_code=False, local_files_only=True)


def _fitted(path):
    """Where to load `path` from: itself, or an overlay with its config.json fitted to the installed library's schema
    (config_preflight: lossless whole number to decimal only; the downloaded files are never changed)."""
    from kakapo.runtime import config_preflight

    try:
        folder, overlay, changes = config_preflight.prepare(path)
    except (OSError, ValueError, RecursionError):
        return Path(path), None, ""  # the loader reports an unreadable config itself
    if not changes:
        return folder, None, ""
    note = config_preflight.describe(changes)
    print(f"chat model {config.llm_label(path)}: {note}", flush=True)
    return folder, overlay, note


def _load_torch(path):
    import torch
    from transformers import AutoModelForCausalLM

    device = config.device()
    # bfloat16 on the GPU, as the fine-tune was trained and scored; the CPU computes in float32
    model = AutoModelForCausalLM.from_pretrained(path, local_files_only=True, trust_remote_code=False, use_safetensors=True,
                                                dtype=torch.bfloat16 if device == "cuda" else torch.float32).to(device).eval()
    tokenizer = _tokenizer(path, None, "torch")
    ends = model.generation_config.eos_token_id
    eos = sorted({tokenizer.eos_token_id, *(ends if isinstance(ends, (list, tuple)) else [ends])} - {None})
    return model, tokenizer, tokenizer, eos, model.get_output_embeddings().weight.shape[0], f"PyTorch on {device}"


def _read_model(path, *, mlx_loader=None, bundled=False, worker_runtime=None):
    eng = chat_runtimes.for_loader(worker_runtime) if worker_runtime is not None else engine()
    if worker_runtime is None and mlx_loader is None and not bundled:
        try:
            runtime = chat_runtimes.resolve(path, eng, for_load=True)
        except ValueError as exc:
            raise Unavailable(str(exc)) from exc
        try:
            python = chat_runtimes.worker_python(runtime, path)
        except chat_runtimes.NeedsSetup as exc:
            raise Unavailable(str(exc)) from exc
        if python is not None:
            client = _start_worker(runtime, path, python)
            if client is not None:
                return dict(engine="worker", model=client), f"{runtime}, {client.settings['memory']}"
    import xgrammar

    folder, overlay, fitted = _fitted(path)
    try:
        model, tokenizer, hf_tokenizer, eos, vocab, note = _load_mlx(folder, mlx_loader) if eng == "mlx" else _load_torch(folder)
        info = xgrammar.TokenizerInfo.from_huggingface(hf_tokenizer, vocab_size=vocab, stop_token_ids=list(eos))
        # every request has a schema of its own (keyed by line number), so compiled grammars are not kept
        compiler = xgrammar.GrammarCompiler(info, cache_enabled=False)
    except BaseException:
        if overlay is not None:
            overlay.cleanup()
        raise
    # The overlay stays while the model is loaded (weights may be read lazily); _unload removes it.
    return dict(engine=eng, model=model, tokenizer=tokenizer, compiler=compiler, eos=tuple(eos), overlay=overlay), \
        f"{note}; {fitted}" if fitted else note


def _start_worker(runtime, path, python):
    """Start the model's worker on its runtime version. If that version will not start, run this load on the previous
    validated version (or Studio's own: None, load in process) and record why; the user's choice is not changed."""
    from kakapo.runtime import chat_client, runtime_manager

    try:
        return chat_client.start(runtime, path, python=python)
    except Exception as exc:
        if runtime not in runtime_manager.CATALOG:  # PyTorch: one environment, no versions to fall back to
            raise
        chosen = runtime_manager.binding(runtime, path)
        failed = chosen["version"] if chosen else None
        other = runtime_manager.fallback(runtime, path, failed)
        if other is None or other["python"] == python:
            raise
        runtime_manager.note_fallback(runtime, failed, other["version"], exc)
        print(f"{runtime} {failed} did not start ({exc}); using {other['version']} for this load", flush=True)
        return None if other["python"] is None else chat_client.start(runtime, path, python=other["python"])


def _load(path, expected=None, bundled=False):
    """Load the model where it runs (its runtime version's worker, or Studio's process). `bundled`: in Studio's own
    process whatever its version, for the audio Reviewer's fallback (Studio's verified adapter); the next ordinary load
    returns it to its version."""
    identity = director_profile.identity(path)
    if identity is None or (expected is not None and identity != expected):
        raise Unavailable("the selected chat model changed or is incomplete")
    if loaded() and _STATE["identity"] == identity and (
            _STATE["engine"] != "worker" if bundled else not _STATE.get("bundled")):
        return  # a bundled request takes any in-process load; an ordinary one, only a load that was not a fallback
    _unload()
    t0 = time.time()
    root = Path(identity[0])
    # A real load is a step of its own in the live activity (a no-op outside a run). Loading cannot be stopped midway.
    with activity.step("load", "chat_model", label=config.llm_label(path), cancelable=False):
        state, note = _read_model(root, bundled=True) if bundled else _read_model(root)
        if director_profile.identity(path) != identity:
            if state.get("engine") == "worker":
                state["model"].stop()
            del state  # Do not keep the discarded weights alive through the exception's traceback.
            raise Unavailable("the selected chat model changed while loading")
        from kakapo.runtime import chat_discovery

        evidence = chat_discovery.loaded(root, identity, state)
        _STATE.update(path=root, identity=identity, bundled=bundled, evidence=evidence, **state)
        if state.get("engine") == "mlx":  # a worker keeps its own; Studio's process keeps this one's
            from kakapo import saved_prefixes

            saved_prefixes.attach(state["model"], root, "studio")
    print(f"chat model {config.llm_label(path)} loaded in {time.time() - t0:.1f}s ({note})", flush=True)


def _unload():
    if _STATE["model"] is None:
        return
    eng, overlay = _STATE["engine"], _STATE.get("overlay")
    if eng == "worker":
        _STATE["model"].stop()
    _STATE.update(path=None, identity=None, evidence=None, engine=None, model=None, tokenizer=None, compiler=None, eos=(), audio_encoder=None,
                  bundled=False, overlay=None)
    if overlay is not None:
        overlay.cleanup()  # links and the fitted config only; the checkpoint is untouched
    if eng == "mlx":
        import mlx.core as mx

        mx.clear_cache()
    elif eng == "torch":
        import gc

        import torch

        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


def load(path=None):
    """Load the model at `path` (default: the one set) unless it is loaded already; another one loaded is replaced.
    Raises Unavailable with the reason when it cannot run here."""
    path = config.llm_path() if path is None else Path(path)
    why = problem(path)
    if why:
        raise Unavailable(why)
    _run(lambda: _load(path))


def unload():
    """Free the model's memory (after the request being answered, if any)."""
    if loaded():
        _run(_unload)


class _Mask:
    """mlx-lm logits processor: rules out the tokens the schema does not allow next (as xgrammar.contrib.mlxlm does).
    mlx-lm calls it with every token so far, the prompt's included; the tokens after the prompt are the answer."""

    def __init__(self, grammar, vocab, prompt_tokens):
        import xgrammar

        self.matcher = xgrammar.GrammarMatcher(grammar)
        self.bitmask = xgrammar.allocate_token_bitmask(1, vocab)
        self.vocab, self.seen = vocab, prompt_tokens

    def __call__(self, tokens, logits):
        import mlx.core as mx
        from xgrammar.kernels.apply_token_bitmask_mlx import apply_token_bitmask_mlx

        for t in tokens[self.seen:].tolist():
            if not self.matcher.is_terminated():
                self.matcher.accept_token(t)
        self.seen = tokens.size
        if self.matcher.is_terminated():  # the answer is complete (mlx-lm computes one step ahead of what it hands out)
            return logits
        self.matcher.fill_next_token_bitmask(self.bitmask)
        return apply_token_bitmask_mlx(mx.array(self.bitmask.numpy()), logits, self.vocab)


def _grammar(schema):
    """The request's schema compiled for xgrammar, with the separators json.dumps writes (", " and ": "), which is how
    the answers the model learned from were written; None when there is no schema (the answer is free text) or
    xgrammar cannot express it."""
    if schema is None:
        return None
    try:
        return _STATE["compiler"].compile_json_schema(json.dumps(schema), any_whitespace=False, strict_mode=True)
    except Exception as ex:  # answered freely then, and llm.ask fits the answer to the schema
        print(f"chat model: answering without the schema constraint ({str(ex)[:200]})", flush=True)
        return None


def _release_buffers(mx):
    # Long queues can visit hundreds of different sequence lengths. Reuse a
    # small cache between requests, then return idle pages to other models.
    if _QUEUE.empty() or mx.get_cache_memory() > 512 * 2**20:
        mx.clear_cache()


def _sampling(schema):
    from kakapo.runtime.model_options import chat_settings

    values = chat_settings(config.workspace(), _STATE.get("path")) if schema is None else {}
    sampling = {}
    if values.get("temperature"):
        # JSON may encode whole-valued sliders as integers. Transformers requires floats.
        sampling = {k: float(values[k]) for k in ("temperature", "top_p", "min_p") if values.get(k)}
        if values.get("top_k"):
            sampling["top_k"] = values["top_k"]
    _STATE["used_options"] = list(sampling)
    return sampling


def _torch_sampling(schema=None):
    values = _sampling(schema)
    if not values:
        return {"do_sample": False}
    # Transformers inherits omitted cutoffs from the checkpoint. Studio's zero means disabled.
    return {"do_sample": True, "top_p": 1.0, "top_k": 0, "min_p": None, **values}


def _sampler(schema=None):
    values = _sampling(schema)
    if not values:
        return None
    from mlx_lm.sample_utils import make_sampler

    return make_sampler(temp=values["temperature"], top_p=values.get("top_p", 0), top_k=values.get("top_k", 0),
                        min_p=values.get("min_p", 0))


def _public_text(tokenizer, prefix, tokens):
    """Unconstrained generation can contain private channels, including a text-only model test."""
    try:
        response = response_parser.Response(tokenizer, prefix, None)
        for token in tokens:
            response.feed(token)
        return model_stream.visible(response.finish()["content"]).strip()
    except Exception:
        raise ValueError("Cannot read a public reply from this model. Check the runtime version.") from None


def _answer_mlx(prompt, schema, max_tokens, deadline):
    import mlx.core as mx
    from mlx_lm.generate import generate_step

    model, tokenizer = _STATE["model"], _STATE["tokenizer"]
    ids = tokenizer.apply_chat_template([{"role": "user", "content": prompt}], add_generation_prompt=True, enable_thinking=False)
    grammar = _grammar(schema)
    masks = [_Mask(grammar, grammar.tokenizer_info.vocab_size, len(ids))] if grammar else None
    out = []
    # Constrained JSON is already the requested schema. With a channel template and no
    # grammar, wait for a parsed answer before letting any text leave the runtime.
    parse = grammar is None and response_parser.declared(tokenizer)
    prose = None if parse else model_stream.answer(tokenizer=tokenizer)
    try:
        sampler = _sampler(schema) or (lambda logprobs: mx.argmax(logprobs, axis=-1))
        for token, _ in generate_step(mx.array(ids), model, max_tokens=max_tokens, sampler=sampler, logits_processors=masks):
            cancellation.checkpoint()
            if token in _STATE["eos"]:
                break
            out.append(token)
            if prose is not None:
                prose.token(token)
            if time.time() > deadline:
                raise TimeoutError(f"the chat model did not finish its answer in time ({len(out)} tokens so far)")
    except BaseException:
        if prose is not None:
            prose.discard()
        raise
    finally:
        _release_buffers(mx)
    text = _public_text(tokenizer, ids, out) if parse else tokenizer.decode(out)
    if prose is not None:
        prose.settle(text)
    return text, {"prompt_tokens": len(ids), "completion_tokens": len(out)}


class _TorchMask:
    """The same for transformers' generate(). It asks xgrammar for its plain PyTorch operation, which every system has:
    xgrammar's own processor needs Triton on an NVIDIA GPU, and Triton has no Windows build."""

    def __init__(self, grammar, prompt_tokens):
        import xgrammar

        self.matcher = xgrammar.GrammarMatcher(grammar)
        self.bitmask = xgrammar.allocate_token_bitmask(1, grammar.tokenizer_info.vocab_size)
        self.apply, self.seen = xgrammar.apply_token_bitmask_inplace, prompt_tokens

    def __call__(self, input_ids, scores):
        for t in input_ids[0, self.seen:].tolist():
            if not self.matcher.is_terminated():
                self.matcher.accept_token(t)
        self.seen = input_ids.shape[1]
        if not self.matcher.is_terminated():
            self.matcher.fill_next_token_bitmask(self.bitmask)
            self.apply(scores, self.bitmask.to(scores.device), backend="cpu" if scores.device.type == "cpu" else "torch_native")
        return scores


def _answer_torch(prompt, schema, max_tokens, deadline):
    import torch
    from transformers import StoppingCriteria

    model, tokenizer, eos = _STATE["model"], _STATE["tokenizer"], list(_STATE["eos"])
    asked = tokenizer.apply_chat_template([{"role": "user", "content": prompt}], add_generation_prompt=True, enable_thinking=False,
                                          return_tensors="pt", return_dict=True).to(model.device)
    n, grammar = asked["input_ids"].shape[1], _grammar(schema)
    # Constrained JSON is already the requested schema. With a channel template and no
    # grammar, wait for a parsed answer before letting any text leave the runtime.
    parse = grammar is None and response_parser.declared(tokenizer)
    prose = None if parse else model_stream.answer(tokenizer=tokenizer)
    seen = [n]

    class Late(StoppingCriteria):
        def __call__(self, input_ids, scores, **kw):
            cancellation.checkpoint()
            if prose is not None:  # the tokens generated since the last step; reading them changes nothing
                try:
                    for token in input_ids[0, seen[0]:].tolist():
                        if token not in eos:
                            prose.token(token)
                    seen[0] = input_ids.shape[1]
                except Exception:
                    prose.discard()
            return time.time() > deadline

    try:
        with torch.inference_mode():
            got = model.generate(**asked, max_new_tokens=max_tokens, **_torch_sampling(schema), eos_token_id=eos, pad_token_id=eos[0], stopping_criteria=[Late()],
                                 logits_processor=[_TorchMask(grammar, n)] if grammar else None)[0, n:].tolist()
        ended = bool(got) and got[-1] in eos
        out = got[:-1] if ended else got
        if not ended and time.time() > deadline:
            raise TimeoutError(f"the chat model did not finish its answer in time ({len(out)} tokens so far)")
    except BaseException:
        if prose is not None:
            prose.discard()
        raise
    text = _public_text(tokenizer, asked["input_ids"][0].tolist(), got) if parse else tokenizer.decode(out)
    if prose is not None:
        prose.settle(text)
    return text, {"prompt_tokens": n, "completion_tokens": len(out)}


def _answer(prompt, schema, max_tokens, deadline):
    return (_answer_mlx if _STATE["engine"] == "mlx" else _answer_torch)(prompt, schema, max_tokens, deadline)


def features(path, prepare, *, expected=None):
    """Read selected token states in the same queue as generation. Only CPU arrays leave it."""
    def work():
        import mlx.core as mx
        import numpy as np

        _load(path, expected)
        if _STATE["engine"] == "worker":
            return None  # a text worker does not expose hidden states
        encode = _STATE["tokenizer"].encode
        tokens, positions = prepare(lambda text: encode(text, add_special_tokens=False))
        if not positions or len(tokens) > 4096:
            return None
        try:
            states = _STATE["model"].model(mx.array([tokens]))
            wanted = states[0, mx.array(positions)].astype(mx.float32)
            return np.array(wanted, copy=True)
        finally:
            _release_buffers(mx)

    LAST_USED["t"] = time.time()
    try:
        return _run(work)
    finally:
        LAST_USED["t"] = time.time()


def _calls_tools(tokenizer):
    """Native function chat: MLX-LM's own tool parser, or a response template that declares tool calls
    (response_parser), which a tokenizer can have when MLX-LM does not recognise its tool format."""
    if getattr(tokenizer, "has_tool_calling", False):
        return True
    return response_parser.supports_tools(tokenizer)


def _complete_loaded(prompt, schema, max_tokens, deadline, tools, thinking):
    _STATE["used_options"] = []
    if _STATE["engine"] == "worker":
        from kakapo.runtime import chat_client

        return chat_client.complete(_STATE["model"], prompt, schema, max_tokens, deadline, tools, thinking)
    if tools is not None:
        if _STATE["engine"] != "mlx" or not _calls_tools(_STATE["tokenizer"]):
            return NotImplemented
        import mlx.core as mx

        from kakapo import llm_functions

        try:
            sampler = _sampler()
            result = llm_functions.chat(_STATE["model"], _STATE["tokenizer"], prompt, tools, max_tokens, deadline, thinking,
                                        **({"sampler": sampler} if sampler else {}))
            if result is not NotImplemented and _STATE.get("path"):
                from kakapo.runtime import chat_options

                supported = chat_options.fields(_STATE["path"])
                if thinking in supported.get("reasoning_effort", {}).get("enum", ()):
                    _STATE["used_options"].append("reasoning_effort")
                if "response_tokens" in supported and 512 <= max_tokens <= chat_options.MAX_RESPONSE:
                    _STATE["used_options"].append("response_tokens")
            return result
        finally:
            _release_buffers(mx)
    return _answer(prompt, schema, max_tokens, deadline)


def complete(prompt, schema, max_tokens=800, timeout=1200, *, path=None, expected=None, tools=None, thinking=False):
    """Return text and usage, or an assistant message for a native function request.

    Both paths load on first use and run on the same serialized model thread.
    Unsupported templates decline before generating any tokens.
    """
    path = config.llm_path() if path is None else Path(path)
    why = problem(path)
    if why:
        raise Unavailable(why)
    LAST_USED["t"] = time.time()
    deadline = time.time() + timeout

    def work():
        cancellation.checkpoint()
        if expected is None:
            _load(path)
        else:
            _load(path, expected)
        cancellation.checkpoint()
        result = _complete_loaded(prompt, schema, max_tokens, deadline, tools, thinking)
        cut_off = isinstance(result, tuple) and result[1].get("completion_tokens", 0) >= max_tokens
        if not cut_off and (evidence := _STATE.get("evidence")):
            evidence.observe_reply(result, tools, _STATE.get("used_options", ()))
        return result

    out = _run(work)
    LAST_USED["t"] = time.time()
    return out


LISTEN_SECONDS = 180


def _listen_worker(path, expected, samples, checks):
    from kakapo.runtime import chat_client

    scores = chat_client.listen(_STATE["model"], samples, checks, time.time() + LISTEN_SECONDS)
    if scores is NotImplemented:
        raise Unavailable("This runtime version cannot listen to the selected reviewer.")
    if director_profile.identity(path) != expected:
        raise Unavailable("The selected reviewer changed.")
    return scores


def listen(path, expected, samples, checks):
    """Use the pinned local language model and its audio tower on the same serial MLX worker.

    A model on a managed runtime version listens in its worker first (chat_listen: Studio's verified adapter with the
    worker's model, or that environment's own audio input), unless that version's listening check already answered
    unsupported or failed. When the worker cannot listen, a model with Studio's verified adapter falls back to Studio's
    own process (the bundled path, unchanged); any other model raises Unavailable, so the Reviewer reports listening
    missing, never a guess. Stopping and deadlines are never retried on the fallback."""
    from kakapo import cancellation, moss_audio
    from kakapo.runtime import chat_runtimes, runtime_manager

    def work():
        if expected is None or director_profile.identity(path) != expected:
            raise Unavailable("The selected reviewer changed.")
        tag = moss_audio.metadata(path)
        runtime = chat_runtimes.label(path)
        managed = bool(runtime and chat_runtimes.isolated(runtime, path))
        if not tag and not managed:
            raise Unavailable("No compatible local audio encoder.")
        if tag:
            moss_audio.verify(path, tag)
            moss_audio.verify(path, tag, audio=True)
        known = runtime_manager.listening_result(runtime, path) if managed and runtime in runtime_manager.CATALOG else None
        loaded_here = False
        if managed and (not tag or known not in ("unsupported", "failed")):
            _load(path, expected)
            loaded_here = _STATE["engine"] == "mlx"
            if _STATE["engine"] == "worker":
                try:
                    return _listen_worker(path, expected, samples, checks)
                except (cancellation.Stopped, TimeoutError):
                    raise
                except (Unavailable, RuntimeError, OSError, ValueError) as exc:
                    if not tag:
                        raise
                    print(f"{runtime} worker could not listen ({str(exc)[:200]})", flush=True)
        if not tag:  # its version would not start and this load fell back to Studio's process, which cannot listen
            raise Unavailable("No compatible local audio encoder.")
        cancellation.checkpoint()
        if not managed:
            _load(path, expected)
        elif not loaded_here:
            if not runtime_manager.in_process_listens(path):
                raise Unavailable("This runtime cannot listen to this model. Choose a compatible version under Runtimes.")
            _load(path, expected, bundled=True)
        import mlx.core as mx

        try:
            if _STATE.get("audio_encoder") is None:
                _STATE["audio_encoder"] = moss_audio.Tower(_STATE["path"])
            encoded = _STATE["audio_encoder"].encode(samples)
            scores = {key: moss_audio.logits(_STATE["model"], _STATE["tokenizer"], text, encoded, letters)
                      for key, (text, letters) in checks.items()}
            if director_profile.identity(path) != expected:
                raise Unavailable("The selected reviewer changed.")
            return scores
        finally:
            _release_buffers(mx)

    LAST_USED["t"] = time.time()
    try:
        return _run(work)
    finally:
        LAST_USED["t"] = time.time()
