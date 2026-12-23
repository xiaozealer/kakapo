"""A transcript cut preview is bound to the transcript it was made from."""

import pytest

from tests.test_assistant_book_crowd import sfx as sfx  # noqa: F401
from tests.test_assistant_books import studio as studio  # noqa: F401
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model  # noqa: F401
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk  # noqa: F401
from tests.test_projects_api import wav_bytes
from tests.test_transcript_cuts import recording


@pytest.fixture
def session(desk):
    project = desk.store.load(desk.p.id)
    clip = project.clip("c1")
    key = desk.store.artifacts.put_bytes(wav_bytes(26, sr=24000, freq=311), "wav")
    clip.takes = [key]
    clip.trim = {}
    rows = recording() + [
        dict(id="h", speaker="host", text="Uh.", start=10.5, end=10.7),
        dict(id="i", speaker="host", text="Come in.", start=11.1, end=11.8),
        dict(id="j", speaker="host", text="The door is open.", start=17.8, end=18.5),
        dict(id="k", speaker="guest", text="Thanks.", start=23.5, end=24),
    ]
    clip.checks["transcript"] = dict(take=key, lang="en", segments=rows)
    desk.store.save(project)
    return desk


def test_a_changed_transcript_invalidates_the_cut_audition(session, model):
    queue, _ = model
    queue.extend([plan(dict(op="cuts", kinds=["filler"])), KEEP])
    draft = ask(session, "Remove filler words.", direct=True)
    assert draft["action"] == "transcript" and draft.get("token"), draft
    project = session.store.load(session.p.id)
    project.clip("c1").checks["transcript"]["segments"][1]["speaker"] = "Host"
    session.store.save(project)
    before = stamp(session)
    act(session, draft, status=409)
    assert stamp(session) == before
