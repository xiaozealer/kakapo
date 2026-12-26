"""External proposals use the same local registry without returning approval handles."""
import json

import pytest

from kakapo import mcp_actions
from kakapo.mcp_server import INVALID_PARAMS, NAMES, Server, ToolError


def action(op, mode="alone", **fields):
    return dict(id=op, description="Propose an edit.", mode=mode, external=True,
                parameters=dict(type="object", properties=fields, required=list(fields), additionalProperties=False))


class Studio:
    url = "http://127.0.0.1:8770"

    def __init__(self):
        self.calls = []
        self.actions = [action("tone/1", "chain", gain_db=dict(type="number", minimum=-30, maximum=12)),
                        action("review/1", "last"), action("rename", name=dict(type="string", minLength=1))]
        self.preview = dict(status="pending", id="proposal-1", expires_in=60, title="/private/local.wav",
                            undo="private", token="private", turn="private", links=["private"])

    def request(self, method, path, body):
        self.calls.append((method, path, body))
        assert method == "POST" and body["external"] is True
        if path == "/api/actions/list":
            return {"actions": self.actions}
        assert path == "/api/actions/preview"
        return self.preview


def rpc(server, method, **params):
    return server.handle_line(json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=params)))


def listing(server):
    return {t["name"]: t for t in rpc(server, "tools/list")["result"]["tools"]}


def call(server, tool, **args):
    return rpc(server, "tools/call", name=tool, arguments=args)["result"]


def test_automatic_discovery_and_declared_schema():
    studio = Studio()
    server = Server(studio)
    found = listing(server)
    assert set(found) == NAMES | mcp_actions.READS.keys() | {"studio_tone_1", "studio_review_1", "studio_rename", "studio_preview_actions"}
    schema = found["studio_tone_1"]["inputSchema"]
    assert set(schema["required"]) == {"message", "gain_db"}
    assert schema["properties"]["gain_db"]["minimum"] == -30
    assert studio.calls == [("POST", "/api/actions/list", dict(context={"workspace": "studio"}, external=True))]
    studio.actions.append(action("future_action", count=dict(type="integer")))
    assert "studio_future_action" in listing(server)
    studio.actions[0]["external"] = False
    assert call(server, "studio_tone_1", gain_db=-10, message="softer")["isError"]
    assert all(path == "/api/actions/list" for _, path, _ in studio.calls)


def test_scoped_proposal_cannot_approve_or_invoke_legacy_tools():
    studio = Studio()
    context = mcp_actions.parse_context('{"workspace":"timeline","project":"p-123456","clip":"c1"}')
    server = Server(studio, context=context)
    assert not set(listing(server)) & NAMES
    for tool in NAMES:
        assert rpc(server, "tools/call", name=tool)["error"]["code"] == INVALID_PARAMS
    message = "把当前录音降低 3 分贝"
    result = call(server, "studio_tone_1", message=message, gain_db=-3)
    assert not result["isError"] and "private" not in str(result)
    answer = json.loads(result["content"][0]["text"])
    assert answer["status"] == "pending" and answer["id"] == "proposal-1" and answer["expires_in"] == 60
    assert studio.calls[-1] == ("POST", "/api/actions/preview", dict(context=context, message=message, external=True,
                                                                    steps=[dict(op="tone/1", gain_db=-3)]))
    assert call(server, "studio_confirm", id=answer["id"])["isError"]
    assert not any(path.endswith("/confirm") for _, path, _ in studio.calls)


@pytest.mark.parametrize("extra", [
    dict(context={"project": "other"}), dict(op="review/1"), dict(external=False),
    dict(approve=True), dict(token="private"), dict(gain_db=True), dict(gain_db=20),
    dict(gain_db=float("nan")), dict(message="  "), dict(path="/private/other.wav"),
])
def test_arguments_are_checked_before_proposal(extra):
    studio = Studio()
    args = dict(gain_db=0, message="Please set this level.")
    args.update(extra)
    assert call(Server(studio), "studio_tone_1", **args)["isError"]
    assert all(path == "/api/actions/list" for _, path, _ in studio.calls)


