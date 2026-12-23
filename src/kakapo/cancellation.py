"""Cooperative cancellation scoped to one request, including its serialized inference work."""
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event, Lock
from time import monotonic


class Stopped(Exception):
    """Do not retry, route to a fallback provider or publish a proposal."""


_current = ContextVar("kakapo_cancel", default=None)


def stopped():
    event = _current.get()
    return event is not None and event.is_set()


def current():
    """This request's stop signal, to hand to a thread that watches it. None outside a request."""
    return _current.get()


def checkpoint():
    if stopped():
        raise Stopped()


@contextmanager
def using(event):
    """Share an existing job's stop signal with local model inference."""
    token = _current.set(event)
    try:
        checkpoint()
        yield
        checkpoint()
    finally:
        _current.reset(token)


class Requests:
    """Stop can overtake a submitted request before a server worker is available."""

    def __init__(self):
        self._lock = Lock()
        self._active = {}
        self._early = {}

    def stop(self, key):
        with self._lock:
            if event := self._active.get(key):
                event.set()
            else:
                if len(self._early) >= 128:
                    self._early.pop(next(iter(self._early)))
                self._early[key] = monotonic() + 60

    @contextmanager
    def track(self, key):
        if key is None:
            yield
            return
        with self._lock:
            if key in self._active or self._early.pop(key, 0) > monotonic():
                raise Stopped()
            event = self._active[key] = Event()
        try:
            with using(event):
                yield
        finally:
            with self._lock:
                del self._active[key]
