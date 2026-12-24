"""Native Finder edits. Never expose arbitrary filesystem access through the web assistant."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from kakapo.action_schema import MAX_MESSAGE_CHARS

from . import storage
from .jobs import PREFIX, Files

HEADER = "X-Kakapo-Files"
CHALLENGE = "X-Kakapo-Challenge"
LOCAL = ("127.0.0.1", "::1", "::ffff:127.0.0.1")
HOST = re.compile(r"(?:127\.0\.0\.1|\[::1\]|localhost)(?::[0-9]{1,5})?", re.IGNORECASE)
PathString = Annotated[str, Field(min_length=1, max_length=4096, pattern=r"^[^\x00]+$")]
Identifier = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[\w-]+$")]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Preview(_Body):
    paths: list[PathString] | None = Field(default=None, min_length=1, max_length=200)
    previous: Identifier | None = None
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    lang: Literal["en", "zh"] | None = None


class Selection(_Body):
    items: list[Identifier] | None = Field(default=None, min_length=1, max_length=200)


class Save(Selection):
    directory: PathString | None = None
    path: PathString | None = None
    directory_device: int | None = Field(default=None, ge=0)
    directory_inode: int | None = Field(default=None, ge=0)


async def _read(request, schema):
    # Authenticate before reading any body. FastAPI's standard validation response can echo private inputs.
    raw = bytearray()
    async for part in request.stream():
        if len(raw) + len(part) > 512 * 1024:
            raise HTTPException(413, "File edit request too large.")
        raw.extend(part)
    try:
        return schema.model_validate_json(raw or b"{}")
    except ValidationError:
        raise HTTPException(400, "Check the file edit request.") from None


def _local_request(request):
    headers = request.headers
    return bool(
        request.client and request.client.host in LOCAL
        and len(headers.getlist("host")) == 1 and HOST.fullmatch(headers["host"])
        and not any(key in headers for key in ("origin", "referer", "forwarded", "x-real-ip", "via"))
        and not any(key.startswith(("sec-fetch-", "x-forwarded-")) for key in headers)
        and not request.scope.get("query_string")
    )


def mount(app, store):
    # Consume the launch secret before running any plugin or decoder. No secret, no file routes.
    token = os.environ.pop("KAKAPO_FILES_TOKEN", "").strip().encode()
    if not token or not storage.supported():
        return
    app.state.files_proof = hashlib.sha256(b"Kakapo-files-v1:" + token).hexdigest()
    service = app.state.files = Files(store)
    private = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}

    # Unlike the compatibility marker on /api/info this proof cannot be reused for the next
    # random challenge. This endpoint receives neither the launch secret nor a path or session ID.
    @app.get(PREFIX + "/auth/proof", include_in_schema=False)
    def prove(request: Request, response: Response):
        values = request.headers.getlist(CHALLENGE)
        if (not _local_request(request) or HEADER in request.headers or len(values) != 1
                or not re.fullmatch(r"[a-f0-9]{64}", values[0])):
            raise HTTPException(403, "Native file editing is unavailable.", headers=private)
        response.headers.update(private)
        return {"proof": hmac.digest(token, b"Kakapo-files-v2:" + values[0].encode(), "sha256").hex()}

    def authorize(request: Request, response: Response):
        supplied = request.headers.getlist(HEADER)
        if (not _local_request(request) or CHALLENGE in request.headers
                or len(supplied) != 1 or not hmac.compare_digest(supplied[0].encode(), token)):
            raise HTTPException(403, "Native file editing is unavailable.", headers=private)
        response.headers.update(private)

    api = APIRouter(prefix=PREFIX, dependencies=[Depends(authorize)], include_in_schema=False)

    @api.post("/preview")
    async def preview(request: Request):
        return await run_in_threadpool(service.preview, await _read(request, Preview))

    @api.get("/{key}")
    def poll(key: str):
        return service.poll(key)

    @api.get("/{key}/audio/{item}/{which}.wav")
    def audio(key: str, item: str, which: str):
        return Response(service.audio(key, item, which), media_type="audio/wav", headers=private)

    @api.post("/{key}/cancel")
    def cancel(key: str):
        return service.cancel(key)

    @api.delete("/{key}")
    def discard(key: str):
        return service.drop(key)

    @api.post("/{key}/retry")
    async def retry(key: str, request: Request):
        return await run_in_threadpool(service.action, key, "retry", await _read(request, Selection))

    @api.post("/{key}/save")
    async def save(key: str, request: Request):
        return await run_in_threadpool(service.action, key, "save", await _read(request, Save))

    @api.post("/{key}/open")
    async def open_in_studio(key: str, request: Request):
        return await run_in_threadpool(service.action, key, "open", await _read(request, Selection))

    app.include_router(api)
