"""A model's visible text, sent to the live activity log as the model generates it.

Runtimes call this unconditionally: outside an activity run every function returns None and nothing is computed.
What streams is only text the model actually wrote, when it wrote it: never a prompt, private reasoning, a tool-call
segment or raw arguments, and nothing is delayed or replayed. Streaming never changes what is decoded, validated or
returned; when it cannot follow the text it stops and the finished answer carries the text alone.

Which text is visible is one policy, ThinkFilter, for the stream and for the finished answer alike: every stream runs
it, and visible(text) runs the same machine over a whole answer, so what streamed and what is returned cannot differ.

Two kinds of answer stream:

- reply(): the free text of a chat answer (native tool calling, a served model). The caller ends it with the final
  content: kept when the host shows it (no tool call came with it), discarded otherwise.
- answer(): a JSON answer whose top-level string field a caller declared as prose with `with prose("answer"):`. Only
  that field's decoded value streams. A retry inside the declaration discards the previous attempt's text; the text is
  kept when the declaration ends normally and discarded when it raises.

A chat/1 worker has no run of its own: the host names the field in the item (`prose`), the worker declares it under
relay(), and the decoded deltas travel back as progress notifications with `text`, which the host feeds to its own
answer(decoded=True) and checks against the final answer the same way.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

from kakapo import activity
from kakapo.json_stream import FieldReader

_PROSE: ContextVar[_Prose | None] = ContextVar("kakapo_prose", default=None)
_RELAY: ContextVar = ContextVar("kakapo_prose_relay", default=None)


class ThinkFilter:
    """The visible part of model text that arrives in pieces: <think>…</think> blocks are private reasoning.

    - A block is dropped with its delimiters; a delimiter split across pieces is held back until it is known.
    - A block that never closes (the answer stopped or was cut off) hides everything after its <think>.
    - Only these exact delimiters count: other tags, a lone "<" or ">", and prose are text. A </think> with no open
      block before it is text too, as a stream cannot take back what it already showed.
    """

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self):
        self.inside = False
        self._held = ""

    def feed(self, text):
        text, self._held = self._held + text, ""
        out = []
        while text:
            marker = self.CLOSE if self.inside else self.OPEN
            at = text.find(marker)
            if at >= 0:
                if not self.inside:
                    out.append(text[:at])
                self.inside = not self.inside
                text = text[at + len(marker):]
                continue
            keep = next((k for k in range(min(len(marker) - 1, len(text)), 0, -1) if marker.startswith(text[-k:])), 0)
            if not self.inside:
                out.append(text[:len(text) - keep])
            self._held = text[len(text) - keep:]
            break
        return "".join(out)

    def finish(self):
        held, self._held = self._held, ""
        return "" if self.inside else held


def visible(text):
    """The part of a finished model answer a person may read: ThinkFilter over the whole text, then finished, exactly
    as the same text streamed in pieces is shown. Anything but a str has no visible text."""
    if not isinstance(text, str):
        return ""
    reader = ThinkFilter()
    return reader.feed(text) + reader.finish()


class Pieces:
    """The text each new token adds: the tokenizer's streaming detokenizer when it has one, else a bounded re-decode."""

    WINDOW, CONTEXT = 32, 4

    def __init__(self, tokenizer):
        detokenizer = getattr(tokenizer, "detokenizer", None)
        if all(hasattr(detokenizer, name) for name in ("reset", "add_token", "last_segment")):
            detokenizer.reset()
            self._detokenizer = detokenizer
        else:
            self._detokenizer, self._decode = None, tokenizer.decode
            self._tokens, self._shown = [], 0

    def __call__(self, token):
        if self._detokenizer is not None:
            self._detokenizer.add_token(token)
            return self._detokenizer.last_segment
        self._tokens.append(token)
        text = self._decode(self._tokens)
        if text.endswith("\ufffd") and len(self._tokens) <= 2 * self.WINDOW:
            return ""  # part of a character; the next token completes it
        new, self._shown = text[self._shown:], max(self._shown, len(text))
        if len(self._tokens) > self.WINDOW:
            # Keep a few tokens of context so a word boundary decodes as it does in the whole text.
            self._tokens = self._tokens[-self.CONTEXT:]
            self._shown = len(self._decode(self._tokens))
        return new


