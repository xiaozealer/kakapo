"""The chat model of the text steps: load on demand, answers constrained to a JSON schema, unload.

One model answers every text step: splitting a text into lines with their speakers, the story summary, the director's
words, sheets and clip choices, planning an edit from a note, casting, voice cards and tagging a bank. The studio's own
model is a small one fine-tuned on these steps (Kakapo Director 0.8B or 2B); a newer checkpoint is used by putting
its folder next to the one in use and choosing it under Models (config.llm_path()).

Where the model runs:
- the chat model in use is the folder of one of the studio's bundled chat plugins (Kakapo Director 0.8B or 2B):
  every request goes to that plugin's worker (chat/1, services/steps.py), a process of its own that runs llm_builtin
  there; the model is never loaded in this process. When that worker cannot answer here (the plugin is not set up, or
  its worker cannot start), the request fails with the user's sentence (llm_builtin.Unavailable, steps.sentence).
- a chat/1 plugin you added answers instead when the workspace's setting names it for the chat step
  (steps.choose("chat", id)): it is asked whatever folder is chosen under Models, which it does not use (the chosen
  folder's problems are not its own, and loaded_path() is None); when it cannot answer here, the same sentence.
- a chat model in a folder of the user's own (chosen under Models, not a bundled plugin's folder) uses llm_builtin.
  It resolves the runtime and holds one memory slot, including when it owns an isolated language worker.
Either way ask() gets the same (text, usage) back and does the same repair, retries and counting.

On the worker:
- requests from several threads queue (the steps pool makes one run at a time, as llm_builtin's model thread does);
- timeout: a request still waiting for its turn when its time is up is not sent (TimeoutError: llm_builtin counts the
  wait too); one being answered is bounded by the worker's own limit (1200 s, the default every caller uses);
- a schema xgrammar cannot express, and an answer cut off by max_tokens, behave as in this process (the worker is
  llm_builtin);
- a stop cancels the run, also while the worker answers (steps.run's stop signal); the Director stops at its next
  token and its model thread is free at once; any streamed text is discarded;
- the worker is a memory resident named by the plugin's id (runtime/pool.py); the studio's "llm" resident is the model
  in this process only, so a model is never counted twice.
In a pipeline process (buildbank, tag) the same holds with a worker of that process's own, stopped when it ends."""
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from kakapo import activity, config, director_profile, llm_builtin, model_stream

STATS = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "secs": 0.0}
_stats = threading.Lock()  # ask() is called from several threads at once (together)


_WORKERS = {}  # plugin id -> the chat plugin whose worker this module has used (unload() stops them)


def selection_identity():
    """Stable across folder aliases. A named chat worker is independent of the folder picker."""
    from kakapo.services import steps

    if plugin := steps.chosen("chat"):
        return "plugin", plugin
    return "folder", director_profile.identity(config.llm_path())


def assistant_identity():
    """What was chosen to hold the assistant's conversation, or None while it follows the chat model."""
    from kakapo import llm_providers

    return llm_providers.identity()


def assistant_label():
    """The name of the model chosen to hold the conversation, or "" while it follows the chat model."""
    from kakapo import llm_providers

    return llm_providers.label()


def assistant_completion(project):
    """Pin whatever was chosen to hold the assistant's conversation, if this project may run it.

    A general model can call tools here while the chat model keeps the steps it was
    trained for. None leaves the conversation with the chat model. llm_providers lists
    the kinds of model that can be chosen.
    """
    from kakapo import llm_providers

    return llm_providers.completion(project)


def _wanted() -> bool:
    """Whether a plugin answers the chat step here: the setting names one, or the chosen folder is a bundled chat
    plugin's. False: a folder of the user's own, run in this process."""
    from kakapo.services import steps

    return bool(steps.chosen("chat")) or steps.default("chat") is not None


def _plugin():
    """The chat plugin whose worker answers the requests, or None for a folder of the user's own (run in this process).
    Raises llm_builtin.Unavailable, with the user's sentence, when a plugin should answer and none can here."""
    from kakapo.services import steps

    try:
        p = steps.plugin("chat")
        if p is not None or not _wanted():
            return p
    except Exception as ex:  # the plugins could not be read here
        raise llm_builtin.Unavailable(f"the chat model's plugin cannot be read here ({ex})") from ex
    raise llm_builtin.Unavailable(steps.sentence("chat"))


