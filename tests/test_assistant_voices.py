"""Conversation actions over synthetic recordings and a local stand-in for the speech worker."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kakapo import config
from kakapo.project.model import ProjectError
from kakapo.studio.conversation import library
from kakapo.tts import banks
from tests.helpers import WorkspaceCase, clip, speech_engine
from tests.test_projects_api import wav_bytes


class TestAssistantVoices(WorkspaceCase):
    def setUp(self):
        super().setUp()
        bank = {}
        for i, (name, key) in enumerate([("Host", "old"), ("Host", "chosen"), ("Guest", "away"), ("May", "spring"), ("小林", "lin")]):
            path = Path(self.ws) / (key + ".wav")
            path.write_bytes(wav_bytes(2, freq=200 + i * 100))
            bank.setdefault(name, []).append(clip(key, audio=path.name, dur=2))
        self.write_json("clone/bank/bank.json", bank)
        self.engine = speech_engine(self, version="drama3")
        self.engine.ref_clips = 2
        self.engine.meta["standing"] = {"Host": "chosen"}
        self.studio = SimpleNamespace(
            workflow=SimpleNamespace(engine=self.engine, narration=object(), plans=object(), shelf=object()),
            url_of=lambda path: "/" + path.name, design_voice=Mock(return_value={"job": "synthetic"}),
            voice_status=lambda job: {"state": "done"},
        )

    def audition(self, name, text, project=None, *, commercial=None):
        # The typed audition path: a voice name and a line, as the narration audition tool passes them.
        return library.voice(self.studio, {"workspace": "voices", "voice": "Host"}, project,
                             lambda en, cn: en, name=name, line=text, commercial=bool(commercial))

    def test_unknown_voice_never_falls_back_to_the_selected_one(self):
        for name in ("Zoe", "小雨", ""):
            card = self.audition(name, "Come back")
            assert card["action"] == "voices" and "execute" not in card
        assert self.engine.status()["loads"] == 0

    def test_confirm_preserves_actor_and_exact_line_for_review(self):
        banks.set_rights(self.ws, self.engine.bank_name, ["Host"], "consent", "private note")
        result = dict(text="Welcome", model="Stand-in", url="/new.wav", review=None)
        with patch.object(library.voice_audition, "audition", return_value=result) as audition:
            card = self.audition("Host", "Welcome")
            assert (card["scope"], card["detail"]) == ("Host", "Welcome") and card["confirm"]
            assert "Consent" in repr(card["details"]) and "private note" not in repr(card)
            audition.assert_not_called()
            done = card["execute"]()
            request = audition.call_args.args[2]
        assert (request.voice, request.ref_id, request.text) == ("Host", "chosen", "Welcome")
        assert [a["url"] for a in done["audio"]] == ["/chosen.wav", "/new.wav"]
        assert "Review unavailable" in repr(done["details"])

    def test_changes_to_primary_support_or_rights_invalidate_approval(self):
        with patch.object(library.voice_audition, "audition") as audition:
            card = self.audition("Host", "Welcome")
            self.engine.meta["standing"]["Host"] = "old"
            with self.assertRaises(ProjectError):
                card["execute"]()
            card = self.audition("Host", "Welcome")
            (Path(self.ws) / "chosen.wav").write_bytes(wav_bytes(1, freq=460))
            with self.assertRaises(ProjectError):
                card["execute"]()
            card = self.audition("Host", "Welcome")
            banks.set_rights(self.ws, self.engine.bank_name, ["Host"], "licensed")
            with self.assertRaises(ProjectError):
                card["execute"]()
            audition.assert_not_called()
        assert self.engine.status()["loads"] == 0

    def test_commercial_scope_checks_reference_and_model_eligibility(self):
        # Commercial use is a typed choice or the project's policy, never a word in the request.
        assert "execute" not in self.audition("Host", "Welcome", commercial=True)
        assert "execute" not in self.audition("Host", "Welcome", SimpleNamespace(policy="commercial-safe"))
        assert "execute" in self.audition("Host", "This is an ad")
        banks.set_rights(self.ws, self.engine.bank_name, ["Host"], "mine")
        self.engine.bank["Host"][0]["made"] = config.BREEZE
        card = self.audition("Host", "Welcome", commercial=True)
        assert "execute" not in card and "commercial" in card["warning"]

    @patch.object(library.voices_api, "breeze_ready", return_value=True)
    def test_design_protects_existing_names_and_respects_policy_and_readiness(self, ready):
        def design(fields, project=None, zh=False):
            return library.design(self.studio, project, lambda en, cn: cn if zh else en, **fields)

        # Name, description and language are the model's typed fields.
        assert "execute" not in design(dict(name="host", description="a calm, deep voice"))
        request = dict(name="Hazel", description="a gentle, mature voice")
        assert "execute" not in design(request, SimpleNamespace(policy="commercial-safe"))
        assert "execute" not in design(dict(request, commercial=True))
        ready.return_value = False
        assert "Models" in design(request)["detail"]
        ready.return_value = True
        card = design(request)
        ready.return_value = False
        with self.assertRaises(ProjectError):
            card["execute"]()
        ready.return_value = True
        card = design(request)
        self.engine.bank["HAZEL"] = self.engine.bank["Guest"]
        with self.assertRaises(ProjectError):
            card["execute"]()
        self.studio.design_voice.assert_not_called()
        made = design(dict(name="紫桐", description="温柔沉静的女声", lang="zh"), zh=True)
        assert "非商业" in made["warning"]
        assert made["execute"]()["refresh"] == "voices"
        task = self.studio.design_voice.call_args.args[0]
        assert (task.name, task.description, task.lang, task.book) == ("紫桐", "温柔沉静的女声", "zh", None)
