"""Listen to the resulting mix, not just the last output of the dub recipe."""
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import numpy as np
import pytest

from kakapo.project import mixdown
from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED, ProjectStore
from kakapo.studio.conversation import preview, stems
from tests.test_projects_api import wav_bytes


def english(en, zh):
    return en


@pytest.fixture
def source(tmp_path):
    store = ProjectStore(tmp_path)
    pid = store.create("Interviews").id

    def tone(hz, seconds=3., amplitude=.05):
        return store.artifacts.put_bytes(wav_bytes(seconds, sr=44100, freq=hz, amp=amplitude), "wav")

    _, track = store.add_track(pid, "Dialogue", kind="dialogue")
    _, original = store.add_clip(pid, track.id, [tone(240)], name="Studio", start_s=2.)
    p, adjacent = store.add_clip(pid, track.id, [tone(750)], name="Keep", start_s=7.)
    store.add_track(pid, "Music", kind="music")
    store.add_track(pid, "speech (zh)", kind="dialogue")
    p = store.load(pid)
    p.clip(original.id).pan = .2
    p.clip(original.id).gain_db = -2.
    p.track(track.id).gain_db = -3.
    p.clip(adjacent.id).extra[LOCKED] = True
    p.clip(original.id).checks["transcript"] = dict(take=original.take, text="Keep me")
    p.tracks[-1].extra[LOCKED] = True
    p.tracks[-2].extra[LOCKED] = True
    store.save(p)
    private = ProjectStore(Path(tmp_path) / "private", store.artifacts)
    plan = [dict(op="separate/1", clip=original.id)]
    private.save(stems.private_copy(p, plan))
    return SimpleNamespace(store=store, work=private, pid=pid, p=p, tone=tone, source=original.id,
                           studio=SimpleNamespace(workflow=SimpleNamespace(plans=SimpleNamespace(store=store)),
                                                  listen=lambda label, data: dict(label=label, size=len(data))))


def render(case, dub=True):
    work, pid = case.work, case.pid
    assert not {"music", "speech (zh)"} & {tr.name.lower() for tr in work.load(pid).tracks}
    for name, hz in (("speech", 330), ("music", 440)):
        _, track = work.add_track(pid, name, kind="dialogue" if name == "speech" else "music")
        _, c = work.add_clip(pid, track.id, [case.tone(hz)], payload=dict(stem=name, source=case.source), start_s=2.)
        setattr(case, name, c)
    touched = [case.speech.id, case.music.id]
    if dub:
        segments = [dict(id="a", text="We left.", start=.2, end=1.), dict(id="b", text="Goodbye!", start=1.6, end=2.4)]
        _, track = work.add_track(pid, "speech (zh)", kind="dialogue")
        for i, seg in enumerate(segments):
            payload = dict(text=("走了。", "再见！")[i], lang="zh", source=dict(clip=case.speech.id, segment=seg["id"]))
            _, c = work.add_clip(pid, track.id, [case.tone(650 + 100 * i, .75, .007 if not i else .05)],
                                 kind="speech", payload=payload, start_s=2. + seg["start"])
            touched.append(c.id)
        p = work.load(pid)
        p.clip(case.speech.id).checks["transcript"] = dict(take=case.speech.take, segments=segments)
        work.save(p)
    edit = preview.Edit(case.studio, case.p, english)
    edit.after = work.load(pid)
    return edit, touched


@pytest.mark.parametrize("dub", [True, False])
def test_one_audible_copy_with_all_neighbours_untouched(source, dub):
    s = source
    edit, affected = render(s, dub)
    operation = "dub" if dub else "remove-music"
    ticket = stems.offer(edit, s.work, None, affected, operation, s.source, english, Event())
    assert s.store.load(s.pid) == s.p
    assert len(ticket["audio"]) == 3 and all(link["size"] > 1000 for link in ticket["audio"])
    if dub:
        assert "We left. → 走了。" in repr(ticket["details"]) and "Goodbye! → 再见！" in repr(ticket["details"])
    applied = ticket["execute"]()
    changed = s.store.load(s.pid)
    assert changed.tracks[:3] == s.p.tracks
    assert changed.clip("c2") == s.p.clip("c2")
    assert s.store.times(changed)["c2"] == (7., 3.)
    main = changed.clip(s.source)
    assert main.takes == [s.p.clip(s.source).take, s.music.take if dub else s.speech.take]
    assert main.take == main.takes[-1]
    assert main.checks["transcript_history"][main.takes[0]]["text"] == "Keep me"
    other = s.speech if dub else s.music
    assert changed.track(other.track).mute
    if dub:
        first = changed.clip(affected[2])
        assert first.pan == main.pan and first.gain_db > main.gain_db
        assert changed.track(first.track).gain_db == s.p.tracks[0].gain_db
    rendered = mixdown.mix(changed, s.store.artifacts)
    before = mixdown.mix(s.p, s.store.artifacts)
    # One second in the selected recording. With a dub this window is between lines.
    sample = rendered.audio[3*44100:3*44100 + 22050, 0]
    peak = int(np.argmax(abs(np.fft.rfft(sample)))) * 2
    assert peak == (440 if dub else 330)
    assert np.array_equal(before.audio[6*44100:], rendered.audio[6*44100:])
    applied["undo"]()
    assert preview.fingerprint(s.store.load(s.pid)) == preview.fingerprint(s.p)


