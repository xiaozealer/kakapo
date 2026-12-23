"""Exercise shared Director translation with synthetic local ASR and TTS workers."""

import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kakapo import config, director_profile
from kakapo.project.model import ProjectError
from kakapo.studio.conversation import preview, shared_dub, tasks
from tests.test_bindings_more import PlanCase


class Shared(PlanCase):
    """A Director folder with an evaluated profile, and a stand-in for its local completion."""
    SECS = 6.

    def setUp(self):
        super().setUp()
        self.folder = Path(self.ws) / "candidate"
        self.folder.mkdir()
        for name in ("config.json", "tokenizer.json", "model.safetensors"):
            (self.folder / name).write_text("{}")
        self.profile = self.folder / director_profile.PROFILE
        self.profile.write_text(json.dumps(dict(version=1, files=director_profile.fingerprint(self.folder),
                                                tasks=dict(translate=True))))
        self.enterContext(patch.object(config, "llm_path", return_value=self.folder))
        self.studio = SimpleNamespace(workflow=SimpleNamespace(plans=self.ex),
                                      listen=lambda label, data: dict(label=label, size=len(data)))
        self.asked = []

        def translate(prompt, schema, *, max_tokens):
            self.asked.append(json.loads(prompt.splitlines()[-1]))
            return json.dumps({k: "第" + k[1:] + "段" for k in schema["required"]}), {}

        self.director = SimpleNamespace(model=self.folder.name, available=True, complete=translate,
                                        bind=lambda p: self.director, ask=lambda *_a, **_kw: {
                                            "steps": [dict(intent="dub", clip=self.clip, params=[dict(name="to", value="zh")])]})

    def ask(self, previous=None, *, to="zh"):
        # The registry binds the recipe and its typed arguments. The request's words play no part.
        return tasks.propose(self.studio, self.project(), {"lang": "en", "clip": self.clip},
                             previous and previous["state"], self.director, lambda en, zh: en,
                             recipe="dub", recipe_args={"to": to})

    def runs(self, plugin_id):
        return (self.pool.stats(self.reg.get(plugin_id)) or {}).get("runs", 0)


