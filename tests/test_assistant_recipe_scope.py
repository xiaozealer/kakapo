"""Real recipe bindings and synthetic local workers. No model files or human recordings."""
import io
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import soundfile as sf

from kakapo.project.model import ProjectError
from kakapo.studio.conversation import preview, review, tasks
from kakapo.studio.review_session import Reviewer
from tests.test_bindings_more import PlanCase


class TestAssistantRecipes(PlanCase):
    SECS = 6.  # Three complete two-second cues.

    def setUp(self):
        super().setUp()
        self.studio = SimpleNamespace(workflow=SimpleNamespace(plans=self.ex),
                                      listen=lambda label, data: dict(label=label, size=len(data)))

    def ask(self, recipe, args=None):
        # The registry binds the recipe and its typed arguments; no second router reads the request.
        director = SimpleNamespace(available=False)
        return tasks.propose(self.studio, self.project(), {"lang": "en", "clip": self.clip},
                             None, director, lambda en, zh: en, recipe=recipe, recipe_args=args or {})


    def test_model_supplied_voice_references_never_reach_recipe_validation(self):
        # A model never supplies a recording, artifact key or file path as a voice reference.
        with patch.object(tasks.recipes, "plan") as plan:
            for intent, key, value in [
                ("change-voice", "voice", self.clip),
                ("change-voice", "voice", self.source_key),
                ("change-voice", "voice", str(self.artifacts.path(self.source_key))),
            ]:
                with self.subTest(intent=intent, key=key):
                    reply = self.ask(intent, {key: value, "pitch_mode": "preserve", "pitch_shift": 0})
                    assert not reply or ("confirm" not in reply and value not in str(reply))
            plan.assert_not_called()

    def test_plugin_dub_uses_host_voice_and_approval_path(self):
        from tests.test_recipe_ops import invoke

        folder = Path(self.reg.get("test.translate").folder) / "recipes"
        folder.mkdir(exist_ok=True)
        template = Path("src/kakapo/recipes/translate.toml").read_text().split("[[intent]]")[-1]
        template = template.replace('id = "dub"', 'id = "localdub"').replace("Dub into", "Local dub into").replace("配成", "本地配成")
        (folder / "dub.toml").write_text('group = "translate"\n[[intent]]' + template)
        before = self.project()
        chat = SimpleNamespace(studio=self.studio, project=before, ctx={"lang": "en", "clip": self.clip},
                               previous={}, t=lambda en, zh: en, message="Dub the recording into Chinese")
        card = invoke(chat, to="zh")
        assert not self.ex.jobs and card.get("render")
        result = card["render"](Event())
        assert self.project() == before and len(result["audio"]) == 3
        saved = result["execute"]()
        lines = [c for c in self.project().clips.values() if c.kind == "speech"]
        assert len(lines) == 3 and all(line.payload["lang"] == "zh" for line in lines)
        saved["undo"]()
        assert preview.fingerprint(before) == preview.fingerprint(self.project())

    def test_typed_dub_has_the_same_preview_approval_and_undo_path(self):
        from kakapo.studio.conversation import planning, workflows

        before = self.project()
        chat = SimpleNamespace(studio=self.studio, project=self.project(), ctx={"lang": "zh", "clip": self.clip},
                               previous={}, model=SimpleNamespace(available=False), t=lambda en, zh: zh,
                               message="把这段录音配成中文，保留背景音")
        planner = planning.Planner(workflows._transcripts(chat))
        card = planner.prepare(chat, planner.validate({"steps": [dict(op="dub", to="zh")]}))
        assert not self.ex.jobs and card.get("render")
        result = card["render"](Event())
        assert self.project() == before and len(result["audio"]) == 3
        saved = result["execute"]()
        lines = [c for c in self.project().clips.values() if c.kind == "speech"]
        assert len(lines) == 3 and all(line.payload["lang"] == "zh" for line in lines)
        saved["undo"]()
        assert preview.fingerprint(before) == preview.fingerprint(self.project())

    def test_full_dub_uses_approved_source_and_returns_one_editable_line_per_segment(self):
        before = self.project()
        before.remote = True
        self.store.save(before)
        start = self.ex.start

        def local(pid, steps, *, preview_store):
            assert preview_store.load(pid).remote is False
            return start(pid, steps, preview_store=preview_store)

        ticket = self.ask("dub", {"to": "zh"})
        with patch.object(self.ex, "start", side_effect=local):
            result = ticket["render"](Event())
        assert self.project() == before
        assert len(result["audio"]) == 3 and all(entry["size"] > 0 for entry in result["audio"])
        assert all(f"part {index} → [zh] part {index}" in str(result["details"]) for index in [1, 2, 3])
        saved = result["execute"]()
        after = self.project()
        assert after.remote is True
        assert after.clip(self.clip).takes[0] == self.source_key
        backing = self.artifacts.record(after.clip(self.clip).take)
        assert backing["op"] == "separate/1" and backing["inputs"] == [self.source_key]
        [speech] = [c for c in after.clips.values() if c.payload.get("stem") == "speech"]
        assert after.track(speech.track).mute and speech.checks["transcript"]["take"] == speech.take
        lines = [c for c in after.clips.values() if c.kind == "speech"]
        assert len(lines) == 3 and len({c.track for c in lines}) == 1
        assert [self.store.times(after)[c.id][0] for c in lines] == [3., 5., 7.]
        for n, line in enumerate(lines, 1):
            assert line.payload["source"] == {"clip": speech.id, "segment": f"s{n}"}
            assert line.payload["lang"] == "zh" and line.take
        saved["undo"]()
        assert preview.fingerprint(before) == preview.fingerprint(self.project())

    def test_worker_reporting_cut_off_translation_is_rejected_even_on_cache_hit(self):
        before = self.project()
        run = self.pool.run

        def incomplete(plugin, op, items, *args, **kwargs):
            result = run(plugin, op, items, *args, **kwargs)
            if op == "translate/1":
                result["items"][0]["flags"] = ["cut_off"]
            return result

        with patch.object(self.pool, "run", side_effect=incomplete), pytest.raises(ProjectError, match="translation"):
            self.ask("dub", {"to": "zh"})["render"](Event())
        with pytest.raises(ProjectError, match="translation"):
            self.ask("dub", {"to": "zh"})["render"](Event())
        assert self.runs("test.translate") == 1 and self.project() == before

    def test_changed_source_or_spoken_audio_cannot_enter_the_saved_dub(self):
        before = self.project()
        result = self.ask("dub", {"to": "zh"})["render"](Event())
        status = self.ex.status(next(iter(self.ex.jobs)))
        self.artifacts.path(status["steps"][-1]["artifacts"][0]).write_bytes(b"changed")
        with pytest.raises(ProjectError, match="preview changed"):
            result["execute"]()
        ticket = self.ask("dub", {"to": "zh"})
        self.artifacts.path(self.source_key).write_bytes(b"changed")
        with pytest.raises(ProjectError, match="recording"):
            ticket["render"](Event())
        assert len(self.ex.jobs) == 1 and self.project() == before

    def test_even_an_identical_copy_outside_the_cache_cannot_supply_preview_audio(self):
        before = self.project()
        ticket = self.ask("dub", {"to": "zh"})
        original = self.artifacts.path(self.source_key)
        copy = self.store.workspace / "talk.wav"
        assert original.read_bytes() == copy.read_bytes()
        original.unlink()
        original.symlink_to(copy)
        with pytest.raises(ProjectError, match="recording"):
            ticket["render"](Event())
        assert not self.ex.jobs and self.project() == before

    def test_review_audio_and_transcript_preview_respect_the_trim(self):
        self.store.change_clip(self.p.id, self.clip, trim={"start_s": 2., "end_s": 4.})
        self.studio.reviewer = Reviewer(self.store, self.ex)
        self.studio.listen = lambda label, data: dict(label=label, duration=sf.info(io.BytesIO(data)).duration)
        result = review.review(self.studio, self.project(), self.clip, lambda en, zh: en)["execute"]()
        assert result["audio"][0]["duration"] == 2.
        ticket = self.ask("transcribe")
        assert "full take" in str(ticket["details"])
        result = ticket["render"](Event())
        assert "part 2" in result["details"] and "part 1" not in result["details"] and "part 3" not in result["details"]
        assert "/api/artifacts" not in str(result["audio"])

    def test_spoken_review_distinguishes_line_wide_findings_from_located_issues(self):
        project = self.project()
        line = (3., 6., project.clip(self.clip), None)
        report = dict(checked=["script"], missing=[], uncertain=[], findings=[
            dict(message="acting", at_s=None), dict(message="word", at_s=.25)])
        with patch.object(review, "inspect", return_value=report) as inspect:
            rows = review.spoken(self.store, self.ex, project, [line], "game_dialogue",
                                 lambda en, zh: en, Event(), scripts=["Approved line"])
        assert inspect.call_args.args[-1]["script"] == "Approved line"
        assert "3.00 s · 6.00 s · Whole line · acting" in rows and "3.25 s · word" in rows