@pytest.mark.parametrize("fault", ["source", "overlap", "stale", "missing", "shift", "reuse", "silence", "trim"])
def test_incomplete_or_unrelated_stems_cannot_be_committed(source, fault):
    s = source
    edit, touched = render(s)
    p = edit.after
    first, last = p.clip(touched[2]), p.clip(touched[-1])
    if fault == "source":
        first.payload["source"]["clip"] = "c2"
    if fault == "overlap":
        first.takes = [s.tone(235, 1.9)]
    if fault == "stale":
        p.clip(s.speech.id).checks["transcript"]["take"] = s.music.take
    if fault == "missing":
        last.payload["source"]["segment"] = "a"
    if fault == "shift":
        last.placement["start_s"] += .2
    if fault == "reuse":
        touched.append("c2")
    if fault == "silence":
        first.takes = [s.tone(230, .75, 0.)]
    if fault == "trim":
        p.clip(s.speech.id).checks["transcript"]["segments"][1]["end"] = 3.15
    with pytest.raises(ProjectError):
        stems.offer(edit, s.work, None, touched, "dub", s.source, english, Event())
    assert s.store.load(s.pid) == s.p


@pytest.mark.parametrize("conflict", ["mute", "solo", "locked", "prior"])
def test_refuse_to_hide_earlier_work_or_audition_an_inaudible_change(source, conflict):
    p = source.p
    if conflict == "prior":
        p.clip("c2").payload.update(source=source.source, stem="music")
    elif conflict == "locked":
        p.clip(source.source).extra[LOCKED] = True
    else:
        setattr(p.tracks[0], conflict, True)
    with pytest.raises(ProjectError):
        stems.check(p, source.source, english)


def test_dialogue_only_mutes_just_the_backing_and_keeps_both_takes(source):
    s = source
    edit, affected = render(s)
    ticket = stems.offer(edit, s.work, None, affected, "dub", s.source, english, Event(), dialogue_only=True)
    before = mixdown.mix(s.p, s.store.artifacts)
    assert preview.fingerprint(s.store.load(s.pid)) == preview.fingerprint(s.p)
    applied = ticket["execute"]()
    changed = s.store.load(s.pid)
    main = changed.clip(s.source)
    assert main.takes == [s.p.clip(s.source).take, s.music.take, main.take]
    assert s.store.artifacts.record(main.take)["inputs"] == [s.music.take]
    assert s.store.times(changed)[s.source] == s.store.times(s.p)[s.source]
    assert changed.clip("c2") == s.p.clip("c2") and changed.tracks[:3] == s.p.tracks
    result = mixdown.mix(changed, s.store.artifacts)
    assert not np.any(result.audio[3*44100:3*44100+22050])
    assert np.any(result.audio[int(2.3*44100):int(2.6*44100)])
    assert np.array_equal(before.audio[6*44100:], result.audio[6*44100:])
    applied["undo"]()
    assert preview.fingerprint(s.store.load(s.pid)) == preview.fingerprint(s.p)


def test_faint_correlated_backing_is_a_hint_only(tmp_path):
    import soundfile as sf

    from kakapo.reviewer.backing import residual

    t = np.arange(3 * 16000) / 16000
    speech = .2 * np.sin(720 * t) * ((t >= 1) & (t < 1.4))
    src, bg = tmp_path / "voice.wav", tmp_path / "music.wav"
    sf.write(src, speech, 16000)
    sf.write(bg, .01 * speech, 16000)
    issue = residual(src, bg, 0, 3)
    assert 1 <= issue.at_s < 1.4 and -41 < issue.level_db < -39
    for other in (speech * .1, speech * 0, np.roll(speech, 11000) * .01, .001 * np.sin(970 * t)):
        sf.write(bg, other, 16000)
        assert residual(src, bg, 0, 3) is None
