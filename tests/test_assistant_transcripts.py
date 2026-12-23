"""Selection-safe text translation and anonymous speaker labels on a synthetic recording."""
import io
from threading import Event
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from kakapo.project.model import ProjectError
from kakapo.project.store import LOCKED, ProjectStore
from kakapo.studio.conversation import transcripts


@pytest.fixture
def session(tmp_path):
    store = ProjectStore(tmp_path)
    pid = store.create("Pilot").id
    _, track = store.add_track(pid, "Speech", kind="dialogue")
    path = tmp_path / "audio.wav"
    rate = 16000
    sf.write(path, .08 * np.sin(np.arange(rate * 6) * 2 * np.pi * 315 / rate), rate)
    take = store.artifacts.put(path)
    _, clip = store.add_clip(pid, track.id, [take], name="Interview")
    store.add_clip(pid, track.id, [take], name="Outtakes", start_s=7.)
    rows = [
        dict(id="a", start=.2, end=.8, text="Off trim"),
        dict(id="b", start=1.2, end=1.8, text="We counted 20.", speaker="Noa"),
        dict(id="c", start=2.2, end=2.9, text="After lunch?", words=[dict(start=2.2, end=2.5, text="After")]),
        dict(id="d", start=3.1, end=3.9, text="At noon."),
        dict(id="e", start=4.2, end=4.9, text="Yes."),
        dict(id="f", start=5.4, end=5.8, text="Off trim"),
    ]
    store.change_clip(pid, clip.id, trim=dict(start_s=1., end_s=5.), checks=dict(transcript=dict(
        take=take, by="local-asr", segments=rows, lang="en")))
    plugin = SimpleNamespace(id="pilot", name="Stand-in", remote=False, variant=SimpleNamespace(network="none"))
    # A ready candidate still advertises its supported languages when no
    # eligible worker can run, so the resolver can distinguish a setup issue.
    plugin.serves = lambda op: op in {"translate/1", "diarize/1"}
    plugin.op = lambda op: SimpleNamespace(languages=["en", "fr", "zh"] if op == "translate/1" else [])
    plugin.using = lambda _: plugin
    state = SimpleNamespace(store=store, pid=pid, cid=clip.id, plugin=plugin, calls=[], choices=[], ready=True)
    state.turns = [dict(start=.05, end=.95, speaker="user-1"), dict(start=1., end=2.7, speaker="user-2"),
                   dict(start=2.5, end=3., speaker="user-3"), dict(start=3.1, end=4., speaker="user-2")]

    def choice(op, needs, ready, project, *, eligible=None):
        assert ready == {plugin.id} and project.id == pid
        state.choices.append((op, needs))
        if state.ready:
            return SimpleNamespace(plugin=plugin, variant=plugin.variant)

    def run(current, op, items, should_stop):
        assert current == plugin and not should_stop() and len(items) == 1
        state.calls.append((op, items[0]))
        data = dict(ok=True, key=items[0]["key"])
        if op == "translate/1":
            assert "audio" not in items[0]
            data["segments"] = [dict(id=row["id"], text="我们数了 22 个。" if row["id"] == "2" else "午饭后？") for row in items[0]["segments"]]
        else:
            assert op == "diarize/1" and sf.info(items[0]["audio"]).duration == 4.
            data["turns"] = state.turns
        return dict(items=[dict(data, **getattr(state, "overwrite", {}))])

    executor = SimpleNamespace(store=store, pool=SimpleNamespace(run=run), local_choice=choice,
                               local_proposal=choice, candidates=lambda op: [plugin],
                               ready=lambda: {plugin.id}, refresh=lambda: None)
    studio = SimpleNamespace(workflow=SimpleNamespace(plans=executor), listen=lambda label, data: dict(label=label, data=data))

    def ask(operation, *, target=None, segment=None, **context):
        """The typed tool call. The words reach only the model; these fields are its reading of them."""
        ctx = dict({"lang": "en", "clip": clip.id}, **context)
        project = store.load(pid)

        def t(en, zh):
            return zh if ctx["lang"] == "zh" else en

        return transcripts.propose(studio, project, ctx, t, operation=operation, target=target, segment=segment)

    state.ask = ask
    state.original = store.load(pid)
    return state


def test_translate_only_visible_words_local_review_and_no_saved_dub(session):
    ticket = session.ask("translate/1", target="zh")
    assert ticket["action"] == "translation" and not session.calls
    result = ticket["render"](Event())
    assert session.choices[0] == ("translate/1", ["lang:en", "lang:zh"])
    op, item = session.calls[0]
    assert op == "translate/1" and item["to"] == "zh" and item["from"] == "en"
    assert [row["id"] for row in item["segments"]] == ["2", "3", "4", "5"]
    assert "Off trim" not in str(item)
    assert "0.20–0.80 s" in result["details"][0] and "Check numbers" in result["details"][0]
    assert "execute" not in result and session.store.load(session.pid) == session.original


def test_translate_one_numbered_segment(session):
    result = session.ask("translate/1", target="zh", segment=3)["render"](Event())
    assert len(result["details"]) == 1
    assert session.calls[0][1]["segments"] == [dict(id="3", text="After lunch?")]


@pytest.mark.parametrize("target,segment", [(None, None), ("en", None), ("fr", 6), ("de", 1)])
def test_missing_language_or_a_segment_outside_the_trim_leaves_no_ticket(session, target, segment):
    # No language, the transcript's own language, or a segment hidden by the trim.
    assert session.ask("translate/1", target=target, segment=segment)["action"] == "clarify"
    assert not session.calls and not session.choices


