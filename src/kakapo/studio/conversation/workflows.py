"""Workspace adapters. Each returns the editor's normal proposal, never an approval."""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from kakapo.action_schema import ToolError
from kakapo.project.model import ProjectError
from kakapo.reviewer.profiles import PROFILES
from kakapo.studio.assistant_book_performance import STYLE_NAMES
from kakapo.studio.book_scope import Clarify, Scope
from kakapo.studio.language_request import LANGS
from kakapo.studio.review_session import Reviewer

from . import (
    agent,
    arrangement,
    attachment_import,
    attachment_tools,
    audio_math,
    book,
    book_settings,
    casting_ops,
    chapter_music,
    chapter_ops,
    chapter_queue_ops,
    cues,
    delivery_ops,
    export_actions,
    history_ops,
    library,
    library_ops,
    manuscript_ops,
    model_catalog_ops,
    model_control_ops,
    model_parameters,
    performance_ops,
    pipeline,
    playback_ops,
    plugin_ops,
    primitives,
    production_ops,
    project_ops,
    quantities,
    ranges,
    recipe_ops,
    recording_actions,
    review,
    review_ops,
    score,
    settings_ops,
    tasks,
    template_actions,
    timeline_ops,
    transcript_ops,
    transcripts,
    voice_control_ops,
)
from .book_args import BookScope, Speakers
from .context import editable
from .feedback import Issue, Preflight
from .files.intent import Edit
from .planning import Args, Collection, Operation, caller
from .registry import ActionRegistry

registry = ActionRegistry()
action = registry.action


class Range(Args):
    effect: Literal["mute", "in", "out", "level"] = Field(
        description="Mute, fade in, fade out, or use level for cleanup, gain or loudness.")
    clean: bool = Field(default=False, description="Enable cleanup with level only.")
    gain_db: quantities.Control = Field(default=0, ge=-24, le=24, description="Relative dB change with level. Omit for target_lufs.")
    target_lufs: float = Field(default=None, ge=-40, le=-8, description="Absolute loudness in LUFS with level. Omit for gain_db.")


class Cue(Args):
    description: str = Field(min_length=1, max_length=350, description=agent.SOUND_DESCRIPTION)
    role: Literal["ambience", "effects"] = Field(description=agent.SOUND_ROLE)


class Translation(Args):
    to: Literal[tuple(LANGS)] = Field(default=None, description="Requested target language code. Never guess a destination.")


class TranscriptTranslation(Translation):
    segment: int = Field(default=None, ge=1, description="One numbered transcript segment to translate. Omit for the whole transcript.")


class Dub(Translation):
    dialogue_only: bool = Field(default=False, description="Keep only the dubbed voices and leave out the original background.")


class Cuts(Args):
    kinds: list[Literal["filler", "restart", "duplicate", "pause"]] = Field(
        min_length=1, max_length=4, description="Which kinds of cuts to suggest.")
    min_pause_s: float = Field(default=None, gt=1.5, le=60, description=(
        "With pause: only pauses longer than this many seconds. Omit to use every long pause."))
    speaker: str = Field(default=None, min_length=1, max_length=120, description=(
        "One exact speaker label from the saved transcript. Omit for all speakers."))


class ReviewTarget(review_ops.Checks):
    scope: Literal["selection", "mix"] = Field(default="selection", description=(
        "Review the selected clip, or the whole project mix even when a clip is selected."))


class Pace(Speakers):
    direction: Literal["faster", "slower"] = Field(default=None, description="Requested change in speaking speed.")
    percent: float = Field(default=None, ge=1, lt=100, description=(
        "Size of the relative speed change in percent. Use the user's amount, "
        "or propose a value if they only supplied a direction. Lines outside the speech model's speed range are skipped."))


class Performance(Speakers):
    styles: list[Literal[STYLE_NAMES]] = Field(min_length=1, max_length=3, description=(
        "One to three delivery styles for the new take, from this list only."))


class Repair(Speakers):
    flagged: bool = Field(default=None, description=(
        "True to repair the lines the latest review of this chapter flagged. Omit to repair the selected line."))


