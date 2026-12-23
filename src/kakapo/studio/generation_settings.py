"""Workspace speech preferences shared by the Models controls and Studio Actions.

The plugin manifest determines the controls. A reversible patch preserves
three distinct values per key: live engine, environment override and saved
preference. For example Batch may be 8 on screen but unset in all three.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, create_model

from kakapo import config
from kakapo.settings import WorkspaceSettings
from kakapo.tts import degree


class Changed(ValueError):
    """An approval no longer describes the active model or preferences."""


class _Preferences(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


def _idle(seconds):
    if 0 < seconds < 60:
        raise ValueError("Use 0 for never or at least 60 seconds.")
    return seconds


def _batch(raw, choices, default):
    if raw is not None and (not choices or raw in choices):
        return raw
    return default or 1


def batch_now(engine, facts=None):
    batch = (facts or engine.speech.facts()).get("batch")
    return _batch(engine.batch, batch.get("choices"), batch.get("default")) if batch else 1


@dataclass(frozen=True)
class Controls:
    version: str
    keys: tuple[str, ...]
    refs: int
    batches: tuple[int, ...]
    default_batch: int | None

    def effective(self, live):
        return {k: _batch(v, self.batches, self.default_batch) if k == "batch" else v for k, v in live.items()}


@lru_cache(maxsize=32)
def fields(spec, base=_Preferences):
    options = spec.batches or (1,)

    def batch(n):
        if n not in options:
            raise ValueError("Choose an available batch size.")
        return n

    options_by_key = {
        "direction": (Annotated[float, AfterValidator(lambda v: round(v, 2))],
                      Field(default=None, ge=0, le=1, description="Direction strength from 0 to 1")),
        "idle_unload_s": (Annotated[float, AfterValidator(_idle)],
                          Field(default=None, ge=0, le=86400, description="Unload after 60–86400 idle seconds, 0 for never")),
        "ref_clips": (int, Field(default=None, ge=1, le=spec.refs, description="Voice reference clips per line")),
        "batch": (Annotated[int, AfterValidator(batch)],
                  Field(default=None, description="Chapter lines per batch", json_schema_extra={"enum": list(options)})),
    }
    return create_model("GenerationSettings", __base__=base, **{k: options_by_key[k] for k in spec.keys})


def controls(engine, *, visible=True):
    """Offer only the controls that the current speech plugin shows in Models.

    Existing single-setting endpoints also accept stored defaults for options
    that a different model can use (e.g. references on a single-clip model).
    """
    facts = engine.speech.facts()
    batch = facts.get("batch") or {}
    refs = min(config.REF_CLIPS_MAX, facts.get("refs") or 1)
    keys = {"direction": True, "idle_unload_s": True, "ref_clips": refs > 1, "batch": bool(batch)}
    shown = tuple(k for k in keys if keys[k] and (hasattr(engine, "batch") if k == "batch" else getattr(engine, k, None) is not None))
    return Controls(getattr(engine, "version", ""), shown if visible else tuple(keys),
                    refs if visible else config.REF_CLIPS_MAX, tuple(batch.get("choices") or ()), batch.get("default"))


def values(engine):
    spec = controls(engine)
    return spec.effective({k: getattr(engine, k) for k in spec.keys})


def _env(key):
    return "KAKAPO_" + key.upper()


@dataclass(frozen=True)
class Snapshot:
    controls: Controls
    live: dict
    overrides: dict
    saved: dict

    @classmethod
    def capture(cls, spec, live, saved):
        return cls(spec, live, {k: os.getenv(_env(k)) for k in live}, {k: saved[k] for k in live if k in saved})

    def effective(self):
        return self.controls.effective(self.live)

    def activate(self, engine):
        for k, v in self.live.items():
            setattr(engine, k, v)
            if self.overrides[k] is None:
                os.environ.pop(_env(k), None)
            else:
                os.environ[_env(k)] = self.overrides[k]


def _write(engine, patch: dict | Snapshot, *, expected=None):
    """Compare and swap the affected settings only. Restore the live engine
    on an error (including a failed atomic save). The settings lock also
    serializes changes made through the older single-setting endpoints.
    """
    lock = getattr(engine, "lock", None) if expected else None
    if lock and not lock.acquire(blocking=False):
        raise Changed("Speech generation is busy.")
    original = None
    try:
        with WorkspaceSettings(engine.root).edit() as saved:
            spec = controls(engine, visible=expected is not None)
            if isinstance(patch, dict):
                applied = fields(spec).model_validate(patch).model_dump(exclude_none=True)
                patch = Snapshot(spec, applied, {k: str(v) for k, v in applied.items()}, applied)
            current = Snapshot.capture(spec, {k: getattr(engine, k, None) for k in patch.live}, saved)
            if expected and expected != current:
                raise Changed("Speech preferences changed.")
            original = current
            patch.activate(engine)
            for k in patch.live:
                saved.pop(k, None)
            saved.update(patch.saved)
        return patch
    except Exception:
        if original:
            original.activate(engine)
        raise
    finally:
        if lock:
            lock.release()


def set_preferences(engine, **changes):
    applied = _write(engine, changes).live
    if "direction" in applied:
        return {**applied, "direction_level": degree.level(applied["direction"])}
    return applied


@dataclass(frozen=True)
class Change:
    before: Snapshot
    changes: dict

    @classmethod
    def preview(cls, engine, requested):
        spec = controls(engine)
        changes = fields(spec).model_validate(requested).model_dump(exclude_none=True)
        live = {k: getattr(engine, k) for k in changes}
        current = spec.effective(live)
        changes = {k: v for k, v in changes.items() if current[k] != v}
        if not changes:
            raise ValueError("No change.")
        # An unchanged optional field is neither written nor restored.
        before = Snapshot.capture(spec, {k: live[k] for k in changes}, WorkspaceSettings(engine.root).read())
        return cls(before, changes)

    def apply(self, engine):
        after = _write(engine, self.changes, expected=self.before)
        return lambda: _write(engine, self.before, expected=after)
