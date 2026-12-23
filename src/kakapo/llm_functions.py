"""Local function calling through MLX-LM's own chat template, state machine and tool parser."""
from __future__ import annotations

import json
import threading
import time
import weakref
from copy import deepcopy

from kakapo import model_stream, response_parser

# Reuse the KV cache of a prompt prefix across the steps of one agent turn, as mlx-lm's own
# server does. A few prefixes per loaded model, bounded in bytes. Entries never outlive the model.
MAX_CACHED_PROMPTS = 4
MAX_CACHE_BYTES = 2 << 30
_CACHES: dict = {}
_CACHE_LOCK = threading.Lock()
_SHELVES: dict = {}  # id(model) -> (weak reference, saved_prefixes.Shelf): the system turns kept across loads


def assistant_message(result):
    """Validate the original provider envelope before normalizing fields."""
    if hasattr(result, "model_dump"):
        result = result.model_dump(exclude_none=True, mode="json")
    if isinstance(result, dict) and "choices" in result:
        choices = result["choices"]
        if (not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict)
                or choices[0].get("finish_reason") not in {"stop", "tool_calls"}):
            raise ValueError("Incomplete assistant response")
        result = choices[0].get("message")
    if (not isinstance(result, dict) or result.get("role") != "assistant" or result.get("function_call")
            or result.get("refusal")):
        raise ValueError("Expected an assistant message")
    return result


class InvalidCall(ValueError):
    """The local tokenizer could not decode a complete tool proposal."""


class RepeatedReasoning(InvalidCall):
    """No part of a stalled response can be used as a decision."""


class Unfinished(ValueError):
    """The model ran out of room before it finished reasoning or its call. Nothing was proposed."""


def _template_messages(messages):
    """Transformers chat templates expect objects where Chat Completions uses JSON strings."""
    messages = deepcopy(messages)
    for message in messages:
        for call in message.get("tool_calls", ()):
            function = call["function"]
            if isinstance(function["arguments"], str):
                args = json.loads(function["arguments"])
                # A template may interpolate a search string directly. Keep
                # delimiters escaped even after converting to an object.
                escaped = json.dumps(args).replace("<", r"\\u003c").replace(">", r"\\u003e")
                function["arguments"] = json.loads(escaped)
    return messages


def _response(machine, tokenizer, tools, initial, text):
    if hasattr(machine, "reader"):
        reader = machine.reader(state=initial)
        delta = reader.feed(text)
        # MLX-LM's finish() closes even an unterminated call. Check first.
        end = reader._state
        delta += reader.finish()
        parts = [("normal", delta.content), *(("tool", raw) for raw in delta.tool_calls)]
        tail = ""
    else:
        state, parts = machine.split(machine.make_state(initial), text)
        _, tail, end = machine.flush(state)
    if end == "reasoning" or end == "tool" and tokenizer.tool_call_end:
        raise Unfinished("Incomplete assistant message")
    content, calls = [], []
    for i, (kind, segment) in enumerate(parts):
        if i == len(parts) - 1:
            segment += tail
        if kind == "normal":
            content.append(segment)
        elif kind == "tool":
            # A single invalid call invalidates the *whole* proposal. Never
            # silently drop one step from a batch and propose the others.
            try:
                parsed = tokenizer.tool_parser(segment, tools)
            except Exception as exc:
                raise InvalidCall("The model produced an invalid function call") from exc
            functions = parsed if isinstance(parsed, list) else [parsed]
            if not functions or any(not isinstance(fn, dict) for fn in functions):
                raise InvalidCall("Expected a function call")
            for fn in functions:
                calls.append(dict(type="function", function={k: v for k, v in fn.items() if k != "id"}))
    # The runtime's machine has set reasoning and calls apart; the shared policy reads the rest, as the stream does.
    return dict(role="assistant", content=model_stream.visible("".join(content)).strip(), tool_calls=calls)


class _Normal:
    """The normal (visible) text in each new chunk, by the runtime's incremental reader or its text state machine.
    None once it cannot follow the text: the stream stops there, and the answer does not change."""

    def __init__(self, machine, initial):
        self.machine, self.reader, self.state = machine, None, None
        try:
            if hasattr(machine, "reader"):
                self.reader = machine.reader(state=initial)
            else:
                self.state = machine.make_state(initial)
        except Exception:
            self.machine = None

    def __call__(self, text):
        if self.machine is None:
            return None
        try:
            if self.reader is not None:
                content = getattr(self.reader.feed(text), "content", "")
                return content if isinstance(content, str) else ""
            self.state, segments = self.machine.split(self.state, text)
            return "".join(segment for kind, segment in segments if kind == "normal" and isinstance(segment, str))
        except Exception:
            self.machine = None
            return None


