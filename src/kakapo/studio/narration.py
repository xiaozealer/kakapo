"""One speech request contract for Studio playback, generation and book jobs.

A batch uses a single snapshot of the model's controls. Validate every line before
starting the worker, including when pitch or volume targets require individual calls.
"""

import os
import time

from fastapi import HTTPException
from pydantic import BaseModel, Field

from kakapo import books, director
from kakapo.project.artifacts import sha256_file
from kakapo.tts import degree


class PreviewReq(BaseModel):
    plugin: str
    text: str = Field(min_length=1, max_length=300)
    voice: str


class TakeChanged(ValueError):
    """A recording or the settings needed to reproduce it have changed."""


class TTSReq(BaseModel):
    text: str
    voice: str
    ref_id: str | None = None
    support_ref_id: str | None = None  # pin this second clip and ref_id, only for this line
    mood: str | None = None
    speed: float = 1.0  # > 1 faster
    delivery_id: str | None = None  # the director's clip: the line copies its mood and pace
    delivery_strength: float | None = None  # 0-1: how much of the delivery clip's delivery (None: the engine's default)
    mood_strength: float | None = None  # 0-1: how strongly the mood is asked for (None: the engine's default)
    gain_db: float = 0.0  # louder (> 0) or quieter: applied to the generated audio, -12 to 12
    mood2: str | None = None  # a second mood mixed into the first
    mood_mix: float = 0.0  # its share of the mood strength, 0-0.5
    pitch: float | None = None  # Percent relative to the usual pitch of this voice.
    volume: float | None = None  # dB from the voice's usual level, -12 to 12 (replaces gain_db when set)
    hold: float = 1.0  # > 1: the line's last syllable is drawn out this many times (1-4)
    sound: str = "none"  # one of the model's own sounds (facts `sounds`; director.SOUND_TAGS) at the start of the line
    take: int = 0  # Regenerate selects another seed on models that support takes.
    words: str | None = None  # Style direction supplied by the director or the user.
    job: str | None = None  # the page's id for this generation, to find its progress
    replaces: str | None = None  # Previous take path for feedback only.

    @property
    def targeted(self):
        return self.pitch is not None or self.volume is not None

    def saved(self, *, history=False):
        # Preserve the exact request keys of existing books without an explicit pair.
        exclude = {"job"} if history else {"job", "replaces"}
        if self.support_ref_id is None:
            exclude.add("support_ref_id")
        return self.model_dump(exclude=exclude)


class TTSManyReq(BaseModel):
    lines: list[TTSReq]
    job: str | None = None  # the page's id for these lines, to find their progress


def line_request(line, default_refs=None):
    """A line's generation request, normalised (every field, defaults filled in) so that its key is the same whether
    the page or the book job made it."""
    d = line.get("req") or {
        "text": line.get("text", ""),
        "voice": line.get("voice", ""),
        "mood": line.get("mood") or "auto",
        "mood2": line.get("mood2"), "mood_mix": line.get("mix", line.get("mood_mix")) or 0.,
        "mood_strength": line.get("mstr", line.get("mood_strength")),
        "ref_id": line.get("ref_id") or (None if line.get("support_ref_id") else (default_refs or {}).get(line.get("voice", ""))),
        "support_ref_id": line.get("support_ref_id"),
        # a direction a book job gave (books.direct_line), as the page would send it
        "words": line.get("words") or None,
        "sound": line.get("sound") or "none",
        "delivery_id": line.get("delivery_id"),
    }
    # Transport and feedback fields never affect the cache key.
    return TTSReq(**d).saved()


