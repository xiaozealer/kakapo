"""Route a book turn without losing the original selection, addresses or exclusions."""
from __future__ import annotations

from kakapo.studio.book_scope import Clarify, Scope

from . import agent


def check(studio, ctx, previous):
    # The selection is the scope. The request text is not parsed for addresses.
    return studio.books.propose(ctx, Scope.of(ctx, "review", previous))


def _locate(req, passage, evidence):
    """The provider can suggest lines it just read. Never invent a chapter or change an explicit selection."""
    first, last = passage
    if not 1 <= first <= last <= first + 11:
        req.ask("Check the proposed passage against your selection.", "请核对建议的片段和选区。")
    for facts in reversed(evidence):
        if facts.get("chapter_number") != req.context.get("chapter"):
            continue
        rows = [row for row in facts.get("excerpt", ()) if first <= row["line"] <= last]
        if [r["line"] for r in rows] == list(range(first, last + 1)):
            req.bind_passage(first, last, rows)
            return
    req.ask("I couldn't verify that passage. Select it to preview the sound.", "无法核实这个片段，请选中后再试听。")


def sound(studio, ctx, previous, proposal, evidence=(), *, model=None, overrides=None, planned=False):
    """The model supplies an acoustic idea, never the authority to change a take."""
    prior = previous or {}
    # The typed proposal and the editor selection decide the sound and its scope. The words are not parsed.
    if isinstance(proposal, agent.Level):
        if prior.get("book") != ctx.get("book") or prior.get("origin") != ctx.get("chapter"):
            return None
        req = Scope.of(ctx, "sound-edit", prior, layer=prior["plan"].role, delta_db=proposal.delta_db)
    else:
        # Playback can advance while the user considers a suggestion.
        # A deliberate selection or a written address always takes priority.
        last = (prior.get("dialogue") or [{}])[-1]
        suggested = proposal.focus == "suggestion" and last.get("stage") == "written reply only"
        if suggested and last.get("anchor") and not ctx.get("line") and not ctx.get("startLine"):
            ctx = dict(ctx, line=last["anchor"])
        # Built-in textures produce sustained ambience only. For a discrete
        # event preserve the description and ask before running the SFX model.
        if proposal.source == "generate" or proposal.role == "effects":
            req = Scope.of(ctx, "sound", prior, sound=proposal.description, layer=proposal.role,
                           sound_model=model, sound_options=overrides)
        else:
            req = Scope.of(ctx, "ambience", prior, bed=proposal.source)
        if isinstance(proposal, agent.LocatedSound) and proposal.passage:
            try:
                _locate(req, proposal.passage, evidence)
            except Clarify as error:
                if error.tool_error is None:
                    raise
                return dict(action="clarify", title=req.say("Check the request", "请检查请求"),
                            detail=str(error), tool_error=error.tool_error)
    return studio.books.propose(ctx, req)
