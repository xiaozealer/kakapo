"""Voice auditions use synthetic WAVs, stand-in speech workers and no personal recordings."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from kakapo import config, feedback
from kakapo.studio import listening, server
from kakapo.tts import banks
from tests.helpers import WorkspaceCase, clip, speech_engine
from tests.test_projects_api import wav_bytes


class TestVoiceAudition(WorkspaceCase):
    def setUp(self):
        super().setUp()
        for i, name in enumerate(("host", "guest", "support")):
            (Path(self.ws) / (name + ".wav")).write_bytes(wav_bytes(3, freq=220 + i * 280))

        def sample(name, **data):
            return clip(name, dur=3, audio=name + ".wav", **data)

        self.write_json("clone/bank/bank.json", {
            "Host": [sample("host"), sample("support", made=config.BREEZE)],
            "Guest": [sample("guest")],
        })
        self.write_json("clone/bank/voice_cards.json", {
            "Guest": {"designed": {"model": config.BREEZE, "description": "Clear and quiet."}},
        })
        banks.set_rights(self.ws, "default", ["Host"], "consent", "test note stays private")
        self.engine = speech_engine(self, version="drama3")
        self.engine.ref_clips = 2
        self.client = self.enterContext(TestClient(server.create_app(self.engine, line_checker=None)))
        self.request = dict(voice="Host", bank=self.engine.bank_name, plugin=self.engine.plugin().id,
                            ref_id="host", text="Will we be home before dark?")

    def audition(self, **changes):
        return self.client.post("/api/voices/audition", json={**self.request, **changes})

    def test_actual_render_references_and_partial_review_leave_cast_and_chapter_untouched(self):
        url = "/api/books/000000000000/chapters/1"
        data = dict(lines=[dict(text="Stay here.", voice="Host")], text="Stay here.")
        assert self.client.put(url + "/lines", json=data).is_success
        before = self.client.get(url).json()
        default = self.engine.pick_ref("Host")["id"]
        with patch.object(feedback.Record, "take", side_effect=AssertionError("not a selected take")):
            response = self.audition(support_ref_id="support")
        assert response.is_success, response.text
        assert "test note" not in response.text
        result = response.json()
        assert result["source"]["basis"] == "consent"
        assert result["source"]["review_policy"] == "commercial-safe"
        assert result["source"]["breeze"]
        assert result["supporting"][0]["id"] == "support"
        ref = self.client.get(result["reference"]["url"])
        made = self.client.get(result["url"])
        assert ref.content == (Path(self.ws) / "host.wav").read_bytes()
        assert made.content[:4] == b"RIFF" and made.content != ref.content
        review = result["review"]
        assert (review["contract"], review["workflow"]) == ("review/1", "voice_clone")
        assert review["target"]["line"] == "host"
        assert review["recommendation"] != "accept"
        assert {"transcript", "speaker", "quality"} <= set(review["missing"])
        assert self.engine.pick_ref("Host")["id"] == default
        after = self.client.get(url).json()
        assert (before["text"], before["lines"]) == (after["text"], after["lines"])

    def test_reviewed_audition_uses_the_local_quality_worker_under_the_same_policy(self):
        def local(session, models, missing, op, paths, *args, **options):
            if op == "score_quality/1":
                assert session.project is None and len(paths) == 1 and paths[0].is_file()
                models[op] = "fixture"
                return [{"score": 3.8, "flags": []}]
            return []

        with patch.object(listening.ListeningPass, "run", local):
            answer = self.audition()
        assert answer.is_success, answer.text
        report = answer.json()["review"]
        assert report["models"]["score_quality/1"] == "fixture" and report["recommendation"] == "ask"
        assert "quality" not in report["missing"] and "quality" in report["checked"]
        assert report["evidence"]["quality"]["score"] == 3.8

    def test_chapter_uses_the_assigned_projects_policy_and_refuses_stale_or_unrelated_context(self):
        url = "/api/books/000000000000/chapters/1"
        data = dict(lines=[dict(text="Stay here.", voice="Host")], text="Stay here.")
        assert self.client.put(url + "/lines", json=data).is_success
        line = self.client.get(url).json()["lines"][0]
        context = {"book": "000000000000", "chapter": 1, "line": line["id"]}
        with patch.object(listening, "inspect_line", wraps=listening.inspect_line) as listen:
            answer = self.audition(context=context)
            assert answer.is_success, answer.text
            project = listen.call_args.args[3]
            assert project is not None
            assert answer.json()["source"]["review_policy"] == (project.policy or "personal")
        with patch.object(self.engine.speech, "render_plans", side_effect=AssertionError("unexpected render")):
            assert self.audition(context={**context, "line": "moved"}).status_code == 409
            assert self.audition(context={**context, "chapter": 72}).status_code == 409
            assert self.audition(context={**context, "policy": "personal"}).status_code == 422
            assert self.audition(context={**context, "book": "../../own"}).status_code == 422
            assert self.audition(context=context, voice="Guest", ref_id="guest").status_code == 409

    def test_speaker_score_alone_cannot_confirm_identity_or_hide_a_failed_check(self):
        for decision, expected in (("accept", "ask"), ("regenerate", "regenerate")):
            report = dict(recommendation=decision, uncertain={}, evidence={"speaker": {"similarity": 0.99}})
            with patch.object(listening, "inspect_line", return_value={"review": report}):
                response = self.audition()
            assert response.is_success, response.text
            result = response.json()["review"]
            assert result["workflow"] == "voice_clone"
            assert result["uncertain"] == {"identity": "listen_in_context"}
            assert result["recommendation"] == expected
            assert result["evidence"]["speaker"]["similarity"] == 0.99

    def test_design_can_never_claim_its_brief_matches_without_a_listener(self):
        def all_checks(_, engine, line, project, **kw):
            assert project is None and kw["include_emotion"] is False
            assert listening.references(engine, line)[0]["id"] == "guest"
            return {"review": dict(recommendation="accept", uncertain={}, evidence={"speaker": {"similarity": 0.99}})}
        with patch.object(listening, "inspect_line", side_effect=all_checks):
            answer = self.audition(voice="Guest", ref_id="guest", text="船还在等我们吗？")
        assert answer.is_success, answer.text
        review = answer.json()["review"]
        assert review["workflow"] == "voice_design"
        assert review["recommendation"] == "ask"
        assert review["uncertain"] == {"brief": "listen_against_brief"}
        assert review["evidence"]["speaker"]["similarity"] == 0.99
        assert answer.json()["source"]["design"]["description"] == "Clear and quiet."
        assert answer.json()["source"]["breeze"]

    def test_stale_selection_changed_bank_remote_plugin_and_unusable_inputs_do_not_render(self):
        with patch.object(self.engine.speech, "render_plans", side_effect=AssertionError("unexpected render")):
            for change in (dict(bank="elsewhere"), dict(plugin="other"), dict(voice="Guest"), dict(ref_id="missing")):
                assert self.audition(**change).status_code == 409
            assert self.audition(text="  ").status_code == 400
            assert self.audition(text="x" * 241).status_code == 422
            assert self.audition(path="unrequested.wav").status_code == 422
            assert self.audition(support_ref_id="guest").status_code == 400
            active = self.engine.plugin()
            for remote, network in ((True, "never"), (False, "run")):
                networked = SimpleNamespace(id=active.id, manifest=active.manifest, remote=remote,
                                            variant=SimpleNamespace(network=network))
                with patch.object(self.engine, "plugin", return_value=networked):
                    assert self.audition().status_code == 400
            (Path(self.ws) / "host.wav").write_bytes(wav_bytes(1, amp=0))
            assert self.audition().status_code == 400
            (Path(self.ws) / "host.wav").unlink()
            assert self.audition().status_code == 400

    def test_replaced_primary_and_support_recordings_do_not_reuse_an_old_performance(self):
        urls = {}

        def sample():
            response = self.audition(support_ref_id="support")
            assert response.status_code == 200, response.text
            # The player adds a wall-clock cache buster. Only the audio path identifies a render.
            url = response.json()["url"]
            (path,) = parse_qs(urlsplit(url).query)["path"]
            urls[path] = url
            return path

        with patch("kakapo.studio.narration.time") as clock:
            clock.time.side_effect = [10.9, 11.1]
            first = sample()
            assert sample() == first
        assert self.engine.speech.generations == 1
        for i, ref in enumerate(("host", "support")):
            (Path(self.ws) / f"{ref}.wav").write_bytes(wav_bytes(3, freq=700 + i * 110))
            sample()
        assert len(urls) == self.engine.speech.generations == 3
        self.engine.forget_clips(["support.wav"])
        assert all(self.client.get(url).status_code != 200 for url in urls.values())

    def test_withdrawing_a_reference_during_render_cannot_republish_the_audition(self):
        run = self.engine.speech._worker_run

        def withdraw(*args, **kwargs):
            result = run(*args, **kwargs)
            self.engine.forget_clips(["host.wav"])
            return result

        with patch.object(self.engine.speech, "_worker_run", side_effect=withdraw):
            assert self.audition().status_code == 409
        assert not list(Path(self.engine.cache).glob("sp_*"))

    def test_changed_clip_during_review_does_not_publish_an_obsolete_report(self):
        def replace(*args, **kwargs):
            (Path(self.ws) / "host.wav").write_bytes(wav_bytes(1))
            return {"review": {}}
        with patch.object(listening, "inspect_line", side_effect=replace):
            assert self.audition().status_code == 409