class Text:
    """One message of visible text. Every failure in here stops the stream and never reaches the model's caller."""

    def __init__(self, *, field=None, strip=False, tokenizer=None, decoded=False):
        run, relay = activity.current(), _RELAY.get()
        self.message = _Relayed(relay) if run is None and relay is not None else activity.Message(run, run.next_id("m") if run else None)
        self.name = field
        # decoded: the text arrives as the field's decoded value already (from a worker that read the JSON itself)
        self.field = FieldReader(field) if field and not decoded else None
        self.think = ThinkFilter()  # the visibility policy comes first, for every kind of answer
        self.strip, self.tokenizer = strip, tokenizer
        self.shown = ""  # what reached the message
        self._space = ""  # trailing whitespace held until more text follows it (a stripped answer drops it)
        self._pieces = None
        self.broken = False

    @property
    def open(self):
        return not self.broken and not self.message.closed

    def token(self, token):
        """A token the model generated (schema answers): decode its text, then feed it."""
        if not self.open:
            return
        try:
            if self._pieces is None:
                self._pieces = Pieces(self.tokenizer)
            text = self._pieces(token)
        except Exception:
            self._break()
            return
        self.feed(text)

    def feed(self, text):
        """Raw model output as generated: filtered to what may be shown, then written."""
        if not self.open or not text:
            return
        try:
            text = self.think.feed(text)
            if self.field is not None:
                text = self.field.feed(text)
            self._write(text)
        except Exception:
            self._break()

    def _write(self, text):
        if not text:
            return
        if self.strip:
            if not self.shown and not self._space:
                text = text.lstrip()
            body = text.rstrip()  # as str.strip() trims the finished answer
            if not body:
                self._space += text
                return
            text, self._space = self._space + body, text[len(body):]
        self.shown += text
        self.message.write(text)

    def _break(self):
        self.broken = True
        self.message.discard()

    def end(self, final, used=True):
        """The answer is finished. Keep its text when the host shows it. The parser may have held back the last few
        characters (they could have started a marker); they are the end of the same generated text and follow once.
        final is the answer's visible text (visible(), stripped as a reply is). Discard the stream when unused, when
        nothing streamed, when it is not what was shown, or when the answer ended inside private reasoning."""
        if not self.open:
            return
        if (not used or not self.shown or not isinstance(final, str) or not final.startswith(self.shown)
                or self.think.inside):
            self.discard()
            return
        tail, self._space = final[len(self.shown):], ""
        if tail:
            self.shown += tail
            self.message.write(tail)
        self.message.close()

    def settle(self, text):
        """A JSON answer is finished: keep the stream open only if it showed exactly the declared field's value."""
        if not self.open or self.name is None:
            return
        try:
            value = _field_value(text, self.name)
        except Exception:
            value = None
        complete = self.field.complete if self.field is not None else True
        if not complete or value != self.shown:
            self.discard()

    def discard(self):
        self.message.discard()

    def close(self):
        if self.open:
            self.message.close()


class _Relayed:
    """A message that leaves this process (a worker's progress notification) instead of going to a run here. The host
    that reads it keeps or discards it by the same rules."""

    def __init__(self, write):
        self._write, self.closed = write, False

    def write(self, text):
        if not self.closed and text:
            self._write(text)

    def discard(self):
        self.closed = True

    close = discard


def _field_value(text, field):
    from kakapo import llm

    obj = llm.parse_json(text)
    return obj.get(field) if isinstance(obj, dict) else None


class _Prose:
    def __init__(self, field):
        self.field = field
        self.text = None

    def begin(self, **options):
        if self.text is not None:
            self.text.discard()  # a new attempt: the previous one was not used
        self.text = Text(field=self.field, **options)
        return self.text

    def settle(self, used):
        if self.text is not None:
            self.text.close() if used else self.text.discard()


@contextmanager
def prose(field):
    """Declare that the top-level string `field` of the JSON answers asked for inside is text for the user to read."""
    slot = _Prose(field)
    token = _PROSE.set(slot)
    try:
        yield slot
    except BaseException:
        slot.settle(False)
        raise
    else:
        slot.settle(True)
    finally:
        _PROSE.reset(token)


@contextmanager
def relay(write):
    """Inside a worker process: send what a declared prose field streams to write(text) (a protocol notification),
    as there is no run here to write it to."""
    token = _RELAY.set(write)
    try:
        yield
    finally:
        _RELAY.reset(token)


def declared():
    """The prose field declared here and now, when there is a run (or a relay) to stream it to; else None."""
    slot = _PROSE.get()
    if slot is None or (activity.current() is None and _RELAY.get() is None):
        return None
    return slot.field


def answer(*, tokenizer=None, decoded=False):
    """The stream for a JSON answer's declared prose field, or None (no declaration, or no run to report to).
    decoded: the text fed to it is the field's value already, as a worker that streams it sends it."""
    if declared() is None:
        return None
    return _PROSE.get().begin(tokenizer=tokenizer, decoded=decoded)


def reply():
    """The stream for a free-text chat answer, or None outside a run. The caller must end() or discard() it."""
    if activity.current() is None and _RELAY.get() is None:
        return None
    return Text(strip=True)