def _prepare(r: TTSReq, fx, strength):
    """Check a line before generation and retain the direction the user will see."""
    if not r.text.strip():
        raise ValueError("empty text")
    mood = None if r.mood in (None, "", "auto") else r.mood
    mood2 = None if r.mood2 in (None, "", "auto", "neutral") else r.mood2
    bounds = (
        (r.speed, 0.5, 2),
        (r.gain_db, -12, 12),
        (r.mood_mix, 0, 0.5),
        (r.delivery_strength, 0, 1),
        (r.mood_strength, 0, 1),
        (r.pitch, -40, 100),
        (r.volume, -12, 12),
        (r.hold, 1, 4),
    )
    if any(value is not None and not low <= value <= high for value, low, high in bounds):
        raise ValueError(
            "speed must be 0.5-2, gain -12 to 12 dB, strengths 0-1, mood mix 0-0.5, pitch -40 to 100 %, volume -12 to 12 dB, hold 1-4"
        )
    composed = None
    if r.delivery_id:  # directed line: timbre from the voice's standing clip, delivery from the director's clip
        how = dict(emotion=None, speed=r.speed, delivery_id=r.delivery_id, delivery_alpha=r.delivery_strength)
    else:
        how = dict(emotion=mood, speed=r.speed, mood_strength=r.mood_strength, emotion2=mood2, mood_mix=r.mood_mix)
    words = director.tidy_words(r.words) if r.words and fx["words"] else ""
    if fx["takes"]:  # Regenerate makes another take (another seed)
        how["take"] = max(0, min(int(r.take or 0), 99))
    if fx["sounds"]:  # a sound at the start of the line, one the model has
        how["sound"] = r.sound if r.sound in director.SOUND_TAGS else "none"
    if words:  # a model directed in words: the line's own words (they take the place of a mood)
        how["instruct"] = words
        composed = {
            "word": None,
            "strength": None,
            "change": None,
            "words": degree.soften(words, strength, fx.get("vocabulary")),
        }  # as the model is told them
    how.update(text=r.text.strip(), voice=r.voice, ref_id=r.ref_id, hold=r.hold)
    if r.support_ref_id is not None:
        how["support_ref_id"] = r.support_ref_id
    if r.targeted:
        how.update(pitch=r.pitch, volume=r.volume)
    else:
        how["gain_db"] = r.gain_db
    return how, composed


