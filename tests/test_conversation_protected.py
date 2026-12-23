"""A book chat fixture: requests through the sidebar's real preview, approval and undo tickets."""
import pytest

from kakapo.studio.conversation import Director
from tests.test_assistant_books import studio as studio
from tests.test_conversation import desk as desk
from tests.test_conversation_score import book as book


@pytest.fixture
def chat(book, desk, monkeypatch):
    monkeypatch.setattr(Director, "bind", lambda *_: book.model)

    def ask(message, previous=None, *, status=200, **kwargs):
        context = dict(book.context, lang="en" if message.isascii() else "zh", **kwargs)
        payload = dict(context=context, message=message, previous=previous and previous["turn"])
        response = desk.client.post("/api/assistant", json=payload)
        assert response.status_code == status, response.text
        return response.json()

    return ask