def test_speaker_labels_preview_then_save_and_undo_with_words_names_and_ambiguous_turns_preserved(session):
    ctx = session.ask("diarize/1", lang="zh")
    assert ctx["action"] == "speakers" and not session.calls
    result = ctx["render"](Event())
    assert len(result["details"]) == 2 and "保存" in result["confirm"]
    assert session.store.load(session.pid) == session.original
    assert len(result["audio"]) == 2 and sf.info(io.BytesIO(result["audio"][0]["data"])).duration == pytest.approx(.7)
    saved = result["execute"]()
    before = session.original.clip(session.cid)
    after = session.store.load(session.pid).clip(session.cid)
    assert after.take == before.take and after.trim == before.trim and after.takes == before.takes
    old = before.checks["transcript"]["segments"]
    new = after.checks["transcript"]["segments"]
    assert all(old[i] == new[i] for i in (0, 1, 3, 5))
    assert new[2]["speaker"] == new[4]["speaker"] and new[2]["speaker"] != "Noa"
    assert new[2]["words"] == old[2]["words"] and new[2]["speaker_by"] == "pilot"
    saved["undo"]()
    assert session.store.load(session.pid).clips == session.original.clips


def test_speaker_alias_does_not_join_to_unrelated_speaker_outside_the_trim(session):
    project = session.store.load(session.pid)
    project.clip(session.cid).checks["transcript"]["segments"][0]["speaker"] = "speaker 2"
    session.store.save(project)
    preview = session.ask("diarize/1")["render"](Event())
    preview["execute"]()
    rows = session.store.load(session.pid).clip(session.cid).checks["transcript"]["segments"]
    assert rows[0]["speaker"] == "speaker 2"
    assert rows[2]["speaker"].casefold() != rows[0]["speaker"]


def test_stale_before_preview_or_apply_and_unrelated_changes_before_undo(session):
    first = session.ask("diarize/1")
    session.store.change_clip(session.pid, session.cid, gain_db=-2)
    with pytest.raises(ProjectError):
        first["render"](Event())
    assert not session.calls
    preview = session.ask("diarize/1")["render"](Event())
    session.store.change_clip(session.pid, session.cid, gain_db=-4)
    with pytest.raises(ProjectError):
        preview["execute"]()
    saved = session.ask("diarize/1")["render"](Event())["execute"]()
    session.store.change_clip(session.pid, "c2", gain_db=-7)
    with pytest.raises(ProjectError):
        saved["undo"]()
    assert session.store.load(session.pid).clip("c2").gain_db == -7


def test_remote_missing_and_replaced_model_or_cancelled_run(session):
    session.ready = False
    assert "render" not in session.ask("translate/1", target="fr")
    session.ready = True
    session.plugin.remote = True
    assert "render" not in session.ask("translate/1", target="fr")
    session.plugin.remote = False
    session.plugin.variant.network = "run"
    assert "render" not in session.ask("diarize/1")
    session.plugin.variant.network = "none"
    ticket = session.ask("translate/1", target="fr")
    session.ready = False
    with pytest.raises(ProjectError):
        ticket["render"](Event())
    session.ready = True
    stopped = Event()
    stopped.set()
    with pytest.raises(ProjectError):
        ticket["render"](stopped)
    assert not session.calls


@pytest.mark.parametrize("bad", [dict(flags=["truncated"]), dict(flags=["cut_off"]), dict(segments=[]),
                                dict(segments=[{"id": "99", "text": "wrong"}]), dict(ok=False), dict(key="other")])
def test_malformed_or_incomplete_translation_is_not_presented(session, bad):
    session.overwrite = bad
    with pytest.raises(ProjectError):
        session.ask("translate/1", target="zh", segment=3)["render"](Event())
    assert session.store.load(session.pid) == session.original


def test_no_transcript_shows_turns_only_and_mismatched_saved_transcript_is_never_used(session):
    session.store.change_clip(session.pid, session.cid, checks={})
    assert session.ask("translate/1", target="fr")["action"] == "clarify"
    turns = session.ask("diarize/1", lang="zh")["render"](Event())
    assert turns["action"] == "speakers" and "execute" not in turns
    session.store.change_clip(session.pid, session.cid, checks={"transcript": dict(take="other", segments=[])})
    with pytest.raises(ProjectError):
        session.ask("translate/1", target="fr")


def test_protected_audio_ranges_and_missing_selection_are_refused(session):
    with pytest.raises(ProjectError):
        session.ask("diarize/1", rangeStart=.1, rangeEnd=.2)
    with pytest.raises(ProjectError):
        session.ask("translate/1", target="fr", clip=None)
    project = session.store.load(session.pid)
    project.clip(session.cid).extra[LOCKED] = True
    session.store.save(project)
    with pytest.raises(ProjectError):
        session.ask("diarize/1")
    assert not session.calls


def test_replacing_file_after_analysis_does_not_publish_obsolete_labels(session):
    result = session.ask("diarize/1")["render"](Event())
    take = session.original.clip(session.cid).take
    session.store.recording_path(take).write_bytes(b"replaced")
    with pytest.raises(ProjectError):
        result["execute"]()
    assert session.store.load(session.pid) == session.original


@pytest.mark.parametrize("turns", [[], [dict(start=0, end=6, speaker="a")], [dict(start=1, end=0, speaker="x")],
                                    [dict(start=0, end=1, speaker=None)], [dict(start=0, end=float("nan"), speaker="b")]])
def test_unusable_diarization_never_creates_a_save_ticket(session, turns):
    session.turns = turns
    with pytest.raises(ProjectError):
        session.ask("diarize/1")["render"](Event())
    assert session.store.load(session.pid) == session.original
