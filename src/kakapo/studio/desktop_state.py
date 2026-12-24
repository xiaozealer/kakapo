"""Private desktop session state. A new HTTPS port starts with empty Web Storage.

The workspace's normal chapter and project files remain authoritative. Recovery
copies carry only editable text and speaker names, never job requests, media
paths, HTML, credentials, or a copy of the renderer's storage.
"""
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from kakapo.storage import locked_update, read_json, write_json

Preference = Annotated[str, StringConstraints(pattern=(
    r"^(lang|direction|side|insp|strip|ownopen|ownch|ownsel|bookch|narratorskip|splitModel|edit\.opts2|exfold|"
    r"timelineHeight|assistantHistoryTurns|assistantDraftsWithoutClick|pool\..{1,256})$"
))]


class _Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class DraftLine(_Record):
    text: str
    voice: str
    label: str


class Draft(_Record):
    text: str
    lines: list[DraftLine]


class DesktopState(_Record):
    version: Literal[1]
    revision: int = Field(ge=0)
    preferences: dict[Preference, str]
    drafts: dict[Annotated[str, StringConstraints(pattern=r"^[a-f0-9-]{36}$")], Draft]


def mount(app: FastAPI, workspace: str | Path) -> None:
    path = Path(workspace) / "work" / "desktop-state.json"

    def read() -> DesktopState:
        try:
            data = read_json(path, {"version": 1, "revision": 0, "preferences": {}, "drafts": {}})
            return DesktopState.model_validate(data)
        except (ValueError, OSError) as exc:
            raise HTTPException(500, "Cannot read desktop state. Preserve work/desktop-state.json for recovery.") from exc

    @app.get("/api/desktop/state")
    def load():
        return JSONResponse(read().model_dump(), headers={"Cache-Control": "no-store"})

    @app.post("/api/desktop/state")
    def save(state: DesktopState):
        with locked_update(path):
            current = read()
            # A renderer that died after sending a write may lose its response.
            # Allow an identical retry but never replace a newer recovery copy.
            if current.preferences == state.preferences and current.drafts == state.drafts:
                return {"revision": current.revision}
            if current.revision != state.revision:
                raise HTTPException(409, "Desktop state changed. Export your draft before reopening Studio.")
            state.revision += 1
            write_json(path, state.model_dump())
            return {"revision": state.revision}