def _where():
    """(the plugin that answers or would answer, or None; whether a plugin answers at all), for the questions that must
    not fail: ready(), loaded_path(), room()."""
    from kakapo.services import steps

    try:
        return steps.plugin("chat") or steps.candidate("chat"), _wanted()
    except Exception:
        return None, False


def _of_folder(p) -> bool:
    """Whether the plugin is the chosen chat model's folder (a bundled Director), not one named in the step's setting."""
    from kakapo.services import steps

    d = steps.default("chat")
    return d is not None and d.id == p.id


def _problem(p) -> str:
    """What keeps the chat model from answering, as llm_builtin.problem says it for the chosen folder; "" for a plugin
    of its own (named for the step), which says its own problems when its worker starts."""
    return llm_builtin.problem() if _of_folder(p) else ""


def _on_worker(p, prompt, schema, max_tokens, timeout):
    """One request on the plugin's worker -> (text, usage), as llm_builtin.complete returns them. llm_builtin.Unavailable,
    with the user's sentence, when the worker cannot start (nothing was asked)."""
    from kakapo import cancellation
    from kakapo.runtime import protocol
    from kakapo.services import steps

    cancellation.checkpoint()
    deadline = time.time() + timeout
    _WORKERS[p.id] = p
    item = {"key": "q", "prompt": prompt, "schema": schema, "max_tokens": int(max_tokens)}
    # During a run: a real load is a step, and a declared prose field is asked of the worker as it is written
    # (chat/1 `prose`; a worker that does not stream ignores it and the answer arrives whole).
    stream = model_stream.answer(decoded=True)
    if stream is not None:
        item["prose"] = stream.name
    stop = cancellation.current()  # Stop reaches the worker while it answers, not only while the request waits
    listener = _Listener(p.name, stream, stop) if activity.current() is not None else None
    try:
        got = steps.run("chat", [item], should_stop=lambda: cancellation.stopped() or time.time() > deadline, plugin_=p,
                        **({"listener": listener} if listener is not None else {}),
                        **({"stop": stop} if stop is not None else {}))[0]
        if not got.get("ok"):
            raise RuntimeError((got.get("error") or {}).get("message") or "the chat model's worker did not answer")
    except steps.Unavailable as ex:
        _discard(stream)
        raise llm_builtin.Unavailable(str(ex)) from None
    except protocol.Cancelled:
        _discard(stream)
        cancellation.checkpoint()
        if time.time() > deadline:
            raise TimeoutError("the chat model did not answer in time (the request waited for its turn)") from None
        raise
    except BaseException:
        _discard(stream)
        raise
    u = got.get("usage") or {}
    text = got.get("text", "")
    if stream is not None:
        stream.settle(text)  # kept only when it is exactly the answer's field
    return text, {"prompt_tokens": int(u.get("prompt_tokens", 0)), "completion_tokens": int(u.get("completion_tokens", 0))}


def _discard(stream):
    if stream is not None:
        stream.discard()


class _Listener:
    """What a chat worker reports during an activity run: its real model load as a step (labelled with the plugin's
    name; its stage names reach the step, its fractions do not, as nothing says they are measured) and the decoded
    prose of the answer."""

    def __init__(self, name, stream, stop=None):
        self.name, self.stream, self.stop, self._step = name, stream, stop, None

    @contextmanager
    def loading(self):
        with activity.step("load", "chat_model", label=self.name, cancelable=False) as step:
            self._step = step
            try:
                yield
            finally:
                self._step = None

    def progress(self, frac, stage):
        if self._step is not None and isinstance(stage, str) and stage:
            self._step.progress(stage=stage)

    def text(self, item, text):
        if self.stop is not None and self.stop.is_set():
            return  # stopped: the run is being cancelled and its text is discarded
        if self.stream is not None and item in (None, 0):
            self.stream.feed(text)


def complete(prompt, schema, max_tokens=800, timeout=1200):
    """One user message -> (the answer's text, {"prompt_tokens", "completion_tokens"}), as llm_builtin.complete: on the
    chat plugin's worker, or in this process for a folder of the user's own. llm_builtin.Unavailable when there is no
    model to ask (its message is the sentence for the user)."""
    p = _plugin()
    if p is None:
        return llm_builtin.complete(prompt, schema, max_tokens, timeout)
    why = _problem(p)  # the same reason, the same error, as in this process
    if why:
        raise llm_builtin.Unavailable(why)
    return _on_worker(p, prompt, schema, max_tokens, timeout)