def _destination(chat, args):
    """The typed target language is the authority. The card states it before anything runs."""
    if not args.get("to"):
        raise ProjectError.refused(chat.t("Which language should I translate into?", "请问需要翻译成哪种语言？"))
    return args


@action("range", Range, group="selection", scope="range", direct=True,
        description="Preview one change inside the selected waveform range. Audio outside the range stays intact.")
def _range(chat, steps):
    args = steps[0]
    change = Edit(args["clean"], args.get("target_lufs"), args["gain_db"])
    effect = args["effect"]
    if (effect == "level") == (change == Edit()) or (change.target is not None and change.gain):
        raise ProjectError.refused(chat.t("Check the requested range effect.", "请检查选区效果。"))
    name = change.summary(chat.ctx["lang"]) if effect == "level" else effect
    return ranges.propose(chat.studio, chat.ctx, chat.project, chat.previous, chat.t,
                          plan=ranges.Plan(effect, change, name))


class Formula(Args):
    expression: str = Field(min_length=1, max_length=400, description=(
        "Sample formula using input x, seconds t from selection start, noise, pi, + - * / sin cos exp abs tanh."))


@registry.provider("audio", scope="clip", direct=True)
@registry.provider("audio", scope="range", direct=True)
def _process_audio(chat):
    def prepare(chat, steps):
        expression = steps[0]["expression"]
        audio_math.parse(expression)
        plan = ranges.Plan("formula", Edit(), expression, expression=expression)
        return ranges.propose(chat.studio, chat.ctx, chat.project, chat.previous, chat.t, plan=plan)

    if not _recorded(chat):
        return {}
    return {"process_audio": Operation("Apply a custom sample formula to the selected recording or range. "
                                       "Preview a new take, preserve timing and samples outside the selection.",
                                       Formula, prepare, external=False, label="Process audio", label_zh="处理音频")}


def _review(chat, steps):
    """Review the selected clip, or the mix when asked or when nothing is selected."""
    args = dict(steps[0])
    args.pop("op")
    workflow = args.pop("workflow")
    whole = args.pop("scope", "selection") == "mix"
    if whole and chat.ctx.get("direct"):
        raise ProjectError.refused(chat.t("Open the project to review the mix.", "请打开项目以审听整体混音。"))
    cid = None if whole else chat.ctx.get("clip")
    if not cid and not PROFILES[workflow].mix:
        raise ProjectError.refused(chat.t("Select one clip for this review.", "请选择一个片段进行审听。"))
    return review.review(chat.studio, chat.project, cid, chat.t,
                         profile=workflow, intent=args, selected=cid == chat.ctx.get("clip"))


def _inspect_draft(chat, store, project, touched, step, cancel):
    """A requested workflow check supplements the always-on checks for each output."""
    args = {k: v for k, v in step.items() if k not in {"op", "workflow", "scope"}}
    workflow = step["workflow"]
    reviewer = Reviewer(store, chat.studio.workflow.plans)
    rows, reports = [], []
    for cid in touched:
        if cancel.is_set():
            raise ProjectError("Preview cancelled.")
        try:
            report = review.inspect(reviewer, project, cid, workflow, args)
        except (OSError, ProjectError):
            report = None
        reports.append(review.evidence(report, workflow))
        rows.extend([f"{project.clip(cid).name or cid} · {workflow}", *review.report_lines(report, chat.t)])
    return rows, reports


def _translate_draft(chat, store, project, touched, step, cancel):
    """Use the existing text-only preview. The dub binding would also manufacture new voice references."""
    if chat.ctx.get("clip") not in touched:
        raise ProjectError.refused(chat.t("Select and transcribe one recording first.", "请先选择并转写一段录音。"))
    request = transcripts.propose(chat.studio, project, chat.ctx, chat.t, director=chat.model,
                                  operation=step["op"], draft_store=store, target=step["to"], segment=step.get("segment"))
    if not request.get("render"):
        raise ProjectError(request.get("warning") or request["detail"])
    result = request["render"](cancel)
    if not result.get("evidence"):
        raise ProjectError.refused(chat.t("The translation was incomplete.", "翻译不完整。"))
    return [result["title"], result["warning"], *result["details"]], result["evidence"]