class Narration:
    """Connect the live engine to the book runner and the page, including take history."""

    def __init__(self, engine, takes, url_of, bank_busy):
        self.engine = engine
        self.takes = takes
        self.url_of = url_of
        self.bank_busy = bank_busy

    def book_line(self, req, job):
        return self._render([TTSReq(**req)], job, "book", batch=False)[0]

    def book_batch(self, reqs, job):
        return self._render([TTSReq(**req) for req in reqs], job, "book", batch=True)

    def preview(self, source, revision, original, *, pair=None):
        """One isolated candidate. Require the same renderer, cast, primary clip and script.

        The old request must still resolve to the saved take. Never overwrite
        that file or report a preview to the take log as a selected replacement.
        """
        if self.bank_busy():
            raise TakeChanged
        engine = self.engine
        plugin, facts = engine.plugin(), engine.speech.facts()
        if plugin.remote or not plugin.variant or plugin.variant.network == "run":
            raise TakeChanged
        old, _ = _prepare(TTSReq(**source), facts, engine.direction)
        new, composed = _prepare(TTSReq(**revision), facts, engine.direction)
        before = engine.speech.plan(plugin, **old)
        after = engine.speech.plan(plugin, **new)
        ids = [original["ref_id"], *(r["id"] for r in original.get("more_refs") or [])]
        if pair:
            # Only a listener's explicit, server-validated second clip may
            # change the conditioning. Keep the original seed and direction.
            if pair[0] != ids[0] or revision != dict(source, ref_id=pair[0], support_ref_id=pair[1]):
                raise TakeChanged
            if before["ref"] != after["ref"] or before["voice"] != after["voice"]:
                raise TakeChanged
        elif before["keyed"]["voice"] != after["keyed"]["voice"]:
            raise TakeChanged
        if (
            os.path.realpath(before["out"]) != os.path.realpath(os.path.join(engine.root, original["path"]))
            or before["base"] == after["base"]
            or [r["id"] for r in (before["ref"], *before["more"])] != ids
            or [r["id"] for r in (after["ref"], *after["more"])] != (list(pair) if pair else ids)
            or any(before["keyed"][k] != after["keyed"][k] for k in ("text", "lang"))
        ):
            raise TakeChanged
        result = engine.synth(**new)
        if result["path"] != after["out"]:
            raise TakeChanged
        return self._spoken(result, composed)

    def audition(self, plugin, plan):
        """Give the voice library a playable sample without logging a chapter take."""
        if self.bank_busy():
            raise TakeChanged
        output = self.engine.speech.render_plans(plugin, [plan])[0]
        return self._spoken(output, None)

    def _render(self, lines, job, by, *, batch):
        if reason := self.bank_busy():
            raise books.Paused(reason)
        engine = self.engine
        strength = float(getattr(engine, "direction", 1.0))
        facts = engine.speech.facts()
        items, directions = zip(*(_prepare(line, facts, strength) for line in lines))
        if len(lines) > 1:
            for line in lines:
                if line.support_ref_id is not None:
                    engine.speech.reference_pair(engine.speech.plugin(), line.voice, line.ref_id, line.support_ref_id)
        if batch and not any(line.targeted for line in lines):
            outputs = engine.synth_many(list(items), job=job)
        else:
            outputs = []
            for line, item in zip(lines, items):
                synth = engine.synth_target if line.targeted else engine.synth
                outputs.append(synth(**item, job=job))

        results = [self._spoken(out, direction) for out, direction in zip(outputs, directions, strict=True)]
        for line, result in zip(lines, results):
            directed = line.words or line.delivery_id or line.mood not in (None, "", "auto")
            self.takes.take(
                line.saved(history=True), result, engine.version, by, strength if directed else None
            )
        return results

    def _spoken(self, out, composed):
        """What the page (and a book job) is told about a made line."""
        url_of = self.url_of
        ref = out["ref"]
        dl = out.get("delivery") or {}
        # A words-directed request uses the plugin's realized style in the
        # existing mood field. Keep the engine result stable for other clients.
        if composed and isinstance(out.get("mood_by_model"), str) and out["mood_by_model"]:
            composed = dict(composed, words=out["mood_by_model"])
        return {
            "delivery_id": dl.get("id"),
            "delivery_text": dl.get("text"),
            "delivery_url": url_of(dl["audio"]) if dl else None,
            "url": url_of(out["path"]) + f"&t={int(time.time())}",
            "path": os.path.relpath(out["path"], self.engine.root),
            "dur": out["dur"],
            "secs": out["secs"],
            "cached": out["cached"],
            "ref_id": ref["id"],
            "ref_text": ref["text"],
            "ref_mood": ref.get("emotion"),
            "ref_url": url_of(ref["audio"]),
            "more_refs": [
                {"id": r["id"], "text": r["text"], "mood": r.get("emotion"), "url": url_of(r["audio"])}
                for r in out.get("more_refs") or []
            ],
            "pace": out["pace"],
            "mood_by_model": out.get("mood_by_model"),
            "reached": out.get("reached"),
            "composed": composed,
            "continued": out.get("continued", False),
        }  # composed: the words the model was told, for the page to show; continued: it went on from the clip

    def preview_model(self, plugin, text, voice):
        """Render one sample without writing a chapter, library entry or take history."""
        from kakapo.services.speak import own_voices

        preset = voice if own_voices(plugin.manifest.op("speak/1")) else None
        out = self.engine.speech.synth(plugin, text, voice, preset=preset)
        return {"url": self.url_of(out["path"])}

    def mount(self, app):
        from kakapo.tts.engine import Cancelled

        def generate(fn, *args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except books.Paused as ex:
                raise HTTPException(409, str(ex)) from ex
            except Cancelled as ex:
                raise HTTPException(409, "cancelled") from ex
            except ValueError as ex:
                raise HTTPException(400, str(ex)) from ex
            except Exception as ex:
                raise HTTPException(500, f"generation failed: {ex}") from ex

        @app.post("/api/model/preview")
        def preview(r: PreviewReq):
            if reason := self.bank_busy():
                raise HTTPException(409, reason)
            plugin = generate(self.engine.plugin)
            if plugin.id != r.plugin:
                raise HTTPException(409, "The speech model has changed.")
            text = r.text.strip()
            if not text:
                raise HTTPException(400, "empty text")
            return generate(self.preview_model, plugin, text, r.voice)

        def page_lines(lines, job, *, batch):
            results = generate(self._render, lines, job, "page", batch=batch)
            # Bind a vote to the actual audio, even if a path is reused before autosave.
            for result in results:
                try:
                    result["audio_sha256"] = sha256_file(os.path.join(self.engine.root, result["path"]))
                except OSError:
                    pass  # A vote requires verified audio. The generation can still be returned.
            return results

        @app.post("/api/tts")
        def tts(r: TTSReq):
            return page_lines([r], r.job, batch=False)[0]

        @app.post("/api/tts_many")
        def tts_many(r: TTSManyReq):
            """Return the generated lines in request order under the batch's job id."""
            if not 1 <= len(r.lines) <= 64:
                raise HTTPException(400, "give 1-64 lines")
            return {"lines": page_lines(r.lines, r.job, batch=True)}