class _FolderCompletion:
    """Use the same pinned model and memory reservation for text and feature requests."""

    def __init__(self, folder):
        self.folder = folder.resolve()
        self.identity = director_profile.identity(self.folder)

    def _reserve(self):
        from kakapo import memory

        if not llm_builtin.loaded_for(self.folder):
            if director_profile.identity(self.folder) != self.identity:
                raise llm_builtin.Unavailable("the selected chat model changed or is incomplete")
            memory.make_room("llm", llm_builtin.need_gb(self.folder), wait=True)

    def __call__(self, prompt, schema, *, max_tokens):
        self._reserve()
        return llm_builtin.complete(prompt, schema, max_tokens, timeout=120, path=self.folder, expected=self.identity)

    def listen(self, samples, checks):
        self._reserve()
        return llm_builtin.listen(self.folder, self.identity, samples, checks)

    def tool_chat(self, *, messages, tools):
        """Use the pinned folder's native template if its runtime can parse function calls."""
        if not llm_builtin.capabilities().native_tools:
            return NotImplemented
        self._reserve()
        from kakapo import llm_functions
        from kakapo.runtime import chat_options, model_options

        settings = model_options.assistant_settings(config.workspace(), self.folder)
        effort = settings.get("reasoning_effort")
        # The budget includes private reasoning and a complete structured answer.
        # Never switch reasoning off silently or submit an incomplete prefix.
        limit = settings.get("response_tokens", 8192 if effort not in (None, "off") else 4096)

        def ask(tokens):
            return llm_builtin.complete(messages, None, tokens, timeout=max(120, tokens // 16),
                                        path=self.folder, expected=self.identity, tools=tools, thinking=effort)

        try:
            return ask(limit)
        except llm_functions.Unfinished:
            if "response_tokens" in settings or limit >= chat_options.MAX_RESPONSE:
                raise
            return ask(min(2 * limit, chat_options.MAX_RESPONSE))

    def features(self, prepare):
        if not llm_builtin.capabilities().hidden_states:
            return None
        self._reserve()
        return llm_builtin.features(self.folder, prepare, expected=self.identity)


def local_completion(project):
    """Pin the selected local chat implementation for a multi-pass project request.

    No loading during discovery. A folder without a manifest has no verified
    licence. A worker is eligible only if it can run offline under the project's
    policy. Changing settings during a request cannot redirect a later prompt.
    """
    from kakapo.services import steps

    try:
        plugin = _plugin()
    except llm_builtin.Unavailable:
        return None
    chosen = steps.chosen("chat")
    if chosen and (not plugin or plugin.id != chosen):
        return None
    if plugin is None:
        path = config.llm_path()
        if project.policy != "personal" or path is None or llm_builtin.problem(path):
            return None
        return _FolderCompletion(path)

    if not worker_allowed(plugin, project) or _problem(plugin):
        return None
    return worker_completion(plugin)


def reviewer_completion(project):
    """One pinned provider for measured evidence and, with a verified audio adapter, listening."""
    path = config.reviewer_chosen()
    if path is None:
        return local_completion(project)
    from kakapo.llm_providers import Folder

    return Folder.completion(str(path), project)


def can_listen(path):
    """An ordinary chat tokenizer has no audio input. Advertise listening only where it was verified: Studio's verified
    local adapter (in Studio's process, or in the worker of the managed version the model runs on, with Studio's process
    as its fallback), or a managed version whose listening check passed on this model (runtime_manager.listens: the
    environment's own audio input)."""
    from kakapo import moss_audio
    from kakapo.runtime import chat_runtimes, runtime_manager

    if not llm_builtin.capabilities().listening or llm_builtin.problem(path):
        return False
    runtime = chat_runtimes.label(path)
    if runtime in runtime_manager.CATALOG and chat_runtimes.isolated(runtime, path):
        if runtime_manager.listens(runtime, path):
            return True
        if runtime_manager.listening_result(runtime, path) in ("unsupported", "failed"):
            return runtime_manager.in_process_listens(path)
    return moss_audio.metadata(path) is not None


def worker_allowed(plugin, project):
    """A chat worker may answer for this project: it runs offline here and the project's policy admits it."""
    from kakapo.runtime import policy, select

    variant = plugin.variant
    attested = policy._attested_set(policy.project_attested(project))
    return bool(variant and variant.backend != "remote" and variant.network != "run"
                and select.allowed(plugin.manifest, project.policy, attested))


def worker_completion(plugin):
    """Answers from one chat plugin's worker, whatever the chat step's own choice becomes."""
    from kakapo import memory
    from kakapo.services import steps

    def answer(prompt, schema, *, max_tokens):
        if not steps.pool().client(plugin).loaded:
            memory.make_room(plugin.id, steps.pool().need_gb(plugin), wait=True)
        return _on_worker(plugin, prompt, schema, max_tokens, 120)

    return answer


def why_not() -> str:
    """What to tell the user when the chat model cannot answer: no folder, not a model, packages missing, or its plugin
    not set up here."""
    try:
        _plugin()
    except llm_builtin.Unavailable as ex:
        return str(ex)
    return llm_builtin.problem() or "the chat model did not load"


def ready() -> bool:
    """True when the chosen chat model is loaded where it will be asked (its plugin's worker, or this process): asking
    takes no loading time."""
    from kakapo.services import steps

    p, wanted = _where()
    if wanted:
        return p is not None and steps.loaded("chat")
    return llm_builtin.loaded_for(config.llm_path())


def loaded_path():
    """The folder of the chat model loaded now (on its plugin's worker, or in this process), or None."""
    from kakapo.services import steps

    p, wanted = _where()
    if wanted:
        return config.llm_path() if p is not None and steps.loaded("chat") and _of_folder(p) else None
    chosen = config.llm_path()
    if llm_builtin.loaded_for(chosen):
        return chosen
    path = llm_builtin.loaded_path()
    return path if llm_builtin.loaded_for(path) else None


def room():
    """(the memory resident's name, the GB it needs) for loading the chosen chat model where it will be asked: its
    plugin's worker (named by the plugin's id, as runtime/pool.py registers it) or this process ("llm")."""
    from kakapo.services import steps

    p, wanted = _where()
    if wanted and p is not None:
        return p.id, steps.pool().need_gb(p)
    return "llm", llm_builtin.need_gb()


def ensure():
    """Make sure the chosen chat model is loaded. Raises RuntimeError (llm_builtin.Unavailable) saying what is missing."""
    from kakapo.services import steps

    p = _plugin()
    if p is None:
        llm_builtin.load()
        return
    why = _problem(p)
    if why:
        raise llm_builtin.Unavailable(why)
    if not steps.loaded("chat"):  # the worker loads on its first request: a one-token one (steps has no load of its own)
        _on_worker(p, "OK", None, 1, 1200)


def slots(default=1) -> int:
    """How many requests the chat model answers at once: one (requests from several threads wait their turn in its queue)."""
    return 1


def together(fn, items, workers=None):
    """fn(item) for every item, as many at once as the chat model takes (slots(); workers: another number). Yields the
    results in the items' order, each once it and those before it are done, so a caller can save its progress in order.
    When fn raises, that is raised in its place; when the caller stops reading, the requests not yet sent are dropped."""
    items = list(items)
    n = max(1, min(len(items), workers or slots()))
    if n == 1:
        for x in items:
            yield fn(x)
        return
    pool = ThreadPoolExecutor(n)
    try:
        yield from pool.map(fn, items)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def unload():
    """Free the chat model's memory, in this process and on every chat plugin's worker this module started (switching
    the chat model stops the old one's). It loads again on the next request."""
    from kakapo.services import steps

    llm_builtin.unload()
    if _WORKERS:
        po = steps.pool()
        for pid, p in list(_WORKERS.items()):
            _WORKERS.pop(pid, None)
            po.stop(p)


def parse_json(text):
    """The JSON object in a model's answer. An answer written without the schema constraint (a schema xgrammar cannot
    express) or by a thinking model can wrap it: a <think> block first, a ```json fence, or a sentence around it. Raises
    json.JSONDecodeError when there is no object. Private reasoning is removed by the policy the stream follows
    (model_stream.visible): an object only inside an unfinished <think> block is not an answer."""
    t = model_stream.visible(str(text or "")).strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", t, re.S)
    if fence:
        t = fence.group(1)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        i = t.find("{")
        if i < 0:
            raise
        return json.JSONDecoder().raw_decode(t[i:])[0]  # the first whole object, whatever comes after it


def conform(v, schema, path="answer", problems=None, partial=False):
    """v fitted to the JSON schema (as llm.obj writes them), for an answer that does not keep to it: a value of an
    enum matched ignoring case and spaces, a number given as text converted, an integer clamped to its minimum/maximum, an
    array cut to maxItems. What still does not fit is dropped and noted in `problems`; an object missing a required
    property after that is itself dropped (None), unless partial (an answer keyed by line number: the lines that fit are
    kept, the caller falls back for the others)."""
    problems = [] if problems is None else problems
    if v is None:
        problems.append(f"{path} missing")
        return None
    if "enum" in schema:
        if v in schema["enum"]:
            return v
        key = " ".join(str(v).split()).lower()
        hit = next((e for e in schema["enum"] if " ".join(str(e).split()).lower() == key), None)
        if hit is None:
            problems.append(f"{path}: {str(v)[:40]!r} is not one of the choices")
        return hit
    t = schema.get("type")
    if t == "object":
        if not isinstance(v, dict):
            problems.append(f"{path} is not an object")
            return None
        out = {}
        for k, sub in schema.get("properties", {}).items():
            if k in v:
                c = conform(v[k], sub, f"{path}.{k}", problems)
                if c is not None:
                    out[k] = c
        missing = [k for k in schema.get("required", []) if k not in out]
        if missing and not partial:
            problems.append(f"{path} lacks {', '.join(missing[:5])}")
            return None
        return out
    if t == "array":
        if not isinstance(v, list):
            problems.append(f"{path} is not a list")
            return None
        items = [c for c in (conform(x, schema.get("items", {}), f"{path}[{i}]", problems) for i, x in enumerate(v)) if c is not None]
        items = items[:schema.get("maxItems", len(items))]
        if len(items) < schema.get("minItems", 0):
            problems.append(f"{path} has {len(items)} items, fewer than {schema['minItems']}")
            return None
        return items
    if t in ("integer", "number"):
        try:
            x = float(v) if not isinstance(v, bool) else None
        except (TypeError, ValueError):
            x = None
        if x is None or x != x:
            problems.append(f"{path}: {str(v)[:20]!r} is not a number")
            return None
        x = max(schema.get("minimum", x), min(schema.get("maximum", x), x))
        return int(round(x)) if t == "integer" else x
    if t == "string":
        if isinstance(v, (dict, list)):
            problems.append(f"{path} is not text")
            return None
        return v if isinstance(v, str) else str(v)
    if t == "boolean":
        return v if isinstance(v, bool) else str(v).strip().lower() in ("true", "yes", "1")
    return v


def keyed_by_line(schema):
    """An answer with a property per line number ({"3": ..., "4": ...}, maybe beside others such as the passage's situation):
    the lines that fit can be used on their own."""
    return any(k.isdigit() for k in (schema.get("properties") or {}))


def ask(prompt, schema, max_tokens=800, retries=2, timeout=1200):
    """One user message -> a JSON object following the schema (temperature 0, no reasoning).
    A failed call is retried; an answer cut off by the token limit (not valid JSON) is retried with twice the limit,
    because at temperature 0 the same request would be cut off at the same place again."""
    for attempt in range(retries + 1):
        t0 = time.time()
        try:
            text, u = complete(prompt, schema, max_tokens, timeout)
            out = parse_json(text)
            problems = []
            fitted = conform(out, schema, problems=problems, partial=keyed_by_line(schema))
            if problems:
                STATS["repaired"] = STATS.get("repaired", 0) + 1
                print(f"LLM answer did not fit its schema ({'; '.join(problems[:4])}){'; kept what fits' if fitted is not None else ''}", flush=True)
            if fitted is None or (keyed_by_line(schema) and not fitted):
                if attempt == retries:
                    raise ValueError(f"the LLM's answer did not fit: {'; '.join(problems[:4])}")
                # asked again, told what was wrong (the same prompt at temperature 0 would give the same answer)
                prompt = prompt.split("\n\n(Your previous answer")[0] + f"\n\n(Your previous answer did not fit: {'; '.join(problems[:4])}. Answer with JSON only, as asked.)"
                continue
            out = fitted
        except json.JSONDecodeError as ex:
            if attempt == retries:
                raise
            print(f"LLM answer was not complete JSON ({ex}); retrying with {max_tokens * 2} tokens", flush=True)
            max_tokens *= 2
            continue
        except llm_builtin.Unavailable:  # no model to ask: asking again would not help
            raise
        except Exception as ex:
            if attempt == retries:
                raise
            print(f"LLM call failed ({ex}); retrying", flush=True)
            continue
        with _stats:
            STATS["calls"] += 1
            STATS["prompt_tokens"] += u.get("prompt_tokens", 0)
            STATS["completion_tokens"] += u.get("completion_tokens", 0)
            STATS["secs"] += time.time() - t0
        return out


def obj(props, required=None):
    """A strict JSON-schema object."""
    return {"type": "object", "properties": props, "required": required or list(props), "additionalProperties": False}
