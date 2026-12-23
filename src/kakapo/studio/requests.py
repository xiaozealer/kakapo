"""Common HTTP conventions for Studio routes accepting open-ended project data."""
import json

from fastapi import HTTPException, Request
from starlette.requests import ClientDisconnect

from kakapo.project.model import ProjectError, ProjectNotFound


async def body_of(request: Request) -> dict:
    """An omitted options object selects defaults. Reject malformed input with a readable 400."""
    try:
        raw = await request.body()
    except ClientDisconnect:
        # Empty options are meaningful only after the client finishes sending.
        raise HTTPException(400, "The request ended before all data arrived.") from None
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "The request body is not valid JSON.") from None
    if not isinstance(data, dict):
        raise HTTPException(400, "The request body must be a JSON object.")
    return data


def project_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except ProjectError as ex:
        raise HTTPException(404 if isinstance(ex, ProjectNotFound) else 400, str(ex)) from None
