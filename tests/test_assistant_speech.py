"""An actor name must never become a line, or a quoted line an instruction."""
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kakapo.project.artifacts import sha256_file
from kakapo.project.model import ProjectError
from kakapo.project.store import ProjectStore
from kakapo.runtime.executor import Executor
from kakapo.studio.conversation import speech, tasks
from kakapo.tts import banks
from tests.helpers import WorkspaceCase, clip, speech_engine
from tests.test_projects_api import wav_bytes


def english(en, zh):
    return en


@pytest.mark.parametrize("words, spoken", [
    ("At 30 seconds, export the mix as MP3.", "en"), ("2035.", "zh"), ("在第三秒停止。", "zh"),
    ("こんにちは", "ja"), ("안녕하세요", "ko"), ("2026", "zh"),
])
def test_spoken_language_comes_from_the_typed_words(words, spoken):
    # The spoken language is read from the words to say, never from the request around them.
    # Digits alone fall back to the default.
    assert speech.language(words, "zh") == spoken


class TestSpeechInConversation(WorkspaceCase):
    def setUp(self):
        super().setUp()
        for index, name in enumerate(("first", "standing", "host")):
            (Path(self.ws) / f"{name}.wav").write_bytes(wav_bytes(3, sr=24000, freq=200 + index * 130))

        def sample(key):
            return clip(key, dur=3., audio=f"{key}.wav")

        self.write_json("clone/bank/bank.json", {"Host": [sample("host")], "Guest": [sample("first"), sample("standing")]})
        self.engine = speech_engine(self, version="drama3")
        self.engine.meta["standing"] = {"Guest": "standing"}
        self.rights("consent")
        self.store = ProjectStore(self.ws)
        self.pid = self.store.create("Cabin").id
        key = self.store.artifacts.put_bytes(wav_bytes(2, sr=24000, freq=320), "wav")
        self.before, _ = self.store.attach_media(self.pid, "Opening", key)
        # speech_engine supplies an MLX stand-in registry on every host. Match its
        # manifest platform even when the test runner itself is on Linux or Windows.
        self.executor = Executor(self.ws, self.engine.speech.registry, self.engine.speech.pool, self.store.artifacts,
                                 self.store, platform="darwin-arm64", installed=lambda: {"fishaudio.drama3"}, budget=lambda: 100.)
        self.studio = SimpleNamespace(workflow=SimpleNamespace(engine=self.engine, plans=self.executor),
                                      listen=lambda label, data: dict(label=label, size=len(data)))
        self.enterContext(patch.object(tasks, "review_draft", return_value=[]))

    def rights(self, basis):
        banks.set_rights(self.ws, self.engine.bank_name, ["Guest"], basis, "private note")

    def speak(self, text, voice=None):
        """The model's typed speech call. Voice rights and the licence policy are checked on the typed name."""
        from kakapo.studio.conversation import pipeline

        chat = SimpleNamespace(studio=self.studio, project=self.store.load(self.pid), ctx={"lang": "en"}, t=english,
                               attachments={})
        step = dict(op="speak/1", text=text, **({"voice": voice} if voice else {}))
        return pipeline.prepare(chat, [step])

    def test_real_speak_binding_persists_authorized_standing_clip_and_review_is_reversible(self):
        for text, lang in [("Host, come back.", "en"), ("Host，明天见。", "zh"), ("Arrive at 3.", "en")]:
            with self.subTest(text=text):
                first = self.speak(text, "Guest")
                assert self.ws not in repr(first) and "private note" not in repr(first)
                preview = first["render"](Event())
                assert self.store.load(self.pid).clips == self.before.clips
                saved = preview["execute"]()
                current = self.store.load(self.pid)
                made, = [c for c in current.clips.values() if c.id not in self.before.clips]
                assert preview["audio"] == [dict(label="Full take", url=f"/api/artifacts/{made.take}/audio")]
                assert (made.payload["text"], made.payload["lang"]) == (text, lang)
                voice = made.payload["voice"]
                assert (voice["name"], voice["ref_id"], voice["bank"]) == ("Guest", "standing", self.engine.bank_name)
                assert voice["refs"] == [dict(audio=sha256_file(Path(self.ws) / "standing.wav"), text="text of standing")]
                saved["undo"]()
                assert self.store.load(self.pid).clips == self.before.clips

    def test_no_ticket_for_clone_only_model_without_a_recording(self):
        for text in ["Hello", "Welcome"]:
            with self.assertRaisesRegex(ProjectError, "needs a reference"):
                self.speak(text)
        assert not self.executor.jobs

    def test_actor_permission_revalidated_before_render_and_before_publish(self):
        offer = self.speak("Hello.", "Guest")
        self.rights("unknown")
        with self.assertRaises(ProjectError):
            offer["render"](Event())
        assert not self.executor.jobs
        self.rights("consent")
        preview = self.speak("Hello.", "Guest")["render"](Event())
        self.rights("unknown")
        with self.assertRaises(ProjectError):
            preview["execute"]()
        assert self.store.load(self.pid).clips == self.before.clips

    def test_stale_reference_cannot_be_used_or_saved(self):
        offer = self.speak("Hello.", "Guest")
        self.engine.meta["standing"]["Guest"] = "first"
        with self.assertRaises(ProjectError):
            offer["render"](Event())
        assert not self.executor.jobs
        preview = self.speak("Hello.", "Guest")["render"](Event())
        (Path(self.ws) / "first.wav").write_bytes(wav_bytes(3, freq=630))
        with self.assertRaises(ProjectError):
            preview["execute"]()
        assert self.store.load(self.pid).clips == self.before.clips

    def test_actor_in_a_commercial_policy_project_requires_manual_review(self):
        project = self.store.load(self.pid)
        project.policy = "commercial-safe"
        self.store.save(project)
        with self.assertRaisesRegex(ProjectError, "licence policy"):
            self.speak("Hello.", "Guest")
