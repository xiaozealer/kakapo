"""Keep narration, acting instructions and measured delivery independent."""

from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from kakapo import whisper_reviewer
from kakapo.reviewer.manuscript import Cue, cue_for
from kakapo.studio import listening, server, take_repair
from tests.helpers import WorkspaceCase, clip, speech_engine
from tests.test_projects_api import wav_bytes


@pytest.mark.parametrize(("speaker", "tag"), [
    ("Ava", "Ava whispered."),
    ("LEE", "Lee leaned closer and whispered,"),
    ("Dee", "Dee covered the microphone with her palm and whispered."),
    ("Anne-Marie", "Anne-Marie said in a whisper:"),
    ("Éloïse", "Éloïse asked in a whisper."),
    ("阿玲", "阿玲耳语道："),
    ("安安", "安安用手心捂住话筒，轻声耳语。"),
    ("小文", "小文俯下身，低聲耳語道："),
    ("小秋", "小秋凑到她耳边，悄声说道："),
    ("若冰", "若冰貼到我耳邊，耳語道："),
])
def test_named_immediately_preceding_narrator_tag(speaker, tag):
    chapter = [dict(voice="actor", label="NARRATOR", text=tag), dict(label=speaker, voice="en-02")]
    assert cue_for(chapter, 1) == Cue(1, tag, "whisper", "whisper")
    assert cue_for(chapter, 0) is None
    assert cue_for(chapter, 2) is None
    chapter[0]["label"] = "someone else"
    assert cue_for(chapter, 1) is None
    chapter[0].update(label="NARRATOR", req=dict(text="Outdated tag."))
    assert cue_for(chapter, 1) is None


@pytest.mark.parametrize(("speaker", "tag"), [
    ("Ava", "Ava nearly whispered."), ("Ava", "Ava whispered?"), ("Ava", "Ava was told to whisper."),
    ("Ava", "Ava never whispered."), ("Ava", "Ava whispered, then shouted."),
    ("Ava", "Ava leaned in while Tom turned and whispered."), ("Ava", "Ava turned and almost whispered."),
    ("Ava", "Ava leaned over and Pat turned and whispered."), ("Ava", "Ava leaned closer but never stopped and whispered."),
    ("Ava", "Ava turned when he said to be quiet and whispered."), ("Ava", "Ava whispered to herself."),
    ("Ava", "Ava spoke softly."), ("Ava", "She whispered."), ("She", "She whispered."),
    ("Ava", "Avalon whispered."), ("Ava", "Tom whispered."), ("Ava", "“Ava whispered.”"),
    ("Ava", "Ava said, 'He whispered.'"), ("NARRATOR", "Narrator whispered."),
    ("阿淳", "阿淳没在耳语。"), ("小齐", "小齐轻声说道："), ("小齐", "小齐提醒她别耳语。"),
    ("小齐", "小齐悄声说道："), ("小齐", "小齐耳语后高喊："), ("小齐", "阿淳耳语道："),
    ("小齐", "小齐听见他捂住嘴，轻声耳语。"), ("OTHER", "Other whispered."),
    ("她", "她耳语道："), ("", "whispered."), (None, "Ava whispered."), ([], "Ava whispered."),
])
def test_abstain_on_ambiguous_reversed_or_unrelated_cues(speaker, tag):
    chapter = [dict(voice="NARRATOR", text=tag), dict(label=speaker, text="Ava whispered.")]
    assert cue_for(chapter, 1) is None


def test_only_a_complete_unambiguous_finding_can_offer_one_style_preview():
    facts = dict(words=True, takes=False)
    req = dict(text="把灯关上。", words=None)
    cue = dict(line=1, text="小齐耳语道：")
    issue = dict(code="script_whisper", retry=False)
    review = dict(status="check", missing={}, checked=["whisper", "transcript", "speaker"], issues=[issue], manuscript_cue=cue)
    assert take_repair.proposal(req, review, facts) == "script_whisper"
    assert take_repair.corrected(dict(req=req), "script_whisper")["req"] == dict(req, words="全句耳语")
    # Free delivery words are not judged by keyword: the offer is made and the user decides.
    for words in ("耳语，声音很轻", "聲音很輕", "firm", "Whisper, then shout"):
        assert take_repair.proposal(dict(req, words=words), review, facts) == "script_whisper"
    # A typed mood or saved delivery is a choice made elsewhere: never replaced.
    for change in (dict(mood="sad"), dict(mood2="angry"), dict(delivery_id="preset")):
        assert take_repair.proposal(dict(req, **change), review, facts) is None
    for change in (
        dict(missing={"cast": "incomplete"}), dict(checked=["transcript", "speaker"]), dict(manuscript_cue=None),
        dict(issues=[issue, dict(code="cast")]),
    ):
        assert take_repair.proposal(req, dict(review, **change), facts) is None
    assert take_repair.proposal(req, review, {}) is None