def test_only_explicitly_public_typed_parameters():
    studio = Studio()
    private = action("no_opt_in")
    del private["external"]
    studio.actions = [private, dict(action("private"), external=False), action("unsafe", outputPath={"type": "string"}),
                      action("credentials", api_key={"type": "string"}), action("extra", data={"type": "object"}),
                      action("nested", steps={"type": "array", "items": {"type": "object"}}),
                      action("ambiguous/1"), action("ambiguous_1")]
    server = Server(studio, context={"workspace": "studio"})
    assert listing(server).keys() == mcp_actions.READS.keys()
    assert call(server, "studio_no_opt_in", message="Try")["isError"]


def test_chain_uses_one_fresh_local_proposal():
    studio = Studio()
    server = Server(studio)
    chain = [dict(op="tone/1", gain_db=-10), dict(op="review/1")]
    for invalid in ([], chain * 4, chain[::-1], [dict(op="rename", name="No")], [dict(op="other")]):
        assert call(server, "studio_preview_actions", message="Try", steps=invalid)["isError"]
    result = call(server, "studio_preview_actions", message="Lower it, then review", steps=chain)
    assert not result["isError"]
    assert [body["steps"] for _, path, body in studio.calls if path.endswith("/preview")] == [chain]


def test_private_backend_errors_are_not_forwarded():
    studio = Studio()
    studio.preview = dict(token="private", action="apply")
    server = Server(studio)
    result = call(server, "studio_tone_1", message="Lower it", gain_db=-1)
    assert result["isError"] and "private" not in str(result)

    def failed(*_):
        raise ToolError("private: /Users/path/recording.wav")

    studio.request = failed
    assert set(listing(server)) == NAMES
    result = call(server, "studio_tone_1", message="Lower it", gain_db=-1)
    assert result["isError"] and "private" not in str(result)


@pytest.mark.parametrize("url", ["https://studio.example", "http://localhost.example", "http://localhost@remote",
                                 "http://127.0.0.1:8000/other", "http://127.0.0.1:8000?access_token=private"])
def test_remote_urls_never_receive_registry_calls(url):
    studio = Studio()
    studio.url = url
    server = Server(studio)
    assert set(listing(server)) == NAMES
    assert call(server, "studio_tone_1", message="Lower it", gain_db=-1)["isError"]
    assert not studio.calls


@pytest.mark.parametrize("context", ['{"workspace":"studio","approve":true}', '[]', '{"headers":{}}', '{"line":NaN}'])
def test_invalid_selection_fails_closed(context):
    with pytest.raises(ValueError):
        mcp_actions.parse_context(context)


def test_cli_scoped_stdio(monkeypatch):
    import io
    import sys

    from kakapo import mcp_server

    class Pipe(io.StringIO):
        def reconfigure(self, **options):
            pass

    studio = Studio()
    requests = [
        dict(method="tools/list"),
        dict(method="tools/call", params=dict(name="studio_tone_1", arguments=dict(message="Softer", gain_db=-4))),
        dict(method="tools/call", params=dict(name="run_plan", arguments={})),
    ]
    context = dict(workspace="timeline", project="p-abc", clip="c2")
    inp = Pipe("\n".join(json.dumps(dict(jsonrpc="2.0", id=i, **r)) for i, r in enumerate(requests)))
    out = Pipe()
    monkeypatch.setattr(sys, "stdin", inp)
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(mcp_server, "Studio", lambda _url: studio)
    assert mcp_server.main(["--url", studio.url, "--context", json.dumps(context)]) == 0
    tools, result, blocked = map(json.loads, out.getvalue().splitlines())
    assert all(tool["name"].startswith("studio_") for tool in tools["result"]["tools"])
    assert not result["result"]["isError"] and blocked["error"]["code"] == INVALID_PARAMS
    assert studio.calls[-1][2]["context"] == context
    assert "private" not in out.getvalue()
