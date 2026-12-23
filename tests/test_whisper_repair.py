"""A whisper audition can change one take or one explicitly chosen conditioning clip."""

from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from kakapo.studio import listening, server, take_repair
from tests.helpers import WorkspaceCase, clip, speech_engine
from tests.test_projects_api import wav_bytes


def report(warning=True):
    return dict(
        status="check" if warning else "pass", missing={}, models={"whisper": "local"},
        checked=["signal", "whisper", "transcript", "speaker"],
        issues=[dict(code="voiced_whisper", retry=False)] if warning else [],
    )


def test_whisper_is_one_optional_preview_only_with_explicit_cue_and_full_checks():
    req = dict(words="Whisper throughout", text="There it is.")
    facts = dict(takes=True, words=True)
    assert take_repair.proposal(req, report(), facts) == "whisper"
    assert take_repair.proposal(dict(req, take=99), report(), facts) is None
    assert take_repair.proposal(req, report(), dict(facts, takes=False)) is None
    assert take_repair.proposal(req, report(), dict(facts, words=False)) is None
    for words in ["Whispering, soft and close.", "whispering, excited, slightly faster", "playful, soft whisper", "耳语，轻声低语。", "全句耳语"]:
        assert take_repair.proposal(dict(req, words=words), report(), facts) == "whisper"
    for words in [
        "whisper then call out", "urgent", "", "Almost a whisper", "don't whisper", "whisper, then shout",
        "whispering, briefly", "hushed, quiet", "耳语，随后喊出来", "轻柔，贴近耳语，声音很轻", "先别耳语", "轻声低语",
    ]:
        assert take_repair.proposal(dict(req, words=words), report(), facts) is None
    for partial in [
        dict(report(), checked=["signal", "transcript", "speaker"]),
        dict(report(), missing={"cast": "incomplete"}),
        dict(report(), issues=report()["issues"] + [dict(code="words")]),
    ]:
        assert take_repair.proposal(req, partial, facts) is None
    original = dict(req=req, voice="People")
    alternate = take_repair.corrected(original, "whisper")
    assert alternate["req"] == dict(req, take=1)
    assert "take" not in req