class TestShared(Shared):

    def test_shared_dub_needs_words_then_audio_approval(self):
        original = self.project()
        ticket = self.ask()
        assert ticket["confirm"] == "Preview translated lines", ticket
        assert not self.ex.jobs and not self.asked
        text = ticket["render"](Event())
        assert len(self.asked) == 1 and "part 1" in str(text["details"]) and "第1段" in str(text["details"]), text
        assert self.asked[0]["lines"]["w1"]["seconds"] == 2.
        assert self.runs("test.translate") == 0 and not self.runs("test.tone")
        assert "execute" not in text and "audio" not in text
        assert self.project() == original
        audio = text["render"](Event())
        assert len(audio["audio"]) == 3 and self.project() == original
        assert self.runs("test.translate") == 0 and len(self.asked) == 1
        applied = audio["execute"]()
        final = self.project()
        clips = [c for c in final.clips.values() if c.kind == "speech"]
        assert len(clips) == 3
        assert [c.payload["text"] for c in clips] == ["第1段", "第2段", "第3段"]
        assert [self.store.times(final)[c.id][0] for c in clips] == [3., 5., 7.]
        assert [c.payload["fit_s"] for c in clips] == [2., 2., 2.]
        record = self.artifacts.record(clips[0].extra["translation"]["artifact"])
        assert record["plugin"].startswith("kakapo.local-director@")
        assert record["licence"]["commercial_use"] == "unknown"
        applied["undo"]()
        assert preview.fingerprint(original) == preview.fingerprint(self.project())


    def test_reject_incomplete_draft_and_never_open_unrequested_workers(self):
        assert self.run_plan([dict(op="transcribe/1", clip=self.clip)])["state"] == "done"
        before = self.project()
        ticket = self.ask()
        for raw, usage in [
            ('{"w1":"一","w2":"二"}', {}),
            ('{"w1":"一","w1":"四","w2":"二","w3":"三"}', {}),
            ('{"w1":"一","w2":" ","w3":"三"}', {}),
            ('{"w1":"part 1","w2":"二","w3":"三"}', {}),
            ('{"w1":"第2段","w2":"第1段","w3":"三"}', {}),
            ('{"w1":"一","w2":"二","w3":"三"}', {"completion_tokens":320}),
        ]:
            with patch.object(self.director, "complete", return_value=(raw, usage)):
                answer = ticket["render"](Event())
                assert not answer.get("execute") and not answer.get("render")
                assert "dedicated translator" in answer["warning"]
        assert self.runs("test.translate") == 0 and not self.runs("test.tone")
        assert self.project() == before


    def test_a_wrong_script_or_changed_number_goes_back_to_the_model_once(self):
        ticket = self.ask()
        for first, note in [('{"w1":"part 1","w2":"二","w3":"三"}', "w1: write the translation in"),
                            ('{"w1":"第2段","w2":"第1段","w3":"三"}', "w1: keep the source's numbers (1)")]:
            prompts = []

            def complete(prompt, schema, *, max_tokens, first=first):
                prompts.append(prompt)
                good = json.dumps({k: "第" + k[1:] + "段" for k in schema["required"]})
                return (first if len(prompts) == 1 else good), {}

            with patch.object(self.director, "complete", side_effect=complete):
                answer = ticket["render"](Event())
            # The note names the problem; the second answer is used.
            assert note in prompts[1] and note not in prompts[0], prompts[1]
            assert "part 1 · 第1段" in str(answer["details"]), answer

    def test_existing_policy_decides_the_translator(self):
        self.ex.prefer = lambda op, ready: ("test.translate" if op == "translate/1" else None, None)
        assert self.ask()["confirm"] != "Preview translated lines"
        self.ex.prefer = None
        self.ex.policy = "commercial-safe"
        assert self.ask().get("confirm") != "Preview translated lines"
        self.ex.policy = None
        self.profile.unlink()
        assert self.ask()["confirm"] != "Preview translated lines"
        assert not self.ex.jobs

    def test_draft_works_without_registered_translation_plugin(self):
        installed = self.ex.ready()
        self.ex.installed = lambda: installed - {"test.translate"}
        assert self.ask()["confirm"] == "Preview translated lines"

    def test_cancelled_preview_or_changed_model_cannot_create_voices(self):
        before = self.project()
        ticket = self.ask()
        cancel = Event()
        cancel.set()
        with pytest.raises(ProjectError):
            ticket["render"](cancel)
        assert not self.asked and not self.ex.jobs
        text = ticket["render"](Event())
        (self.folder / "model.safetensors").write_text("replacement")
        with pytest.raises(ProjectError, match="model changed"):
            text["render"](Event())
        assert self.project() == before and self.runs("test.tone") == 0

    def test_changed_timeline_stops_voice_render(self):
        text = self.ask()["render"](Event())
        self.store.change_clip(self.p.id, self.clip, gain_db=-3.)
        with pytest.raises(ProjectError, match="timeline changed"):
            text["render"](Event())
        assert self.runs("test.tone") == 0


    def test_reject_unsupported_asr_language_after_separation(self):
        run = self.pool.run

        def other_language(plugin, op, *args, **kwargs):
            result = run(plugin, op, *args, **kwargs)
            if op == "transcribe/1":
                for row in result["items"]:
                    row["lang"] = "fr"
            return result

        before = self.project()
        with patch.object(self.pool, "run", side_effect=other_language):
            reply = self.ask()["render"](Event())
        assert "dedicated translator" in reply["warning"]
        assert not self.asked and not reply.get("render")
        assert self.project() == before
        assert not self.runs("test.translate") and not self.runs("test.tone")

    def test_recheck_original_media_before_voice_preview(self):
        text = self.ask()["render"](Event())
        self.artifacts.path(self.source_key).write_bytes(b"corrupt")
        with pytest.raises(ProjectError, match="recording or preview changed"):
            text["render"](Event())
        assert not self.runs("test.tone")

    def test_reference_warnings_use_actual_span_and_model_guidance(self):
        segments = [dict(speaker="A", start=0., end=.5), dict(speaker="B", start=.6, end=1.4),
                    dict(speaker="A", start=1.5, end=5.), dict(speaker="B", start=6., end=8.)]
        voice = SimpleNamespace(seconds=(3., 15.))
        messages = list(shared_dub._reference_notes(segments, voice, lambda en, zh: en))
        assert "nearby" in messages[0][0] and len(messages[0]) == 1
        assert "nearby" in messages[1][0] and "2.00 s" in messages[1][1]
        assert messages[2] == [] and "2.00 s" in messages[3][0]
        for segment in segments:
            segment.update(start=0., end=.5)
        assert all("0.50 s" in line[0] for line in shared_dub._reference_notes(segments, None, lambda en, zh: en))