def _transcript(chat, steps):
    step = steps[0]
    return transcripts.propose(chat.studio, chat.project, chat.ctx, chat.t, director=chat.model,
                               operation=step["op"], target=step.get("to"), segment=step.get("segment"))


def _library_scope(chat):
    return chat.ctx.get("_fixed_selection") in (None, "studio")


class VoiceLookup(Args):
    voice: str = Field(default=None, min_length=1, max_length=200, description=(
        "Exact saved voice name. Omit for the selected voice, or to list the library when none is selected."))
    line: str = Field(default=None, min_length=1, max_length=240, description="A test sentence to audition. Omit to play the reference.")
    check: bool = Field(default=False, description="Measure the reference recording for silence and clipping.")
    commercial: bool = Field(default=False, description="True when the user plans commercial use.")


class VoiceDesign(Args):
    name: str = Field(min_length=1, max_length=40, description="A new, unused voice name.")
    description: str = Field(min_length=4, max_length=400, description="How the voice sounds, in a language the voice design model accepts.")
    lang: str = Field(default=None, max_length=16, description="Language code the voice speaks. Omit to detect it from the description.")
    commercial: bool = Field(default=False, description="True when the user plans commercial use.")


@action("voice", VoiceLookup, group="voices", available=_library_scope,
        description="Browse saved voices, show one voice's reference, or audition a test line with it.")
def _voice(chat, steps):
    step = steps[0]
    return library.voice(chat.studio, chat.ctx, chat.project, chat.t, name=step.get("voice"), line=step.get("line"),
                         check=step["check"], commercial=step["commercial"])


@action("design_voice/1", VoiceDesign, group="voices", available=_library_scope,
        description="Create a new library voice from a name and a description. Noncommercial use only.")
def _design(chat, steps):
    step = steps[0]
    return library.design(chat.studio, chat.project, chat.t, name=step["name"], description=step["description"],
                          lang=step.get("lang"), commercial=step["commercial"])


@action("models", group="studio", available=_library_scope, read_only=True,
        description="Show the current local model assignments. Use switch_model to change one.")
def _models(chat, steps):
    return library.models(chat.studio, chat.t)


registry.provider("references", direct=True)(attachment_tools.catalog)
registry.provider("references", scope="range", direct=True)(attachment_tools.catalog)
registry.provider("references", scope="project")(attachment_import.catalog)
registry.provider("delivery")(delivery_ops.catalog)
registry.provider("delivery")(history_ops.catalog)
registry.provider("delivery")(export_actions.catalog)
registry.provider("library")(library_ops.catalog)
registry.provider("voices", scope="book")(casting_ops.catalog)
registry.provider("models")(model_catalog_ops.catalog)
registry.provider("models")(model_control_ops.catalog)
registry.provider("voices")(voice_control_ops.catalog)
registry.provider("studio")(settings_ops.catalog)
registry.provider("playback")(playback_ops.catalog)
registry.provider("project")(project_ops.catalog)
registry.provider("audiobook", scope="book")(template_actions.catalog)


def _recorded(chat):
    try:
        clip = editable(chat.project, chat.ctx["clip"])
        if clip.take and clip.status == "ok":
            return clip
    except (KeyError, ProjectError):
        pass
    return None


@registry.provider("audio", scope="project", direct=True)
def _audio(chat):
    direct = chat.ctx.get("direct") or chat.ctx.get("_fixed_selection") == "clip"
    tools = pipeline.catalog(chat.studio.workflow.plans, _recorded(chat), direct=direct)
    if chat.previous.get("level"):
        # A pending private layer is not the saved clip under the playhead.
        tools.pop("mix", None)
    return tools


registry.provider("timeline", scope="project", direct=True, field_labels=timeline_ops.FIELD_LABELS)(timeline_ops.catalog)
# General read tools by handle. The draft tools live in the timeline transaction above.
registry.provider("timeline", scope="project", direct=True)(primitives.timeline_reads)
registry.provider("timeline", scope="book")(primitives.book_reads)
registry.provider("plugins", scope="project", direct=True)(recipe_ops.catalog)


