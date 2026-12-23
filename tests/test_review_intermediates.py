"""Exercise real project transitions offline with deterministic transcribe/1 responses."""

import io
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from kakapo.ops.bindings import EditSpeech, Enhance, Prepared
from kakapo.project.artifacts import sha256_file
from kakapo.project.model import ProjectError
from kakapo.project.store import ProjectStore
from kakapo.reviewer import speech
from kakapo.runtime import select
from kakapo.studio import transcript_session
from kakapo.studio.recording_session import RecordingReview
from kakapo.studio.review_session import Reviewer

RATE = 24000
LINES = [
    (0.2, 2.0, "A", "The train is early."),
    (2.4, 4.2, "B", "Well, maybe."),
    (4.6, 6.6, "A", "Do not leave."),
    (7.2, 9.8, "B", "I will wait here."),
]
FULL = " ".join(text for _, _, _, text in LINES)
CUT = FULL.replace("Well, maybe. ", "")


class Interview:
    def __init__(self, folder, subtype):
        self.store = ProjectStore(folder)
        self.subtype = subtype
        self.pid = self.store.create("Rehearsal", sample_rate=RATE).id
        track = self.store.add_track(self.pid, "Voices")[1]
        self.samples = np.zeros(10 * RATE)
        captions = []
        for i, (start, end, who, line) in enumerate(LINES):
            a, b = round(start * RATE), round(end * RATE)
            self.samples[a:b] = (0.3 if who == "A" else 0.08) * np.sin(2 * np.pi * 250 * np.arange(b - a) / RATE)
            captions.append(dict(id=str(i), start=start, end=end, text=line, speaker=who, words=[]))
        self.original = self.wav(self.samples)
        self.cid = self.store.add_clip(self.pid, track.id, [self.original])[1].id
        self.store.save_transcript(self.pid, self.cid, self.original, dict(lang="en", verified=True, segments=captions))
        self.readings = [FULL, FULL]
        self.calls = []
        executor = SimpleNamespace(refresh=lambda: None, ready=lambda: {"test"}, local_choice=self.choose,
                                   pool=SimpleNamespace(run=self.run))
        self.reviewer = Reviewer(self.store, executor)

    def choose(self, op, needs, ready, project):
        self.calls.append((op, needs))
        return SimpleNamespace(plugin=SimpleNamespace(using=lambda _: SimpleNamespace(id="test")), variant=None)

    def run(self, plugin, op, items):
        results = []
        for i, item in enumerate(items):
            if op == "transcribe/1":
                seconds = sf.info(item["audio"]).duration
                self.calls.append((seconds, item["lang"]))
                result = dict(lang="en", segments=[dict(id="1", start=0, end=seconds, text=self.readings[i], speaker=None, words=[])])
            else:
                assert op == "score_quality/1"
                result = dict(score=3.5, flags=[])
            results.append(dict(ok=True, key=item["key"], **result))
        return dict(items=results)

    def wav(self, samples, **record):
        buf = io.BytesIO()
        sf.write(buf, samples, RATE, format="WAV", subtype=self.subtype)
        return self.store.artifacts.put_bytes(buf.getvalue(), "wav", **record)

    @property
    def clip(self):
        return self.store.load(self.pid).clip(self.cid)

    def process(self, op, data, said=None):
        key = self.wav(data, origin="made", op=op.op, inputs=[self.clip.take])
        op.apply(self.store, self.pid, {}, Prepared(item={}, target=dict(clip=self.cid, said=said)), {"audio": key})
        return key

    def check(self, workflow, source=None, audition=False):
        before = self.store.load(self.pid)
        options = self.reviewer.choices(self.pid)
        self.suggestions = options["clips"][0]["originals"]
        body = dict(contract="review/1", revision=options["revision"], workflow=workflow,
                    target=dict(clip=self.cid, take=self.clip.take))
        if source:
            body["source"] = dict(clip=self.cid, take=source)
        if audition:
            body.update(role="source", at_s=0)
        result = self.reviewer.request(self.pid, body, audition=audition)
        assert self.store.load(self.pid) == before
        return result

    def cut(self):
        def call(action):
            return transcript_session.request(self.store, self.pid, self.cid, action, data)

        data = dict(take=self.original, remove=["1"])
        data["revision"] = call("inspect")["revision"]
        data["approval"] = call("preview")["approval"]
        data["confirm"] = True  # the listener checked the removed passage
        self.readings = [CUT]
        return call("apply")["take"]

    def lift(self):
        scanner = RecordingReview(self.store)
        data = dict(take=self.clip.take)
        inspection = scanner.request(self.pid, self.cid, "inspect", data)
        data.update(ticket=inspection["ticket"], index=next(i for i, issue in enumerate(inspection["issues"]) if issue["code"] == "quiet"))
        scanner.request(self.pid, self.cid, "listen", dict(data, corrected=True))
        return scanner.request(self.pid, self.cid, "apply", data)["take"]