class TestLocalModels(Shared):
    """Any compatible installed local language model, once the workspace opts in: no evaluated profile needed, the
    dedicated translator's languages, the same policy, explicit choices, timing and cancellation."""

    def setUp(self):
        super().setUp()
        self.profile.unlink()  # a plain local model: nothing evaluated it
        self.opted = True
        self.enterContext(patch.object(config, "local_translation", side_effect=lambda: self.opted))

        def translate(prompt, schema, *, max_tokens):
            self.asked.append(json.loads(prompt.splitlines()[-1]))
            self.prompts.append(prompt)
            return json.dumps({k: ("partie " if "French" in prompt else "第") + k[1:] + ("" if "French" in prompt else "段")
                               for k in schema["required"]}), {}

        self.prompts = []
        self.director.complete = translate

    def test_missing_model_and_runtime_changes_do_not_authorize_a_preview(self):
        from kakapo.studio.conversation import shared_translate

        with patch.object(config, "llm_path", return_value=None):
            assert shared_translate.choose(self.ex, self.project(), self.director, "fr", source="en") is None
        with patch.object(director_profile, "fingerprint", side_effect=AssertionError("unnecessary weight read")):
            choice = shared_translate.choose(self.ex, self.project(), self.director, "fr", source="en")
        (self.folder / ".voice-source.json").write_text('{"runtime":"mlx-vlm"}')
        with pytest.raises(ProjectError, match="model changed"):
            choice.check(Event(), lambda en, zh: en)

    def test_retry_rechecks_the_opt_in(self):
        from kakapo.studio.conversation import shared_translate

        choice = shared_translate.choose(self.ex, self.project(), self.director, "fr", source="en")
        calls = []

        def rejected(*args, **kwargs):
            calls.append(True)
            self.opted = False
            return '{"w1":"Hello"}', {}

        self.director.complete = rejected
        item = {"from": "en", "to": "fr", "segments": [dict(id="a", text="Hello", dur_s=2.)]}
        with pytest.raises(ProjectError, match="model changed"):
            choice.run(item, Event(), lambda en, zh: en)
        assert len(calls) == 1

    def test_off_unless_opted_in(self):
        self.opted = False
        assert self.ask()["confirm"] != "Preview translated lines"
        assert not self.asked

    def test_opted_in_a_local_model_drafts_another_language_at_the_same_timing(self):
        from kakapo.studio.conversation import shared_translate

        # text only (a transcript's translation): French, from the line's seconds at the dedicated translator's rate
        choice = shared_translate.choose(self.ex, self.project(), self.director, "fr", source="en")
        assert choice is not None and not choice.evaluated
        assert "French" in choice.describe(lambda en, zh: en, "fr") and self.folder.name in choice.describe(lambda en, zh: en, "fr")
        item = {"from": "en", "to": "fr", "context": "a kitchen", "segments": [
            dict(id="a", text="part 1", dur_s=2.), dict(id="b", text="part 2", dur_s=4.)]}
        result = choice.run(item, Event(), lambda en, zh: en)
        assert result == dict(segments=[dict(id="a", text="partie 1"), dict(id="b", text="partie 2")], flags=[])
        assert self.asked[0] == dict(topic="a kitchen", lines=dict(w1=dict(text="part 1", seconds=2., limit=5),
                                                                    w2=dict(text="part 2", seconds=4., limit=10)))
        assert "from English into French" in self.prompts[0] and "soft target in French words" in self.prompts[0]
        assert self.runs("test.translate") == 0
        # a cancelled run stops before the model is asked
        cancel = Event()
        cancel.set()
        with pytest.raises(ProjectError):
            choice.run(item, cancel, lambda en, zh: en)
        assert len(self.asked) == 1
        # a dub still needs a speech model that speaks the language: none here does
        assert self.ask(to="fr").get("confirm") != "Preview translated lines"

    def test_english_to_mandarin_keeps_working_without_a_profile(self):
        ticket = self.ask()
        assert ticket["confirm"] == "Preview translated lines"
        assert "local language model" in ticket["detail"]
        text = ticket["render"](Event())
        assert "第1段" in str(text["details"]) and self.asked[0]["lines"]["w1"]["limit"] == 9

    def test_explicit_choices_and_policy_still_decide(self):
        self.ex.prefer = lambda op, ready: ("test.translate" if op == "translate/1" else None, None)
        assert self.ask()["confirm"] != "Preview translated lines"  # a translate/1 model chosen for the step
        self.ex.prefer = None
        self.ex.policy = "commercial-safe"
        assert self.ask().get("confirm") != "Preview translated lines"
        self.ex.policy = None
        assert not self.asked and not self.ex.jobs

    def test_a_language_outside_the_dedicated_translators_is_left_to_it(self):
        from kakapo.studio.conversation import shared_translate

        identity = (self.folder, {}, False, True)
        assert shared_translate._languages(identity, "en", "fr") is shared_translate.GENERIC
        assert shared_translate._languages(identity, "en", "en") is None
        assert shared_translate._languages(identity, "en", "th") is None
        assert shared_translate._languages((self.folder, {}, True, False), "en", "fr") is None  # evaluated pair only
        assert shared_translate._languages((self.folder, {}, True, False), "zh", "en") is shared_translate.LANGS

    def test_turning_it_off_stops_a_preview_and_a_bad_draft_names_the_model(self):
        before = self.project()
        ticket = self.ask()
        self.opted = False
        with pytest.raises(ProjectError, match="model changed"):
            ticket["render"](Event())
        self.opted = True
        with patch.object(self.director, "complete", return_value=('{"w1":"一"}', {})):
            answer = self.ask()["render"](Event())
        assert self.folder.name in answer["detail"] and "dedicated translator" in answer["warning"], answer
        assert self.project() == before and self.runs("test.tone") == 0


def test_every_opted_in_language_has_a_length_unit_and_a_script_check():
    from kakapo.studio.conversation import shared_translate as st

    for target, unit, limit, good, wrong in [
            ("ja", "Japanese characters", 14, "こんにちは", "hello"), ("ko", "Korean syllables", 10, "안녕하세요", "hello"),
            ("ru", "Russian words", 5, "привет", "hello"), ("zh", "Chinese characters", 9, "你好", "hello"),
            ("de", "German words", 5, "hallo Welt", "你好")]:
        prompt, schema = st._prompt("en" if target != "en" else "zh", target, [dict(text="hello there", dur_s=2.)], "")
        assert f"soft target in {unit}" in prompt and json.loads(prompt.splitlines()[-1])["lines"]["w1"]["limit"] == limit
        assert st._checked(good, "hello there", target, "w1") == good
        with pytest.raises(st.Feedback, match=f"write the translation in {st.GENERIC[target]}"):
            st._checked(wrong, "hello there", target, "w1")
    assert set(st.GENERIC) >= set(st.LANGS)
