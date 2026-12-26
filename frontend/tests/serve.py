"""Run a disposable Studio with the real HTTP handlers and a model-free speech worker."""

import json
import os
import tempfile
import threading
from collections import deque
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import uvicorn
from fastapi import HTTPException, Request

from tests.helpers import WorkspaceCase, clip, optional_worker_fixture, speech_engine
from tests.test_music_duck_repair import music_duck_fixture
from tests.test_projects_api import wav_bytes
from tests.test_recording_review import recording_review_fixture
from kakapo.project.store import ProjectStore
from kakapo.runtime import setup
from kakapo.studio import server
from kakapo.studio.conversation import agent
from kakapo.studio.conversation.director import Director

# Match the optional-model rows simulated below, without requiring the real worker.
optional_root = tempfile.TemporaryDirectory()
os.environ["KAKAPO_PACKAGES"] = optional_worker_fixture(optional_root.name)
state = setup.state


def installed(plugin, workspace=None, **kwargs):
    result = state(plugin, workspace, **kwargs)
    ready = plugin.id in {"indexteam.indextts2", "openbmb.voxcpm2"}
    return dict(result, installed=ready, ready=ready)


def unavailable(*args, **kwargs):
    raise RuntimeError("no LLM")


def practice_clip(workspace):
    # Give each script distinct audio bytes. The shared server keeps the first
    # request's words and voice for each recording's digest across filenames.
    scripts = ("comparison", "chapter", "repair", "retake", "inspector", "wave", "workbench", "excerpt",
               "chapter-mix", "returning", "pace-han", "pace-words", "assistant-dialogue", "chapter-foley",
               "studio/cache/sp_pace-preview")
    Path(workspace, "studio/cache").mkdir(parents=True, exist_ok=True)
    for index, name in enumerate(scripts):
        for i in range(3):
            seconds = 52 if name == "chapter-foley" and i == 1 else 3 + i
            Path(workspace, f"{name}-{i}.wav").write_bytes(wav_bytes(seconds, freq=470 + index * 163 + i * 37))
    store = ProjectStore(workspace)
    audition = store.create("Take removal")
    _, lane = store.add_track(audition.id, "Vocal")
    takes = [store.artifacts.put_bytes(wav_bytes(4, freq=f), "wav", op=op, plugin=plugin, origin="made", licence={"name": name})
             for f, op, plugin, name in [(247, "separate/1", "kimberleyjensen.mel-band-roformer@1.0.0", "Mel-Band RoFormer"),
                                         (355, "convert_voice/1", "hf.audio-cpp-audio-cpp-gguf-vevo2-gguf-svc@1.0.0", "Vevo2")]]
    _, vocal = store.add_clip(audition.id, lane.id, takes, name="Lead")
    store.choose_take(audition.id, vocal.id, 1)
    recording_review_fixture(store)
    music_duck_fixture(store)
    score = store.create("Music rehearsal", sample_rate=24000)
    for kind, title, at, length, tone in (
        ("dialogue", "The last question", 2, 1.5, 361),
        ("music", "Piano", 0, 8, 743),
        ("effects", "Rain", 0, 8, 112),
    ):
        _, layer = store.add_track(score.id, title, kind=kind)
        take = store.artifacts.put_bytes(wav_bytes(length, sr=24000, freq=tone, amp=0.08), "wav")
        store.add_clip(score.id, layer.id, [take], start_s=at, name=title)
    project = store.create("Transcript practice")
    _, track = store.add_track(project.id, "Interview")
    key = store.artifacts.put_bytes(wav_bytes(8), "wav")
    _, source = store.add_clip(project.id, track.id, [key], name="Field notes")
    segments = [
        dict(id="s1", start=0.25, end=1.4, speaker="A", text="What changed?"),
        dict(id="s2", start=2, end=2.4, speaker="B", text="Um."),
        dict(id="s3", start=3, end=4, speaker="B", text="I disagree."),
        dict(id="s4", start=6, end=7.5, speaker="B", text="Nothing changed."),
    ]
    store.change_clip(project.id, source.id, checks=dict(transcript=dict(take=key, lang="en", segments=segments)))

    project = store.create("Paging practice")
    _, track = store.add_track(project.id, "Discussion")
    key = store.artifacts.put_bytes(wav_bytes(108), "wav")
    _, source = store.add_clip(project.id, track.id, [key], name="Field notes")
    segments = [dict(id=f"s{i}", start=2 * i, end=2 * i + 1, speaker="Guest" if i % 2 else "Host", text=f"Question {i + 1}.") for i in range(54)]
    store.change_clip(project.id, source.id, checks=dict(transcript=dict(take=key, lang="en", segments=segments)))


