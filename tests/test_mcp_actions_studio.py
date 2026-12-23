"""MCP to the disposable Studio inbox, through the real preview, Apply and Undo."""
import json

from kakapo.mcp_server import Server, ToolError
from kakapo.studio.conversation.planning import Args
from tests.test_assistant_books import studio as studio
from tests.test_conversation import act, stamp
from tests.test_conversation import desk as desk
from tests.test_mcp_actions import call, listing


class Local:
    url = "http://localhost:8770"

    def __init__(self, desk):
        self.client = desk.client

    def request(self, method, path, body):
        assert method == "POST" and path in {"/api/actions/list", "/api/actions/preview"}
        result = self.client.post(path, json=body)
        if not result.is_success:
            raise ToolError(result.text)
        return result.json()


def test_external_proposal_waits_for_in_app_review_and_undo(desk):
    original = stamp(desk)
    context = dict(workspace="timeline", project=desk.p.id, clip="c1")
    server = Server(Local(desk), context)
    tools = listing(server)
    assert "studio_timeline_clip" in tools and "studio_preview_actions" in tools
    assert desk.p.name not in str(tools) and desk.p.clip("c1").take not in str(tools)
    steps = [dict(op="timeline_clip", pan=.3), dict(op="timeline_track", gain_db=-3)]
    result = call(server, "studio_preview_actions", message="Pan this clip right and lower its track to -3 dB.", steps=steps)
    assert not result["isError"], result
    pending = json.loads(result["content"][0]["text"])
    assert pending["status"] == "pending" and not {"token", "audio", "undo", "turn"} & pending.keys()
    assert stamp(desk) == original

    def post(path, **ctx):
        return desk.client.post("/api/actions/" + path, json={"context": context | ctx})

    proposal = "pending/" + pending["id"]
    assert not post("list", clip="c2").json()["pending"]
    assert post(proposal, clip="c2").status_code == 409
    assert post("list").json()["pending"][0]["steps"] == steps
    preview = post(proposal).json()
    assert preview["token"] and preview["audio"] and stamp(desk) == original
    assert post(proposal).status_code == 409
    applied = act(desk, preview)
    saved = desk.store.load(desk.p.id)
    assert saved.clip("c1").pan == .3 and saved.track(saved.clip("c1").track).gain_db == -3
    assert saved.clip("c2") == desk.p.clip("c2")
    act(desk, applied, undo=True)
    assert stamp(desk) == original


def test_new_registry_operations_are_discoverable_unless_private(desk):
    server = Server(Local(desk), dict(workspace="studio"))
    assert "studio_future" not in listing(server)

    class Sensitive(Args):
        api_key: str

    for name, schema, allow in [("future", Args, True), ("private", Args, False), ("secret", Sensitive, True)]:
        @desk.service.actions.action(name, schema, group="test", external=allow, description="A future action.")
        def offer(chat, steps):
            raise AssertionError("Discovery and queuing must not invoke a preview builder")

    tools = listing(server)
    assert "studio_future" in tools and "studio_private" not in tools and "studio_secret" not in tools
    result = call(server, "studio_future", message="Propose a future action")
    assert not result["isError"]
    ticket = json.loads(result["content"][0]["text"])
    body = dict(context=dict(workspace="studio"), dismiss=True)
    assert desk.client.post("/api/actions/pending/" + ticket["id"], json=body).json() == {"status": "dismissed"}