class TestWhisperRepair(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.root = Path(self.ws)
        for n, name in enumerate(["host", "support", "other"]):
            (self.root / f"{name}.wav").write_bytes(wav_bytes(3, freq=300 + n * 70))
        self.write_json("clone/bank/bank.json", {
            "Host": [clip("host", audio="host.wav"),
                     clip("support", audio="support.wav", emotion="whisper"),
                     clip("duplicate", audio="host.wav"), clip("gone", audio="missing.wav")],
            "Guest": [clip("other", audio="other.wav")],
        })
        self.engine = speech_engine(self, "drama3")
        self.engine.ref_clips = 2
        self.engine.direction = 1.0
        self.client = self.enterContext(TestClient(server.create_app(self.engine, line_checker=None)))
        self.url = "/api/books/000000000000/chapters/1"
        req = dict(text="Is anyone still awake?", voice="Host", ref_id="host", mood="auto", words="whisper throughout")
        response = self.client.post("/api/tts", json=req)
        assert response.is_success, response.text
        res = response.json()
        # The stand-in writes identical tones for different references.
        # A different stored tone stands in for an audibly distinct first take.
        (self.root / res["path"]).write_bytes(wav_bytes(3, freq=744))
        payload = dict(lines=[dict(req, label="Narrator", res=res, req=req)], text=req["text"])
        assert self.client.put(self.url + "/lines", json=payload).is_success
        self.start = self.row()
        self.keeps_warning = False

        def inspect(_, engine, line, project, *, chapter, include_emotion):
            assert not include_emotion
            return report(self.keeps_warning or line["res"]["path"] == self.start["res"]["path"])

        self.enterContext(patch.object(listening, "inspect_line", inspect))

    def row(self):
        return self.client.get(self.url).json()["lines"][0]

    def send(self, choice, ticket="", expected=200, **data):
        row = self.row()
        answer = self.client.post(self.url + "/listen", json=dict(
            index=0, key=row["key"], path=row["res"]["path"], choice=choice, ticket=ticket, **data,
        ))
        assert answer.status_code == expected, answer.text
        return answer.json()

    def offer(self):
        repair = self.send("review")["repair"]
        assert repair["action"] == "whisper"
        assert [r["id"] for r in repair["references"]] == ["support"]
        assert self.client.get(repair["references"][0]["url"]).content == (self.root / "support.wav").read_bytes()
        return repair["ticket"]

    def preview(self):
        return self.send("preview_repair", self.offer(), support_ref_id="support")

    def test_pin_the_chosen_pair_without_changing_the_voice_or_seed_and_restore_original(self):
        candidate = self.preview()
        assert candidate["ticket"] and self.row() == self.start
        undo = self.send("select_repair", candidate["ticket"])["ticket"]
        selected = self.row()
        assert selected["req"] == dict(self.start["req"], support_ref_id="support")
        assert selected["support_ref_id"] == selected["res"]["more_refs"][0]["id"] == "support"
        assert self.engine.pick_ref("Host")["id"] == "host"
        (self.root / "support.wav").unlink()
        self.send("select_repair", undo)
        assert self.row() == self.start

    def test_reject_unoffered_and_changed_support_at_preview_and_selection(self):
        key = self.offer()
        for invalid in ("", "other", "gone", "duplicate", "host", "../host.wav"):
            self.send("preview_repair", key, expected=409, support_ref_id=invalid)
        path = self.root / "support.wav"
        path.write_bytes(wav_bytes(2, freq=612))
        self.send("preview_repair", key, expected=409, support_ref_id="support")
        approval = self.preview()["ticket"]
        self.send("select_repair", approval, expected=409, support_ref_id="other")
        path.write_bytes(wav_bytes(3, freq=789))
        self.send("select_repair", approval, expected=409)
        assert self.row() == self.start

    def test_unchanged_references_by_default_and_no_approval_after_another_warning(self):
        self.keeps_warning = True
        paired = self.preview()
        assert paired["ticket"] is None and "next_preview" not in paired
        assert self.row() == self.start
        self.keeps_warning = False
        candidate = self.send("preview_repair", self.offer())
        self.send("select_repair", candidate["ticket"])
        assert self.row()["req"] == dict(self.start["req"], take=1)
        assert not self.row().get("support_ref_id")

    def test_audition_another_seed_only_on_request_and_never_select_a_failed_one(self):
        self.keeps_warning = True
        first = self.send("preview_repair", self.offer())
        assert first["ticket"] is None and self.row() == self.start
        self.send("select_repair", first["next_preview"], expected=409)
        second = self.send("preview_repair", first["next_preview"])
        self.send("preview_repair", first["next_preview"], expected=409)
        assert second["ticket"] is None and first["url"] != second["url"]
        self.keeps_warning = False
        third = self.send("preview_repair", second["next_preview"])
        assert self.row() == self.start and third["ticket"] and "next_preview" not in third
        undo = self.send("select_repair", third["ticket"])
        assert self.row()["req"] == dict(self.start["req"], take=3)
        self.send("select_repair", undo["ticket"])
        assert self.row() == self.start

    def test_no_unbounded_preview_chain(self):
        self.keeps_warning = True
        first = self.send("preview_repair", self.offer())
        second = self.send("preview_repair", first["next_preview"])
        third = self.send("preview_repair", second["next_preview"])
        assert third["ticket"] is None and "next_preview" not in third
        assert self.row() == self.start

    def test_model_settings_can_disallow_a_second_clip(self):
        self.engine.ref_clips = 1
        assert "references" not in self.send("review")["repair"]
        self.engine.direction = 0
        assert "repair" not in self.send("review")
