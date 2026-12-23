"""One closed, preview-only tool for Finder. Paths and save authority stay native."""
from __future__ import annotations

from dataclasses import asdict
from typing import Literal

from pydantic import Field

from kakapo.project.model import ProjectError

from .. import agent, harness, planning, results
from ..director import Director
from .intent import AUDIO, Edit, Problem


class Batch(planning.Args):
    clean: bool = Field(default=False, description="Apply gentle noise reduction")
    target: float = Field(default=None, ge=-40, le=-8, description="Match loudness to this LUFS level")
    gain: float = Field(default=0, ge=-24, le=24, description="Relative dB change instead of loudness matching")
    audio: Literal[AUDIO] = Field(default=None, description="Audio format to export. Omit to keep source format")
    extract: bool = Field(default=False, description="Extract audio from video instead of keeping video")


def _edit(_, steps):
    step, = steps
    edit = Edit(**{k: v for k, v in step.items() if k != "op"})
    if edit == Edit() or (edit.gain and edit.target is not None):
        raise ProjectError.refused("Choose at least one change. Use gain or target loudness, never both.")
    return edit


def propose(message, count, previous, lang):
    director = Director()
    operation = planning.Operation(
        "Preview one uniform edit of every selected file in full. Return all desired settings, including "
        "unchanged previous ones. Ask for clarification if a subset, time range or unsupported effect is requested.",
        Batch, _edit)
    planner = planning.Planner({"edit_files": operation})
    interface = agent.Interface({"direct": True}, {}, planner=planner)
    interface.tools = [planner]
    frame = dict(workspace="finder", language=lang, selection=dict(files=count, scope="all whole files"),
                 user=message, history=[], reference={"previous_preview": asdict(previous) if previous else None},
                 workflows=["Recording cleanup, level and format"])
    loop = harness.Loop(director, interface, frame, None)
    while True:
        decision = loop.decide()
        if isinstance(decision, agent.Response):
            raise Problem(decision.text, decision.text)
        if not isinstance(decision, planning.Plan):
            break
        if decision.partial or len(decision.all_steps()) != 1:
            problem = results.ToolResult(results.REFUSED, "single_preview",
                                         "Offer one combined preview for the selected files.").public()
        else:
            try:
                return planner.prepare(None, decision)
            except ProjectError as exc:
                problem = results.from_exception(exc).public()
        if not loop.rejected(decision, problem):
            break
    raise Problem("No uniform file edit was proposed. Check the request or open the files in Studio.",
                  "没有适用于所有文件的编辑方案。请核对要求或在工作室中打开文件。")