@registry.provider("review", scope="project", direct=True)
def _checks(chat):
    clip = chat.ctx.get("clip")
    return {"review/1": Operation("Check the selected clip or mix against workflow-specific goals. Report evidence and findings before repair.", ReviewTarget, _review,
                                  label="Review this clip" if clip else "Review the full mix",
                                  label_zh="审听当前片段" if clip else "审听整段混音",
                                  finish=_inspect_draft)}


registry.provider("review", scope="project")(review_ops.comparisons)
registry.provider("review", direct=True)(review_ops.preview_items)
registry.provider("review", scope="range", direct=True)(review_ops.preview_items)
registry.provider("review", scope="book")(review_ops.chapter)


def _cuts(chat, steps):
    step = steps[0]
    return review.cuts(chat.studio, chat.project, chat.ctx.get("clip"), chat.t, kinds=step["kinds"],
                       min_pause_s=step.get("min_pause_s"), speaker=step.get("speaker"))


def _dub(chat, steps):
    return tasks.selected(chat.studio, chat.project, chat.ctx, chat.previous,
                          chat.model, chat.t, "dub", recipe_args={"to": steps[0]["to"]},
                          dialogue_only=steps[0].get("dialogue_only", False))


registry.provider("recording", scope="clip", direct=True)(transcript_ops.catalog)
registry.provider("recording", direct=True)(recording_actions.catalog)


@registry.provider("recording", scope="clip", direct=True)
def _transcripts(chat):
    clip = _recorded(chat)
    if not clip or clip.kind not in {"speech", "audio"}:
        return {}
    tools = {
        "cuts": Operation("Preview cuts for pauses, fillers or repeats in a transcribed recording. Keep the original recording.", Cuts, _cuts),
        "diarize/1": Operation("Detect who speaks when in the selected recording and preview speaker labels.", Args, _transcript),
        "translate/1": Operation("Preview a written translation of the selected transcript. Use dub for spoken output.",
                                 TranscriptTranslation, _transcript, finish=_translate_draft, resolve=_destination),
    }
    if clip.kind in tasks.templates()["dub"]["kinds"]:
        tools["dub"] = Operation("Preview translated speech for the whole recording, using source voices and original timing.",
                                 Dub, _dub, resolve=_destination)
    return tools


@action("sfx/1", Cue, model_options=True, group="sound", scope="book", direct=True, label="Add sound effect", label_zh="添加音效",
        description="Preview one named sound under the current passage. Use cues for events located from the script.")
def _sound(chat, steps):
    choice = steps[0]
    proposal = chat.sound(agent.Sound(source="generate", role=choice["role"], description=choice["description"]))
    if isinstance(proposal, dict):
        return proposal
    return book.sound(chat.studio, chat.ctx, chat.previous, proposal, [chat.reference, *chat.observations],
                      model=choice.get("model"), overrides=model_parameters.options(choice), planned=chat.model_plan)


@action("music/1", chapter_music.Music, model_options=True, group="music", scope="book", direct=True,
        label="Generate background music", label_zh="生成背景音乐",
        available=lambda chat: bool(chat.ctx.get("chapter") and chat.ctx.get("enhance") != "book"),
        description="Compose one track with a music model. For a song, put the words in lyrics and the singing style in prompt. "
                    "This tool has no voice-bank reference input. Explain unsupported requirements before offering an alternative.")
def _music(chat, steps):
    return chapter_music.prepare(chat, steps[0])


@action("score", score.Score, group="sound", scope="book", direct=True, label="Cinematic sound design", label_zh="电影化音效设计",
        description="Arrange cinematic cues for narration or revise the mix. Built-in instrumental score only. "
                    "For a named music model, song or lyrics use music/1 instead. "
                    "Choose requested layers only. Use cues to specify individual events.",
        shortcut=dict(music_mood="auto", layers=["music", "ambience", "effects"]))
