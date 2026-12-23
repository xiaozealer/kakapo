"""Extra receipt probes for #161. Run from repo root with python -m pytest -q test_review_round2.py."""

import time

from kakapo.studio.conversation import commits
from tests.test_assistant_exports import add_recording, output
from tests.test_assistant_exports import sfx as sfx
from tests.test_assistant_exports import studio as studio
from tests.test_assistant_exports import typed as typed
from tests.test_assistant_plans import model as model
from tests.test_commit_receipts import _new_project_card, wrap
from tests.test_conversation import act, ask
from tests.test_conversation import desk as desk


def test_confirmed_export_stops_after_publishing_files(desk, typed):
    add_recording(desk, "Other")
    typed(target="recordings", format="wav")
    card = ask(desk, "Export the recordings as WAVs")
    before = set(output(desk).rglob("*.wav"))
    wrap(desk, card, fail="after")
    response = desk.client.post("/api/assistant/confirm", json={"token": card["token"]})
    start = time.monotonic()
    while response.is_success and response.json().get("job"):
        assert time.monotonic() - start < 20
        time.sleep(0.02)
        response = desk.client.get("/api/assistant/jobs/" + response.json()["job"])
    result = response.json()
    published = set(output(desk).rglob("*.wav")) - before
    assert published, "This probe assumes export publishes WAVs before the injected exception."
    assert result.get("outcome") in {"unknown", "applied"}, result


def test_restart_after_creating_a_project_from_a_different_project(desk, model):
    queue, _ = model
    proposal, _ = _new_project_card(desk, queue)
    turns = desk.service.turns
    workspace = turns.workspace
    before = {p.id for p in desk.store.list()}
    act(desk, proposal)
    after = {p.id for p in desk.store.list()}
    assert len(after - before) == 1
    (started,) = [e for e in desk.service.sessions.events(proposal["session"]) if e["event"] == "action/started"]
    # Simulate a restart after the write, before the corresponding finish event was recorded.
    outcome, changed = commits.reconcile(workspace, started["receipt"])
    assert outcome == "unknown", (outcome, changed, started["receipt"]["claims"])
