"""Model defaults and named presets. Only the local registry can introduce an option."""
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from kakapo import config, llm_builtin
from kakapo.project.store import ProjectStore
from kakapo.runtime import model_options, registry


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    model: str
    op: str


class Change(Selection):
    scope: Literal["defaults", "preset", "project"]
    values: dict | None
    preset: str | None = Field(None, max_length=64)
    project: str | None = None


def mount(app, workspace):
    def current(project):
        if project is not None and not ProjectStore(workspace).exists(project):
            raise HTTPException(404, "The project is no longer available.")
        plugins = registry.load(workspace=workspace).plugins()
        folders = config.llm_folders() if llm_builtin.engine() == "mlx" else ()
        return list(model_options.catalog(plugins, folders, workspace=workspace))

    def view(entries, project):
        try:
            return {"profiles": model_options.profiles(workspace, entries, project)}
        except (OSError, ValueError):
            raise HTTPException(409, "Cannot read model preferences.") from None

    @app.get("/api/model-options")
    def read_options(project: str | None = None):
        return view(current(project), project)

    def selected(entries, choice):
        row = next((p for p in entries if (p["model"], p["op"]) == (choice.model, choice.op)), None)
        if not row:
            raise HTTPException(404, "No supported settings for this model and operation.")
        return row

    @app.post("/api/model-options/suggest")
    def suggest(choice: Selection):
        from kakapo.runtime import metadata_advice

        row = selected(current(None), choice)
        if not row.get("repo"):
            raise HTTPException(400, "No model card is available for this model.")
        try:
            return metadata_advice.suggest_options(row["repo"], workspace, row["schema"]["properties"],
                                                   revision=row.get("revision"))
        except metadata_advice.AdviceError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.post("/api/model-options")
    def set_options(change: Change):
        entries = current(change.project)
        row = selected(entries, change)
        try:
            model_options.save(workspace, row, **change.model_dump(exclude={"model", "op"}))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except OSError:
            raise HTTPException(409, "Cannot save model preferences.") from None
        return view(entries, change.project)