@pytest.fixture
def interview(tmp_path, monkeypatch, request):
    monkeypatch.setattr(speech, "acoustic_checks", lambda *a, **kw: None)
    return Interview(tmp_path, getattr(request, "param", "PCM_24"))


def test_paired_recognition_keeps_a_disputed_negation_in_the_report(interview):
    t = interview
    t.process(Enhance(), t.samples * .9)
    t.readings = [FULL.replace("not ", ""), FULL]
    executor = t.reviewer.executor
    executor.ready = lambda: {"test", "other"}
    second = []

    def choose(op, needs, ready, project):
        if "test" in ready:
            return t.choose(op, needs, ready, project)
        assert ready == {"other"} and needs == ["lang:en"]
        return SimpleNamespace(plugin=SimpleNamespace(using=lambda _: SimpleNamespace(id="other")), variant=None)

    def run(plugin, op, items):
        if plugin.id != "other":
            return t.run(plugin, op, items)
        assert op == "transcribe/1" and len(items) == 2
        assert all(not i["times"] and i["lang"] == "en" for i in items)
        assert items[0]["audio"] != items[1]["audio"]
        second.append(op)
        return dict(items=[dict(ok=True, key=i["key"], text=FULL) for i in items])

    executor.local_choice, executor.pool.run = choose, run
    result = t.check("cleanup", t.original)
    assert result["models"]["confirmation"] == "other" and result["models"]["transcribe/1"] == "test"
    assert result["evidence"]["confirmation"] == {"model": "other", "heard": FULL, "source": FULL}
    assert result["uncertain"]["preservation"] == "readings_differ"
    assert result["findings"][0]["evidence"]["removed"] == ["not"]
    assert result["recommendation"] == "ask"
    t.readings = [FULL, FULL]
    assert "confirmation" not in t.check("cleanup", t.original)["checked"]
    t.readings = [FULL.replace("not leave", "wait here"), FULL]
    assert "confirmation" not in t.check("cleanup", t.original)["checked"]
    assert second == ["transcribe/1"]


def test_cleanup_compares_physical_audio_when_both_transcripts_agree(interview):
    t = interview
    changed = t.samples * .9
    changed[5 * RATE:5 * RATE + round(.16 * RATE)] = 0.
    t.process(Enhance(), changed)
    report = t.check("cleanup", t.original)
    assert report["evidence"]["preservation"]["differences"] == []
    assert report["evidence"]["dropouts"]["count"] == 1
    issue, = report["findings"]
    assert issue["code"] == "dropout" and issue["action"] == "ask"
    assert issue["evidence"]["source_at_s"] == issue["at_s"] == 5
    assert issue["end_s"] == pytest.approx(5.16)
    # Without any ASR, the audio dropout remains independently reviewable.
    t.reviewer.executor = None
    report = t.check("cleanup", t.original)
    assert "preservation" in report["missing"]
    assert report["findings"][0] == issue


def test_cleanup_uses_the_same_trim_and_language_for_analysis_and_audition(interview):
    t = interview
    t.process(Enhance(), t.samples * 0.9)
    t.store.trim_clip(t.pid, t.cid, 4.5, 7)
    t.readings = ["Do not leave."] * 2
    report = t.check("cleanup", t.original)
    assert t.suggestions["preservation"] == t.original
    assert t.calls[:3] == [("transcribe/1", ["lang:en"]), (2.5, "en"), (2.5, "en")]
    assert report["evidence"]["preservation"]["aligned"] and not report["findings"]
    excerpt, rate = sf.read(io.BytesIO(t.check("cleanup", t.original, audition=True)))
    assert rate == RATE
    np.testing.assert_allclose(excerpt, t.samples[round(4.5 * RATE):7 * RATE], atol=2 / 32768)


def test_unknown_speech_requires_a_detecting_model_and_an_unequal_pair_is_uncertain(interview):
    t = interview
    t.store.save_transcript(t.pid, t.cid, t.original, dict(segments=[]))
    t.process(Enhance(), t.samples[:-RATE])
    t.readings[0] = FULL.replace("not ", "")
    report = t.check("cleanup", t.original)
    assert t.calls[:3] == [("transcribe/1", [select.DETECT]), (9, None), (10, None)]
    assert report["uncertain"]["preservation"] == "verify_source_pair"
    assert report["findings"][0]["evidence"]["removed"] == ["not"]