class ScriptedModel:
    """A queue of assistant/1 turns that a browser test loads before it types.

    It stands in for the local chat model at the same seam as the Python tests'
    `model` fixture (Director.available and Director.assistant_turn). The real
    dialogue, tool validation, previews, approval and undo all run. The model is
    available only while scripted turns or readings remain, so an unscripted
    request still gets the real "choose a local chat model" card.

    Readings are structured answers to the Director's other requests (a scene's
    sound cues, say), through the same complete() seam: each answers the next
    request whose schema has its field, in order.
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.turns = deque()
        self.readings = []
        self.frames = []

    def read(self, readings):
        if not isinstance(readings, list) or not all(
                isinstance(r, dict) and set(r) == {"field", "answer"} and isinstance(r["answer"], dict) for r in readings):
            raise ValueError("A reading is {field, answer}")
        with self.lock:
            self.readings.extend(deepcopy(readings))

    def load(self, turns):
        if not isinstance(turns, list) or not all(isinstance(turn, dict) for turn in turns):
            raise ValueError("Expected a list of turns")
        for turn in turns:
            if turn.get("kind") == "tool":
                if set(turn) != {"kind", "name", "arguments"} or not isinstance(turn["arguments"], dict):
                    raise ValueError("A tool turn is {kind, name, arguments}")
            else:
                agent.Response.model_validate(turn)
        with self.lock:
            self.turns.extend(deepcopy(turns))

    def reset(self):
        with self.lock:
            self.turns.clear()
            self.readings.clear()
            self.frames.clear()

    def available(self, director):
        with self.lock:
            return bool(self.turns or self.readings)

    def assistant_turn(self, director, frame, schema):
        director.calls += 1
        director.produced = True
        with self.lock:
            self.frames.append(deepcopy(frame))
            if self.turns:
                return self.turns.popleft()
        # As in the Python fixture: a script that ends in a refused call models
        # an assistant that asks the user. Never invent another edit.
        failure = (frame.get("rejected") or [{}])[-1]
        if failure.get("status") == "refused":
            return dict(kind="clarify", text=failure.get("reason") or "Please clarify.")
        raise RuntimeError("No scripted model turn remains.")

    def complete(self, director, prompt, schema, **kwargs):
        fields = (schema or {}).get("properties", {})
        with self.lock:
            found = next((r for r in self.readings if r["field"] in fields), None)
            if found is None:
                raise RuntimeError("No scripted reading answers this request.")
            self.readings.remove(found)
        director.calls += 1
        director.produced = True
        return json.dumps(found["answer"], ensure_ascii=False), {}

    def routes(self, app):
        @app.post("/api/test/model/script")
        async def script(request: Request):
            try:
                body = await request.json()
                self.load(body.get("turns", []))
                self.read(body.get("readings", []))
            except (ValueError, AttributeError) as error:
                raise HTTPException(422, str(error)) from None
            return dict(queued=len(self.turns), readings=len(self.readings))

        @app.post("/api/test/model/reset")
        def reset():
            self.reset()
            return dict(queued=0)

        @app.get("/api/test/model/frames")
        def frames():
            # Turns the model received, so a test can check what reached it.
            with self.lock:
                return dict(frames=self.frames, queued=len(self.turns))

        # Ahead of any catch-all route the Studio registers.
        ours = [r for r in app.router.routes if getattr(r, "path", "").startswith("/api/test/model/")]
        app.router.routes[:] = ours + [r for r in app.router.routes if r not in ours]

    def patches(self):
        model = self
        return patch.multiple(
            Director,
            available=property(lambda director: model.available(director)),
            assistant_turn=lambda director, frame, schema: model.assistant_turn(director, frame, schema),
            complete=lambda director, prompt, schema, **kw: model.complete(director, prompt, schema, **kw),
        )


def test_studio(engine, model=None):
    """Install a disposable extension just like one registered by a Studio host."""
    from pydantic import Field

    from kakapo.studio.conversation import timeline_ops
    from kakapo.studio.conversation.planning import Args

    app = server.create_app(engine)
    if model:
        model.routes(app)

    class Balance(Args):
        amount: float = Field(ge=-100, le=100, description="Percentage from center")

    @app.state.studio_actions.action("percent_balance", Balance, group="timeline", scope="clip",
                                     label="Pan by percentage", label_zh="按百分比调整声像",
                                     description="Set the selected clip's absolute stereo position in percent.",
                                     available=lambda chat: "timeline_clip" in timeline_ops.catalog(chat))
    def balance(chat, steps):
        return timeline_ops.prepare(chat, [dict(op="timeline_clip", pan=steps[0]["amount"] / 100)])

    return app


if __name__ == "__main__":
    case = WorkspaceCase()
    case.setUp()
    os.environ["KAKAPO_LOCAL_MODELS"] = str(Path(case.ws, "local-registry"))
    practice_clip(case.ws)
    # An obsolete download for the storage UI. Only write inside this disposable workspace.
    cached = Path(case.ws, "work/models/hub/models--old--example/snapshots/main/model.bin")
    cached.parent.mkdir(parents=True)
    with cached.open("wb") as f:
        f.truncate(2 ** 20)
    Path(case.ws, "audition.wav").write_bytes(wav_bytes(3, freq=391))
    Path(case.ws, "picker-reference.wav").write_bytes(wav_bytes(8, freq=391))
    case.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")], "阿明": [clip("m1", audio="audition.wav", dur=3)]})
    case.write_json("clone/bank/voice_cards.json", {"阿明": {"profile": {}, "sound": {}}})
    # Silence only the disposable browser workspace, before any editor scripts run.
    quiet = Path(__file__).with_name("quiet.js").read_text()
    html = server.studio_html()
    assert "<head>" in html
    page = html.replace("<head>", f"<head><script>{quiet}</script>", 1)
    engine = speech_engine(case, start=True)
    model = ScriptedModel()
    try:
        with (
            patch.object(server, "studio_html", return_value=page),
            patch.object(setup, "state", installed),
            patch.multiple(server.llm, ready=lambda: False, ensure=unavailable, unload=lambda: None),
            model.patches(),
        ):
            port = int(os.environ.get("KAKAPO_E2E_PORT", 18793))
            uvicorn.run(test_studio(engine, model), host="127.0.0.1", port=port, log_level="warning")
    finally:
        engine.close()
        case.tearDown()
