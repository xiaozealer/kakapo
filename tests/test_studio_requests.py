"""A cancelled editor POST must never be treated as a default or complete command."""

import asyncio

import pytest

from kakapo.studio import chapter_strip

fastapi = pytest.importorskip("fastapi")


@pytest.mark.parametrize("body, complete, expected", [
    (None, False, 400),
    (b'{"starts":', False, 400),
    (b'{"starts":{"c1":3}}', False, 400),
    (b'{"starts":', True, 400),
    (b'[]', True, 400),
    (b'', True, 200),
    (b'{"starts":{"c1":3}}', True, 200),
])
def test_disconnected_editor_request_never_reaches_the_chapter(tmp_path, monkeypatch, body, complete, expected):
    from kakapo.studio import chapter_strip_api

    entered = []
    monkeypatch.setattr(chapter_strip, "chapter_layout", lambda *args: entered.append("layout"))
    monkeypatch.setattr(chapter_strip, "follow", lambda store, bid, chapter, seen: entered.append(seen) or 0)
    app = fastapi.FastAPI()
    app.include_router(chapter_strip_api.make_router(tmp_path))
    events = []
    if body is not None:
        events.append({"type": "http.request", "body": body, "more_body": not complete})
    sent = []

    async def receive():
        return events.pop() if events else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "POST", "path": "/api/books/example/chapters/1/extras/follow",
             "headers": [], "query_string": b""}
    asyncio.run(app(scope, receive, send))
    assert sent[0]["status"] == expected
    assert entered == (["layout", {"c1": 3} if body else None] if expected == 200 else [])