@pytest.mark.parametrize("source_heard", [FULL, FULL.replace("not ", "")])
def test_an_omitted_negation_is_visible_even_when_both_passes_miss_it(interview, source_heard):
    t = interview
    t.process(Enhance(), t.samples * 0.9)
    t.readings = [FULL.replace("not ", ""), source_heard]
    report = t.check("cleanup", t.original)
    issue, = report["findings"]
    assert issue["action"] == "ask" and issue["at_s"] == 4.6
    assert issue["evidence"]["removed"] == ["not"] and issue["evidence"]["source_at_s"] == 4.6
    assert issue["evidence"]["basis"] == ("source_audio" if source_heard == FULL else "source_words")
    if source_heard == FULL:
        assert report["uncertain"]["preservation"] == "single_reading"


@pytest.mark.parametrize("workflow", ["voiceover", "transcript_edit", "transcription"])
def test_the_edited_take_script_has_priority_over_the_original_payload(interview, workflow):
    t = interview
    t.store.change_clip(t.pid, t.cid, payload={"text": "Do leave."})
    t.process(EditSpeech(), t.samples * 0.8, said="Do not leave.")
    t.readings = ["Do leave."]
    report = t.check(workflow)
    assert report["evidence"]["transcript"]["differences"][0]["expected"] == ["not"]
    assert "words" in {i["code"] for i in report["findings"]}


def test_repeated_transcript_cuts_preserve_late_corrections_on_the_identical_wav(interview, monkeypatch):
    t = interview
    key = t.cut()
    corrected = t.clip.checks["transcript"]
    corrected["segments"][1].update(text="Please do not leave.", verified=True)
    t.store.save_transcript(t.pid, t.cid, key, corrected)
    transcript_session.request(t.store, t.pid, t.cid, "undo", dict(take=key, source=t.original))
    assert t.clip.checks["transcript_history"][key] == corrected
    write = transcript_session._write

    def complete(*args, **kwargs):
        write(*args, **kwargs)
        corrected["segments"][-1]["verified"] = True
        t.store.save_transcript(t.pid, t.cid, key, corrected)

    monkeypatch.setattr(transcript_session, "_write", complete)
    assert t.cut() == key and t.clip.takes == [t.original, key]
    assert t.clip.checks["transcript"] == corrected
    assert sha256_file(t.store.artifacts.path(key)) == key
    assert sha256_file(t.store.artifacts.path(t.original)) == t.original


def test_a_conflicting_cut_map_cannot_displace_user_captions(interview):
    t = interview
    key = t.cut()
    transcript_session.request(t.store, t.pid, t.cid, "undo", dict(take=key, source=t.original))
    project = t.store.load(t.pid)
    tr = project.clip(t.cid).checks["transcript_history"][key]
    tr["source_map"]["frames"][0]["end"] -= 1
    t.store.save(project)
    with pytest.raises(ProjectError, match="different edit history"):
        t.cut()
    assert t.store.load(t.pid) == project


@pytest.mark.parametrize("interview", ["PCM_16", "PCM_24", "FLOAT"], indirect=True)
def test_approved_cut_and_speaker_gain_are_verified_separately(interview):
    t = interview
    cut = t.cut()
    no_pair = t.check("transcript_edit")
    assert t.suggestions["joins"] == t.original and no_pair["missing"]["retained"] == "original_take_needed"
    t.lift()
    wrong_pair = t.check("transcript_edit", cut)
    assert wrong_pair["missing"]["retained"] == "original_take_needed" and "joins" in wrong_pair["checked"]
    result = t.check("transcript_edit", t.original)
    assert result["evidence"]["retained"] == dict(matches=True, seconds=pytest.approx(7.696), level_changes=1)
    assert not result["findings"] and "retained" not in result["uncertain"]


@pytest.mark.parametrize("at,ambiguous", [(1, False), (6, False), (6, True)])
def test_real_changes_within_or_outside_level_ramps_are_still_reported(interview, at, ambiguous):
    t = interview
    cut = t.cut()
    lift = t.lift()
    args = t.store.artifacts.record(lift)["args"]
    tampered = sf.read(t.store.artifacts.path(lift))[0]
    tampered[at * RATE] += 0.1
    if ambiguous:
        args.pop("ramp_s")
    key = t.wav(tampered, origin="made", op="speaker_level", inputs=[cut], args=args)
    t.store.add_take(t.pid, t.cid, key, transcript=t.clip.checks["transcript"])
    result = t.check("transcript_edit", t.original)
    assert result["evidence"]["retained"]["matches"] is False
    if ambiguous:
        assert result["uncertain"]["retained"] == "unverified_history"
        assert any(i["code"] == "unexplained_change" for i in result["findings"])
    else:
        assert next(i for i in result["findings"] if i["code"] == "outside_edit")["at_s"] == at
