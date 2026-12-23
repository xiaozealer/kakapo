"""A generated chorus is a separate background layer, never spoken manuscript text."""

import io
import threading
from collections import deque
from types import SimpleNamespace

import pytest
import soundfile as sf

from kakapo import books
from kakapo.project.model import ProjectError
from kakapo.runtime.executor import Executor
from kakapo.studio import chapter_strip
from kakapo.studio.book_scope import Clarify, Scope
from kakapo.studio.conversation.director import Director
from tests.test_assistant_books import rows
from tests.test_assistant_books import studio as studio
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_pool import install_plugins, make_pool, make_registry


@pytest.fixture
def sfx(studio, tmp_path, monkeypatch):
    root = str(tmp_path)
    monkeypatch.setenv("KAKAPO_WORKSPACE", root)
    install_plugins(root)
    store = studio.workflow.shelf.chapters.store
    pool = make_pool(root, make_room=False)
    studio.workflow.plans = Executor(root, make_registry(root), pool, store.artifacts, store, budget=lambda: 16.)
    studio.listen = lambda label, data: dict(label=label, data=data)
    try:
        yield studio
    finally:
        pool.stop_all()


def _project(studio):
    return chapter_strip.find_companion(studio.workflow.plans.store, studio.context["book"], 1)


CHATTER = "Distant crowd murmur, no intelligible words"


def _sound(studio, description=CHATTER, previous=None, *, delta_db=None, **context):
    """The sound tool's typed call: a described layer on the selection, or a level change to the last one."""
    ctx = dict(studio.context, **context)
    req = Scope.of(ctx, "sound-edit" if previous else "sound", previous, sound=description, delta_db=delta_db)
    try:
        return studio.assistant.propose(ctx, req)
    except Clarify as error:
        return dict(action="refused", detail=str(error))


def test_missing_or_withdrawn_model_and_cancellation_are_recoverable(sfx, monkeypatch):
    plans = sfx.workflow.plans
    first = _sound(sfx, line=2)
    cancel = threading.Event()
    cancel.set()
    stopped = first["render"](cancel)
    assert "cancelled" in stopped["title"] and "execute" not in stopped
    monkeypatch.setattr(plans, "ready", lambda: set())
    for result in [first["render"](threading.Event()), _sound(sfx, line=2), _sound(sfx, line=2, lang="zh")]:
        assert result["links"][0]["target"] == "models"
        assert "render" not in result and "execute" not in result
    assert not plans.jobs and not chapter_strip.shown(_project(sfx))


@pytest.mark.parametrize("remote,network", [(True, "none"), (False, "run")])
def test_local_only_at_render_time(sfx, monkeypatch, remote, network):
    plans = sfx.workflow.plans
    proposal = _sound(sfx, line=2)
    blocked = SimpleNamespace(id="test.sfx", remote=remote, variant=SimpleNamespace(network=network))
    monkeypatch.setattr(plans, "choice", lambda *_: (blocked, None, None))
    failed = proposal["render"](threading.Event())
    assert "execute" not in failed and failed["links"][0]["target"] == "models"
    assert not plans.jobs and not chapter_strip.shown(_project(sfx))


def test_failed_preview_hides_worker_text_and_allows_a_new_proposal(desk, sfx, monkeypatch):
    # A scripted local model proposes the layer. Rendering and approval are real.
    queue = deque([_chatter(), _chatter()])

    def turn(self, frame, schema):
        self.calls += 1
        self.produced = True
        assert queue, frame
        return queue.popleft()

    monkeypatch.setattr(Director, "available", property(lambda self: True))
    monkeypatch.setattr(Director, "assistant_turn", turn)

    def stop(*_, **__):
        raise ProjectError("private worker detail")

    # The passage is the user's selection, not words in the request.
    body = dict(message="Add background chatter here", context=dict(sfx.context, enhance="scene", startLine=2, endLine=3))
    plan = desk.client.post("/api/assistant", json=body).json()
    assert plan.get("token") and "lines 2–3" in plan["detail"], plan
    with monkeypatch.context() as changed:
        changed.setattr(sfx.workflow.plans, "start", stop)
        failed = act(desk, plan)
    assert "token" not in failed and failed["links"][0]["target"] == "models"
    assert "private worker detail" not in str(failed)
    assert not chapter_strip.shown(_project(sfx))
    retried = desk.client.post("/api/assistant", json=dict(body, message="Try again.", previous=failed["turn"])).json()
    assert "token" in retried and retried["detail"] == plan["detail"]
    assert not chapter_strip.shown(_project(sfx))


def _chatter():
    step = dict(op="sfx/1", role="ambience", description="Distant cafe chatter")
    return dict(kind="tool", name="plan", arguments=dict(steps=[step]))


def test_stale_and_retargeted_drafts_cannot_change_the_saved_chapter(sfx):
    for context in [dict(dirty=True), dict(locked=True), dict(enhance="book")]:
        assert "render" not in _sound(sfx, line=2, **context)
    draft = _sound(sfx, direct=True, line=2)["render"](threading.Event())
    state = draft["state"]
    assert "execute" not in _sound(sfx, previous=state, delta_db=-80, direct=True, line=2)
    assert "execute" not in _sound(sfx, previous=state, delta_db=-3, direct=True, line=3)
    assert "execute" in _sound(sfx, previous=state, delta_db=-3, direct=True, line=2)
    _sound(sfx, "Steady rain on a window", line=1)["render"](threading.Event())["execute"]()
    assert "execute" not in _sound(sfx, previous=state, delta_db=-3, line=2)
    with pytest.raises(ValueError):
        draft["execute"]()
    assert len(chapter_strip.shown(_project(sfx))) == 1


def test_pending_line_is_silent_outside_the_selection_and_blocks_within_it(sfx):
    saved = rows(sfx)
    saved[0].update(text="An unfinished chapter.", res=None)
    saved[0]["req"] = dict(saved[0]["req"], text=saved[0]["text"])
    saved[0]["key"] = books.line_key(saved[0]["req"])
    sfx.workflow.shelf.save_lines(sfx.context["book"], 1, saved)
    original = rows(sfx)
    assert "render" not in _sound(sfx, line=1)
    draft = _sound(sfx, line=2)["render"](threading.Event())
    assert "execute" in draft and "silent" in draft["warning"], draft.get("detail")
    before = sf.read(io.BytesIO(draft["audio"][0]["data"]))[0]
    assert abs(before[:len(before) // 8]).max() == 0 and abs(before).max() > 0
    draft["execute"]()
    assert rows(sfx) == original


def test_damaged_generated_take_blocks_revise_and_apply(sfx):
    draft = _sound(sfx, line=2)["render"](threading.Event())
    change = draft["state"]["change"]
    key = change.after.clip(change.touched[0]).take
    sfx.workflow.plans.store.recording_path(key).write_bytes(b"invalid")
    assert "execute" not in _sound(sfx, previous=draft["state"], delta_db=-3, line=2)
    with pytest.raises(ValueError):
        draft["execute"]()
    assert not chapter_strip.shown(_project(sfx))