def _score(chat, steps):
    choice = steps[0]
    form = getattr(chat, "form", False)
    if form and "layers" not in choice:
        choice = dict(choice, layers=["music", "ambience", "effects"])
    return score.propose(chat.studio, "" if form else chat.message, chat.ctx, chat.previous, chat.model,
                         choice=choice, resolve_targets=caller(chat).can_resolve)


class ModelRetry(Args):
    model: str = Field(min_length=1, max_length=120, description="Name from the pending preview's installed alternatives.")


@action("retry_with_model", ModelRetry, group="continuation", direct=True, external=False,
        available=lambda chat: bool(chat.previous.get("model_retry")),
        description="Change only the local model for the pending preview. Reuse all original items, wording, timing and settings without regenerating the plan.")
def _retry_with_model(chat, steps):
    retry = chat.previous["model_retry"]
    name = steps[0]["model"]
    matches = [label for label in retry["choices"] if label.casefold() == name.strip().casefold()]
    if len(matches) != 1:
        raise ProjectError.refused(chat.t("Select an installed alternative for this preview.", "请选择已安装的备选模型。"))
    return retry["prepare"](chat.ctx, chat.history, model_name=matches[0], proposal_only=True)


@action("cues", cues.Cues, model_options=True, model_contract="sfx/1", collection=Collection("excerpt", "cues", "line"),
        group="sound", scope="book", direct=True, label="Sounds at lines", label_zh="在指定台词处添加声音",
        description="Preview synchronized effects for a chapter passage. Select audible events from the script, "
                    "omitting events only mentioned. Anchor each to its line and submit one list.")
def _cues(chat, steps):
    return cues.propose(chat.studio, chat.ctx, chat.previous, steps[0])


def _book(chat, steps):
    """Bind the typed scope and values of one book tool. The request's words are never parsed here."""
    step = steps[0]
    name = step["op"]
    typed = dict(pace_direction=step.get("direction"), pace_percent=step.get("percent"),
                 styles=tuple(step.get("styles") or ()), flagged=bool(step.get("flagged")))
    req = Scope.of(chat.ctx, name, chat.previous, step, resolve_targets=caller(chat).can_resolve, **typed)
    try:
        return chat.studio.books.propose(chat.ctx, req)
    except Clarify as exc:
        if exc.tool_error is ToolError.SPEAKER:
            raise Preflight(str(exc), Issue.TARGET, field="speakers") from None
        raise


@registry.provider("audiobook", scope="book", direct=True)
def _performance(chat):
    return {
        "pace": Operation("Change speaking speed for eligible takes and unrecorded lines. Playback speed is separate.", Pace, _book),
        "audition": Operation("Listen to one saved line with its assigned voice.", Speakers, _book),
        "performance": Operation("Preview a new delivery for one saved line of the book, keeping the original take.", Performance, _book),
        "repair": Operation("Preview a targeted correction to an identified line while retaining its existing take.", Repair, _book),
        "review": Operation("Check saved audiobook takes for performance issues before choosing a repair.", Speakers, _book),
        "memory": Operation("Inspect book continuity and remembered direction, without saving a new note.", BookScope, _book),
    }


registry.provider("audiobook", scope="book", direct=True)(chapter_ops.catalog)
registry.provider("audiobook", scope="book")(book_settings.catalog)
registry.provider("audiobook")(manuscript_ops.catalog)
registry.provider("audiobook", scope="book")(chapter_queue_ops.catalog)
registry.provider("audiobook", scope="book")(plugin_ops.catalog)
registry.provider("plugins")(plugin_ops.tools)
registry.provider("audiobook", scope="book")(production_ops.chapters)
registry.provider("sound", scope="project")(production_ops.scenes)
registry.provider("sound", scope="project", direct=True)(arrangement.catalog)
registry.provider("sound", scope="book", direct=True)(arrangement.catalog)
registry.provider("performance", scope="book", direct=True)(performance_ops.catalog)


def planner(chat, *, for_model=False):
    if "rangeStart" in chat.ctx and not chat.ctx.get("dirty"):
        editable(chat.project, chat.ctx["clip"])
    return getattr(chat.studio, "actions", registry).bind(chat, for_model=for_model)


# Registered last: these tools reuse this module's registry.
from . import layer_tools  # noqa: E402,F401