class TestCuePreview(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.root = Path(self.ws)
        (self.root / "voice.wav").write_bytes(wav_bytes(3, freq=220))
        self.write_json("clone/bank/bank.json", {"Actor": [clip("a", audio="voice.wav")]})
        self.engine = speech_engine(self, "drama3")
        self.engine.direction = 1
        self.client = self.enterContext(TestClient(server.create_app(self.engine, line_checker=None)))
        self.url = "/api/books/000000000000/chapters/1"
        req = dict(text="Did you lock the door?", voice="Actor", ref_id="a", mood="auto", take=4, words="warm, gentle pace")
        res = self.client.post("/api/tts", json=req).json()
        (self.root / res["path"]).write_bytes(wav_bytes(2, freq=440))
        self.put([dict(text="Rae whispered.", voice="Actor", label="NARRATOR"),
                  dict(req, label="Rae", req=req, sheet={"words": req["words"]}, res=res)])
        self.initial = self.read()

        def run(models, missing, op, paths, *args, **kwargs):
            models[op] = "fixture"
            if op == "transcribe/1":
                return [dict(segments=[{"text": req["text"]}])]
            assert op == "embed_speaker/1"
            return [dict(vector=[1.0, 0.0])] * len(paths)

        def inspect(path):
            if path == self.root / res["path"]:
                return [dict(code="voiced_whisper", action="Check the delivery.", retry=False, at_s=0.35)]
            return []

        self.enterContext(patch.object(listening.ListeningPass, "run", side_effect=run))
        self.voicing = self.enterContext(patch.object(whisper_reviewer, "inspect", side_effect=inspect))

    def put(self, lines):
        response = self.client.put(self.url + "/lines", json=dict(lines=lines, text="\n".join(line["text"] for line in lines)))
        assert response.is_success, response.text

    def read(self):
        return self.client.get(self.url).json()["lines"]

    def send(self, choice="review", ticket="", expected=200):
        line = self.read()[1]
        response = self.client.post(self.url + "/listen", json=dict(index=1, key=line["key"], path=line["res"]["path"], choice=choice, ticket=ticket))
        assert response.status_code == expected, response.text
        return response.json()

    def test_source_time_model_and_confirmation_then_restore_exact_original(self):
        report = self.send()
        review = report["review"]
        assert review["recommendation"] == "ask"
        assert review["evidence"]["manuscript_cue"] == report["manuscript_cue"] == dict(line=1, text="Rae whispered.")
        assert review["models"]["whisper"] == whisper_reviewer.MODEL_ID
        assert [(f["code"], f["check"], f["at_s"]) for f in review["findings"]] == [("script_whisper", "whisper", 0.35)]
        offer = report["repair"]
        assert offer["action"] == "script_whisper" and offer["words"] == "whispering, soft and close"
        assert "references" not in offer
        preview = self.send("preview_repair", offer["ticket"])
        assert self.initial == self.read() and preview["ticket"]
        assert not preview["review"]["issues"] and self.voicing.call_count == 2
        assert preview["review"]["manuscript_cue"] == report["manuscript_cue"]
        undo = self.send("select_repair", preview["ticket"])
        narration, after = self.read()
        assert narration == self.initial[0]
        assert after["req"] == dict(self.initial[1]["req"], words=offer["words"])
        assert after["words"] == after["sheet"]["words"] == offer["words"]
        self.send("select_repair", undo["ticket"])
        assert self.read() == self.initial

    def test_missed_whisper_allows_a_new_preview_without_committing_a_failed_take(self):
        offer = self.send()["repair"]
        self.voicing.side_effect = lambda path: [dict(code="voiced_whisper", action="Check the delivery.", retry=False, at_s=0.35)]
        first = self.send("preview_repair", offer["ticket"])
        assert not first["ticket"] and self.read() == self.initial
        self.voicing.side_effect = lambda path: []
        second = self.send("preview_repair", first["next_preview"])
        assert second["ticket"] and self.read() == self.initial
        undo = self.send("select_repair", second["ticket"])
        assert self.read()[1]["req"] == dict(self.initial[1]["req"], words=offer["words"], take=5)
        self.send("select_repair", undo["ticket"])
        assert self.read() == self.initial

    def test_changed_cue_or_role_invalidates_repair_not_just_the_review_widget(self):
        offer = self.send()["repair"]
        candidate = self.send("preview_repair", self.send()["repair"]["ticket"])
        lines = self.read()
        lines[0]["label"] = "Pat"
        self.put(lines)
        self.send("preview_repair", offer["ticket"], expected=409)
        self.send("select_repair", candidate["ticket"], expected=409)
        assert "manuscript_cue" not in self.send()
        self.put(self.initial)
        offer = self.send()["repair"]
        lines = self.read()
        lines[0].update(text="Rae said in a whisper.")
        lines[0].pop("req", None)
        self.put(lines)
        self.send("preview_repair", offer["ticket"], expected=409)

    def test_missing_or_conflicting_results_cannot_clear_a_preview(self):
        ticket = self.send()["repair"]["ticket"]
        self.voicing.side_effect = lambda _: None
        candidate = self.send("preview_repair", ticket)
        assert not candidate["ticket"] and "whisper" in candidate["review"]["missing"]
        assert self.initial == self.read()
