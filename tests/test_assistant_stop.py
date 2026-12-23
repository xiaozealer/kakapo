"""Stop only the intended planning request, even during local inference."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep

from kakapo import cancellation, llm_builtin
from kakapo.studio.conversation import Conversation
from tests.test_conversation import desk as desk
from tests.test_conversation import stamp
from tests.test_conversation import studio as studio


def question(desk):
    return dict(requestId="assistant-test-1", message="Make the selection quieter",
                context=dict(workspace="timeline", project=desk.p.id, clip="c1"))


def test_stop_interrupts_active_local_generation(desk, monkeypatch):
    before = stamp(desk)
    started = Event()

    def generate():
        started.set()
        deadline = monotonic() + 5
        while monotonic() < deadline:
            cancellation.checkpoint()
            sleep(.005)
        raise AssertionError("Stop did not reach the inference thread")

    monkeypatch.setattr(Conversation, "_respond", lambda *args, **kw: llm_builtin._run(generate))
    with ThreadPoolExecutor(max_workers=1) as pool:
        reply = pool.submit(desk.client.post, "/api/assistant", json=question(desk))
        assert started.wait(3)
        for key in ("assistant-test-2", "assistant-test-1"):
            assert not reply.done()
            assert desk.client.post("/api/assistant/stop", json=dict(requestId=key)).is_success
        assert reply.result(timeout=3).status_code == 409
    assert not llm_builtin._run(cancellation.stopped)
    assert stamp(desk) == before


def test_early_stop_and_fresh_request(desk):
    payload = question(desk)
    assert desk.client.post("/api/assistant/stop", json=dict(requestId="")).status_code == 422
    assert desk.client.post("/api/assistant/stop", json=dict(requestId=payload["requestId"])).is_success
    assert desk.client.post("/api/assistant", json=payload).status_code == 409
    payload["requestId"] = "assistant-test-2"
    assert desk.client.post("/api/assistant", json=payload).is_success
