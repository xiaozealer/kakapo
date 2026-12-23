"""One neutral, local voice audition. The only durable output is the ordinary TTS cache."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from kakapo import audio_review, config, script
from kakapo.reviewer import Review
from kakapo.runtime.select import allowed
from kakapo.services import speech_cache
from kakapo.studio import listening
from kakapo.studio.chapter_review import cast_snapshot, stamp
from kakapo.studio.narration import TakeChanged
from kakapo.studio.review_media import Audio
from kakapo.studio.review_speech import Specialists
from kakapo.tts import banks


class ChapterContext(BaseModel):
    """Identify the saved assignment. The server determines the review policy."""
    model_config = ConfigDict(extra="forbid")

    book: str = Field(pattern=r"^[0-9a-f]{12}$")
    chapter: int = Field(ge=1)
    line: str = Field(min_length=1, max_length=128)


class AuditionReq(BaseModel):
    # The client selects bank entries, never file paths or arbitrary model arguments.
    model_config = ConfigDict(extra="forbid")

    bank: str
    voice: str
    ref_id: str
    support_ref_id: str | None = None
    plugin: str
    text: str = Field(min_length=1, max_length=240)
    context: ChapterContext | None = None


def _chapter(shelf, request):
    context = request.context
    if context is None:
        return None
    with shelf.lock:
        project = shelf.chapters.find(context.book, context.chapter)
        if project:
            lines, _ = shelf.view(context.book, context.chapter)
            if any(line.get("id") == context.line and line.get("voice") == request.voice for line in lines):
                return project
    raise TakeChanged


def supports_audition(plugin):
    """A preset-only voice has no reason to resemble a bank clip."""
    if not plugin or plugin.remote or not plugin.variant or plugin.variant.network == "run":
        return False
    op = plugin.manifest.op("speak/1")
    return bool(op and op.voice and "clone" in op.voice.modes)


def _clip(bank, voice, ref_id):
    matches = [clip for clip in bank.get(voice, ()) if ref_id and clip.get("id") == ref_id]
    if len(matches) != 1:
        raise TakeChanged
    return matches[0]


def _provenance(engine, voice, refs, plugin):
    cards = script.read_cards(engine.card_files())
    design = (cards.get(voice) or {}).get("designed") or {}
    creators = {ref["made"] for ref in refs if ref.get("made")}
    if design:
        creators.add(design.get("model"))
    # Starter voices need not have been designed by the same model as mood clips.
    # A use statement and a model licence are distinct facts.
    unresolved = set()
    for name in creators:
        if name == config.BREEZE:
            continue  # The sheet explains Breeze's specific restriction separately.
        maker = engine.speech.registry.get(name) if name else None
        if not maker or not allowed(maker.manifest, "commercial-safe"):
            unresolved.add(maker.name if maker else name or "unknown")
    if not allowed(plugin.manifest, "commercial-safe"):
        unresolved.add(plugin.name)
    return dict(
        basis=banks.rights(engine.root, engine.bank_name, [voice], cards)[voice]["basis"],
        design=dict(description=design.get("description"), model=design.get("model")) if design else None,
        breeze=config.BREEZE in creators,
        check_models=sorted(unresolved),
    )


def _quality(executor, project, path, review):
    """Use the same local quality probe and project policy as a timeline audition."""
    signal = review.get("evidence", {}).get("signal", {})
    probe = Review(review["workflow"], review.get("target", {}))
    if signal.get("seconds") and not signal.get("fault"):
        output = Audio(path, start=0, trim=0, seconds=signal["seconds"], transcript={}, generated=True)
        Specialists(executor, project, probe).quality(output, None)
    probe.require("quality", "insufficient_signal" if not probe.missing else "unavailable")
    for field in ("evidence", "uncertain", "models", "missing"):
        review.setdefault(field, {}).update(getattr(probe, field))
    review["checked"] = list(review["evidence"])


def audition(narration, executor, req, *, shelf):
    engine = narration.engine
    bank, plugin = engine.bank, engine.plugin()
    if narration.bank_busy() or engine.bank_name != req.bank or plugin.id != req.plugin:
        raise TakeChanged
    if not supports_audition(plugin):
        raise ValueError("Choose a local speech model that can use a reference clip.")
    text = req.text.strip()
    if not text:
        raise ValueError("Type a short test sentence.")
    root = Path(engine.root).resolve()
    primary = _clip(bank, req.voice, req.ref_id)
    if not stamp(root, primary.get("audio")):
        raise ValueError("The reference recording is missing. Choose another clip.")
    # Some renderers automatically add supporting performances. Check every one
    # belongs to the requested actor before any recording is handed to a worker.
    plan = engine.speech.plan(plugin, text, req.voice, ref_id=req.ref_id, support_ref_id=req.support_ref_id)
    refs = [plan["ref"], *plan["more"]]
    if refs[0] is not primary or any(_clip(bank, req.voice, ref["id"]) is not ref for ref in refs):
        raise TakeChanged
    line = dict(id=req.ref_id, key=plan["key"], voice=req.voice, text=text,
                res=dict(ref_id=req.ref_id, more_refs=refs[1:]))
    before = cast_snapshot(engine, [line])
    _, _, recordings = before
    if not all(recordings.values()):
        raise ValueError("The reference recording is missing. Choose another clip.")
    project = _chapter(shelf, req)
    source = _provenance(engine, req.voice, refs, plugin)
    signal = audio_review.measure(root / primary["audio"])
    if signal.get("fault"):
        raise ValueError("The reference is silent or damaged. Choose another clip.")
    problems = audio_review.review(signal, primary.get("text") or "")["issues"]
    try:
        plan = speech_cache.audition(plan, root)
        line["key"] = plan["key"]
        line["res"] = audio = narration.audition(plugin, plan)
    except FileNotFoundError as ex:
        raise TakeChanged from ex
    rendered = stamp(root, audio["path"])
    if not rendered:
        raise TakeChanged
    # Match Review take when started from a saved chapter. The bank itself
    # has no project and stays on the commercial-safe policy.
    review = listening.inspect_line(executor, engine, line, project, include_emotion=False)["review"]
    review["workflow"] = "voice_design" if source["design"] else "voice_clone"
    _quality(executor, project, root / audio["path"], review)
    if project:
        current = _chapter(shelf, req)
        if (current.id, current.policy) != (project.id, project.policy):
            raise TakeChanged
    if (engine.bank is not bank or engine.plugin() != plugin or before != cast_snapshot(engine, [line])
            or rendered != stamp(root, audio["path"]) or source != _provenance(engine, req.voice, refs, plugin)):
        raise TakeChanged
    source["review_policy"] = (project.policy or "personal") if project else "commercial-safe"
    if source["design"]:
        review["uncertain"]["brief"] = "listen_against_brief"
    else:
        # The same identity check applies when casting from a bank or reviewing
        # a timeline take. A high speaker score still needs a listening judgment.
        review["uncertain"]["identity"] = "listen_in_context"
    if review["recommendation"] == "accept":
        review["recommendation"] = "ask"
    return dict(
        model=plugin.name, text=text, url=audio["url"], review=review, source=source,
        reference=dict(url=audio["ref_url"], text=audio["ref_text"], issues=problems),
        supporting=audio["more_refs"],
    )