def _stalled(tokenizer, chunks):
    """Catch a decoder looping over control markers. Repeated lyrics remain valid."""
    marker = getattr(tokenizer, "think_start", None)
    if not marker:
        return False
    window = "".join(chunks[-128:])
    if window.count(marker) < 9:
        return False
    cycles = window.rsplit(marker, 9)[1:-1]
    return len(set(cycles)) == 1


def _repeating_reasoning(machine, initial, chunks):
    """Require a long, exactly periodic suffix entirely within private reasoning.

    A repeat in an answer, script, lyric or function argument is valid. Ask
    the runtime's tokenizer-aware reader only after finding a candidate.
    """
    if len(chunks) < 1024 or not hasattr(machine, "reader"):
        return False
    # At least eight exact cycles covering at least 1024 decoding steps.
    # Bound the search independently of the model's context and output budget.
    for period in range(1, min(len(chunks), 4096) // 8 + 1):
        if chunks[-1] != chunks[-1 - period]:
            continue
        span = max(1024, 8 * period)
        if chunks[-span:-period] != chunks[period - span:]:
            continue
        reader = machine.reader(state=initial)
        reader.feed("".join(chunks[:-span]))
        text = "".join(chunks[-span:])
        return bool(text) and getattr(reader.feed(text), "reasoning", None) == text
    return False


def _prompt_cache(model):
    """The prefix cache of the loaded chat model, or None when the runtime cannot cache."""
    if model is None:
        return None
    try:
        from mlx_lm.models.cache import LRUPromptCache
    except ImportError:
        return None
    with _CACHE_LOCK:
        held = _CACHES.get(id(model))
        if held and held[0]() is model:
            return held[1]
        try:
            ref = weakref.ref(model)
        except TypeError:
            return None
        store = LRUPromptCache(MAX_CACHED_PROMPTS, MAX_CACHE_BYTES)
        _CACHES.clear()  # One chat model is loaded at a time. Drop every other model's entries.
        _CACHES[id(model)] = ref, store
        return store


def keep_prefixes(model, shelf):
    """Restore and save `model`'s prefilled system turn with `shelf` (a saved_prefixes.Shelf), or stop with None."""
    with _CACHE_LOCK:
        _SHELVES.clear()  # one chat model is loaded at a time
        if shelf is not None:
            try:
                _SHELVES[id(model)] = weakref.ref(model), shelf
            except TypeError:
                return  # _prompt_cache also skips models that do not support weak references


def _shelf(model):
    with _CACHE_LOCK:
        held = _SHELVES.get(id(model))
        return held[1] if held and held[0]() is model else None


def _system_turn(tokenizer, messages, tools, options, tokens):
    """How many leading `tokens` hold only the system turn: Studio's instructions and the function definitions, up to
    where the user's first message begins. Found by rendering the system turn before two different placeholder
    messages, so no user, history or project text can be part of it. 0 when there is no system turn."""
    first = _template_messages(messages[:1])
    if not first or first[0].get("role") != "system":
        return 0
    a, b = (tokenizer.apply_chat_template([*first, dict(role="user", content=text)], tools=tools or None,
                                          add_generation_prompt=False, **options) for text in ("a", "b"))
    if not isinstance(a, (list, tuple)) or not isinstance(b, (list, tuple)):
        return 0
    head = 0
    for x, y, z in zip(a, b, tokens):
        if not x == y == z:
            break
        head += 1
    return head


def _restore(shelf, model, store, tokens):
    """Seed an empty prefix cache with the saved system turn closest to `tokens`. Failure only costs the prefill."""
    try:
        if len(store):
            return
        restored = shelf.restore(model, tokens)
        if restored:
            store.insert_cache("chat", restored[0], restored[1])
    except Exception:  # noqa: BLE001 - a saved prefix is an optimization, never a reason to fail the request
        return


def _save(shelf, tokenizer, messages, tools, options, tokens, cache):
    try:
        if not shelf.serves(tokens):  # cheap, and true for nearly every request once a prefix is saved
            head = _system_turn(tokenizer, messages, tools, options, tokens)
            if head:
                shelf.keep(cache, tokens, head)
    except Exception:  # noqa: BLE001
        pass


def _prefill_checks(deadline):
    """Stop between prefill chunks too: a cold prompt of thousands of tokens prefills for seconds before the first
    token. {} when this mlx-lm cannot report prefill progress."""
    import inspect
    import sys

    from kakapo import cancellation

    step = getattr(sys.modules.get("mlx_lm.generate"), "generate_step", None)
    try:
        if step is None or "prompt_progress_callback" not in inspect.signature(step).parameters:
            return {}
    except (TypeError, ValueError):
        return {}

    def check(*_):
        cancellation.checkpoint()
        if time.time() > deadline:
            raise TimeoutError("The chat model did not finish its function response in time")

    return {"prompt_progress_callback": check}


def _cached(model, store, tokens):
    """The KV cache for the longest stored prefix and the tokens still to process."""
    from mlx_lm.models.cache import can_trim_prompt_cache, make_prompt_cache, trim_prompt_cache

    cache, rest = store.fetch_nearest_cache("chat", tokens)
    if cache is not None and not rest:
        # An identical prompt: process its last token again so generation has logits to start from.
        if can_trim_prompt_cache(cache):
            trim_prompt_cache(cache, 1)
            rest = tokens[-1:]
        else:
            cache, rest = None, tokens
    return (cache if cache is not None else make_prompt_cache(model)), list(rest)


def chat(model, tokenizer, messages, tools, max_tokens, deadline, thinking=False, *, sampler=None):
    try:
        from mlx_lm.generate import TextStateMachine, stream_generate
    except ImportError:  # Older optional MLX runtimes still support schema chat.
        return NotImplemented
    from kakapo import cancellation
    from kakapo.runtime.chat_options import template_options

    cancellation.checkpoint()
    declared = response_parser.declared(tokenizer)
    if declared and tools and not response_parser.supports_tools(tokenizer):
        return NotImplemented
    if not declared and not callable(tokenizer.tool_parser):
        return NotImplemented
    template = template_options(thinking, getattr(tokenizer, "chat_template", None))
    prompt = tokenizer.apply_chat_template(_template_messages(messages), tools=tools or None,
                                           add_generation_prompt=True, **template)
    parser = machine = initial = None
    if declared:
        try:
            parser = response_parser.Response(tokenizer, prompt, tools)
        except Exception:
            raise InvalidCall("The runtime cannot read this model’s response format. Update the runtime.") from None
    else:
        initial = "normal"
        if tokenizer.has_thinking and tokenizer.rfind_think_start(prompt) > tokenizer.rfind_think_end(prompt):
            initial = "reasoning"
        if hasattr(TextStateMachine, "from_tokenizer"):
            machine = TextStateMachine.from_tokenizer(tokenizer)
        else:
            from mlx_lm.generate import make_text_state_machine

            machine = make_text_state_machine(tokenizer)
        initial = tokenizer.response_initial_state or initial
    tokens = list(prompt) if isinstance(prompt, (list, tuple)) and prompt else None
    store = _prompt_cache(model) if tokens else None
    shelf = _shelf(model) if store is not None else None
    options = {"sampler": sampler} if sampler else {}
    options.update(_prefill_checks(deadline))
    feed = prompt
    if store is not None:
        if shelf is not None:
            _restore(shelf, model, store, tokens)
        options["prompt_cache"], feed = _cached(model, store, tokens)
    parts, generated = [], []
    # A declared template owns both the live stream and final reply. Never fall back
    # to raw text when it fails. Older tokenizers still use MLX's state machine.
    visible = model_stream.reply()
    normal = _Normal(machine, initial) if visible is not None and parser is None else None
    try:
        for output in stream_generate(model, tokenizer, feed, max_tokens=max_tokens, **options):
            cancellation.checkpoint()
            if time.time() > deadline:
                raise TimeoutError("The chat model did not finish its function response in time")
            parts.append(output.text)
            generated.append(getattr(output, "token", None))
            if parser is not None:
                try:
                    shown = parser.feed(output.token)
                except Exception:
                    raise InvalidCall("Cannot parse the model’s response") from None
                if visible is not None:
                    visible.feed(shown)
            elif normal is not None:
                shown = normal(output.text)
                if shown is None:
                    visible.discard()
                    normal = None
                else:
                    visible.feed(shown)
            if len(parts) % 64 == 0 and _stalled(tokenizer, parts):
                # A longer budget won't fix an identical control sequence.
                # Let the bounded tool loop correct it. Never run a prefix.
                raise InvalidCall("Repeated model control sequence")
            if output.finish_reason == "stop":
                if store is not None and None not in generated:
                    # The cache now holds the prompt and this answer. The next step's prompt extends it.
                    store.insert_cache("chat", tokens + generated, options["prompt_cache"])
                    if shelf is not None:
                        _save(shelf, tokenizer, messages, tools, template, tokens, options["prompt_cache"])
                if parser is not None:
                    try:
                        result = parser.finish()
                    except Exception:
                        raise InvalidCall("Invalid or incomplete assistant response") from None
                    result["content"] = model_stream.visible(result["content"]).strip()
                else:
                    result = _response(machine, tokenizer, tools, initial, "".join(parts))
                if visible is not None:
                    # Text that comes with a function call is not shown by the host: it was not used.
                    visible.end(result["content"], used=not result["tool_calls"])
                return result
            if len(parts) % 128 == 0 and _repeating_reasoning(machine, initial, parts):
                raise RepeatedReasoning("The model repeated an unfinished response")
        raise Unfinished("The chat model did not finish its function response")
    except BaseException:
        if visible is not None:
            visible.discard()
        raise
