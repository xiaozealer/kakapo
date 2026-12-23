"""Score a book through the same conversation and confirmation path as the chapter sidebar."""
import io
import threading
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from kakapo import book_project
from kakapo.cinematic import plan, reading
from kakapo.project.store import LOCKED
from kakapo.studio import chapter_strip
from kakapo.studio.book_scope import Clarify
from kakapo.studio.conversation import balance, score
from kakapo.studio.conversation.director import Director
from kakapo.studio.conversation.preview import fingerprint
from tests.chapter_fixture import rows
from tests.test_assistant_books import studio as studio  # noqa: F401


@pytest.fixture
def book(studio, monkeypatch):
    # A deterministic local suggestion still has to earn a place on the score.
    # The model quotes the words that make its sound, and a second reading confirms it.
    def read(prompt, schema, **k):
        if "events" in schema["properties"]:
            return {"events": {key: "door" for key in schema["properties"]["events"]["properties"]}}
        return dict(colors={"1": "grief", "2": "grief", "3": "release", "4": "release"},
                    location="room", cues={"2": dict(sound="door", air="alone", quote="slammed")})

    model = SimpleNamespace(bind=lambda p: model, palette=lambda rows, notes: None, ask=read)
    studio.listen = lambda label, data: dict(label=label, bytes=data)
    studio.model = model
    studio.store = studio.workflow.plans.store
    studio.bid = studio.context["book"]
    return studio


ALL = ["music", "ambience", "effects"]


def ask(b, text="Enhance this chapter.", choice=None, **kw):
    """The typed score call. The words only brief the Director; the choice and selection decide what changes."""
    return score.propose(b, text, dict(b.context, **kw), None, b.model, choice=choice or dict(layers=ALL))


def preview(b, text="Enhance this chapter.", choice=None, **kw):
    plan = ask(b, text, choice, **kw)
    assert plan["action"] == "book-score"
    return plan["render"](threading.Event())


REMOVE = dict(change="remove", layers=ALL)


def project(b, n=1):
    return chapter_strip.find_companion(b.store, b.bid, n)


def stems(b, n=1):
    return [t.extra.get("layer") for t in chapter_strip.shown(project(b, n)) if t.clips]


def speech(b, n=1):
    return [(c.id, c.take, c.takes, c.payload) for c in book_project.narration_clips(project(b, n))]


def test_score_render_approval_gain_followup_nested_undo_and_export_inputs(book):
    source = speech(book)
    original = fingerprint(project(book))
    draft = preview(book)
    assert original == fingerprint(project(book))
    assert len(draft["audio"]) == 3
    dry, mix, stems_only = [v["bytes"] for v in draft["audio"]]
    assert dry[:4] == mix[:4] == stems_only[:4] == b"RIFF" and dry != mix != stems_only
    measured = {s["id"]: next(c["to"] for c in s["controls"] if c["field"] == "gain_db")
                for s in draft["subjects"] if s["kind"] == "clip"}
    muted = draft["state"]["level"](delta_db=-3)
    assert muted["audio"][1]["bytes"] != mix
    # A follow-up moves each clip from the level measured against the narration.
    for item in muted["subjects"]:
        if item["kind"] == "clip":
            assert {"field": "gain_db", "to": pytest.approx(measured[item["id"]] - 3)} in item["controls"]
    assert not stems(book)
    receipt = draft["execute"]()
    assert set(stems(book)) == {"music", "ambience"}
    layers = chapter_strip.shown(project(book))
    assert {s["id"] for s in draft["subjects"] if s["kind"] == "clip"} == {cid for t in layers for cid in t.clips}
    assert all(s["chapter"] == 1 and s["change"] == "added" for s in draft["subjects"])
    assert speech(book) == source and not stems(book, 2)
    p = project(book)
    for t in chapter_strip.shown(p):
        assert t.layout == "anchored" and t.extra["assistant_score"]
        for cid in t.clips:
            c = p.clip(cid)
            assert c.placement["anchor"] in {v[0] for v in source}
            assert book.store.artifacts.record(c.take)["args"]["training_allowed"] is False
    # An approved follow-up must not share mutable clips with its undo snapshot.
    proposal = receipt["state"]["level"](delta_db=-3)
    for item in proposal["subjects"]:
        assert item["kind"] == "clip"
        saved = p.clip(item["id"]).gain_db
        assert saved == measured[item["id"]]
        assert item["controls"] == [{"field": "gain_db", "from": saved, "to": pytest.approx(saved - 3)}]
    lower = proposal["execute"]()
    target = project(book)
    assert all(target.clip(cid).gain_db == pytest.approx(p.clip(cid).gain_db - 3)
               for t in chapter_strip.shown(target) for cid in t.clips)
    lower["undo"]()
    assert fingerprint(p) == fingerprint(project(book))
    remove = ask(book, choice=REMOVE)["execute"]()
    assert not stems(book) and speech(book) == source
    remove["undo"]()
    assert fingerprint(p) == fingerprint(project(book))
    receipt["undo"]()
    assert not stems(book) and speech(book) == source


def test_scene_selection_attaches_only_one_requested_bed_to_its_first_line(book, monkeypatch):
    ambience = dict(layers=["ambience"])
    receipt = preview(book, choice=ambience, enhance="scene", startLine=2, endLine=3)["execute"]()
    p = project(book)
    track, = chapter_strip.shown(p)
    clip = p.clip(track.clips[0])
    assert track.extra["layer"] == "ambience" and clip.placement["anchor"] == speech(book)[1][0]
    # The two characters here share the same actor. The engine uses its same-voice pause.
    assert book.store.take_dur(clip.take) == pytest.approx(4 + book.workflow.engine.pace["gap_same"], abs=.003)
    monkeypatch.setattr(book.model, "bind", lambda p: pytest.fail("this layer already exists"))
    duplicate = ask(book, choice=ambience, enhance="scene", startLine=2, endLine=3)
    assert duplicate["warning"] and "render" not in duplicate and "execute" not in duplicate
    assert any("Kept existing ambience" in row for row in duplicate["details"])
    receipt["undo"]()


@pytest.mark.parametrize("sparse, soft", [(True, True), (False, False)])
def test_typed_scoring_preferences_control_the_preview_and_saved_clips(book, sparse, soft):
    before = fingerprint(project(book))
    choice = dict(layers=["ambience", "music"], music_mood="grief", sparse_music=sparse, soft_backing=soft)
    plan = score.propose(book, "A quiet city full of emotional scenes.", book.context, None, book.model,
                         choice=choice, resolve_targets=True)
    assert plan["details"][0] == ("Sparse music" if sparse else "Music") + " · Ambience"
    wanted = balance.UNDER_DB + (4 if soft else 0)
    assert any(f"{wanted:g} dB under the measured narration" in row for row in plan["details"])
    draft = plan["render"](threading.Event())
    assert fingerprint(project(book)) == before
    receipt = draft["execute"]()
    reached = under(book)
    assert reached and max(reached.values()) - min(reached.values()) < .3
    assert sum(f"{wanted:g} dB under the narration" in row for row in draft["details"]) == len(reached)
    receipt["undo"]()
    assert fingerprint(project(book)) == before


def under(book):
    """How far below the saved speech each backing layer sits, with one level per layer.

    Playback adds the chapter's own speech level on top, so every layer differs
    from the distance that was asked for by that same amount.
    """
    result, found = project(book), {}
    heard = result
    for track in chapter_strip.shown(result):
        clips = [result.clip(cid) for cid in track.clips]
        assert len({clip.gain_db for clip in clips}) == 1
        clip = clips[0]
        found[track.extra["layer"]] = balance.speech(book.store, heard, clip) - balance.source(book.store, clip) - clip.gain_db
    return found


@pytest.mark.parametrize("near, far", [(8., 28.), (12., 36.)])
def test_the_caller_sets_how_far_under_the_narration_each_layer_sits(book, near, far):
    choice = dict(layers=["ambience", "music"], music_mood="grief", music_under_db=near, ambience_under_db=far)
    plan = score.propose(book, "A quiet city full of emotional scenes.", book.context, None, book.model,
                         choice=choice, resolve_targets=True)
    draft = plan["render"](threading.Event())
    receipt = draft["execute"]()
    reached = under(book)
    assert reached["ambience"] - reached["music"] == pytest.approx(far - near, abs=.3)
    for name, wanted in (("Music", near), ("Ambience", far)):
        assert any(f"{name} · {wanted:g} dB under the narration" in row for row in draft["details"])
    # A layer the caller placed far under the speech is flagged before it is saved.
    assert ("hard to hear" in (draft.get("warning") or "")) == (far > balance.FAINT_DB)
    receipt["undo"]()


def test_level_followups_update_the_audio_card_warning_and_receipt_together(book):
    choice = dict(layers=["ambience"], ambience_under_db=29.)
    proposal = score.propose(book, "Add ambience", book.context, None, book.model, choice=choice, resolve_targets=True)
    draft = proposal["render"](threading.Event())
    for change, expected in [(None, 29), (-5, 34), (5, 29)]:
        if change:
            draft = draft["state"]["level"](delta_db=change)
        speech, _, backing = [sf.read(io.BytesIO(v["bytes"]), dtype="float32")[0] for v in draft["audio"]]
        heard = balance.active(speech) - balance.active(backing)
        assert heard == pytest.approx(expected, abs=.3)
        row, = draft["mix_check"]["layer_levels"]
        assert row["under_db"] == expected and row["faint"] == (expected > 30)
        assert ("hard to hear" in draft["warning"]) == row["faint"]
        assert [d for d in draft["details"] if "dB under" in d] == [f"Ch 1 · Ambience · {expected} dB under the narration"]
    receipt = draft["state"]["level"](delta_db=-5)["execute"]()
    assert "hard to hear" in receipt["warning"] and "Ch 1 · Ambience · 34 dB under the narration" in receipt["details"]
    receipt["undo"]()


@pytest.mark.parametrize("voiced", [{6, 7, 8, 9, 10}, {3}, set()])
def test_balance_checks_the_end_and_finds_speech_between_sample_points(monkeypatch, voiced):
    clips = [SimpleNamespace(id=i, gain_db=0.) for i in range(11)]
    seen = []

    def speech(store, project, clip):
        seen.append(clip.id)
        return -20. if clip.id in voiced else None

    monkeypatch.setattr(balance, "source", lambda store, clip: -50.)
    monkeypatch.setattr(balance, "speech", speech)
    measurement = balance.settle(None, None, clips)
    assert seen[:6] == [0, 2, 4, 6, 8, 10]
    assert len(set(seen)) == len(seen)
    if voiced:
        assert measurement.samples == len(voiced.intersection(seen))
        assert {c.gain_db for c in clips} == {13.}
    else:
        assert measurement is None and {c.gain_db for c in clips} == {0.}


def test_a_louder_narration_carries_the_backing_with_it():
    quiet = balance.gain(sound_db=-50., speech_db=-30.)
    loud = balance.gain(sound_db=-50., speech_db=-12.)
    assert loud - quiet == pytest.approx(18.) and quiet == pytest.approx(-30. - balance.UNDER_DB + 50.)
    # The timeline's own limits still apply.
    assert balance.gain(-90., -10.) == balance.HIGHEST_GAIN_DB and balance.gain(0., -70., 40.) == balance.LOWEST_GAIN_DB
    tone = .1 * np.sin(np.arange(44100) / 20)
    assert balance.active(np.r_[tone, np.zeros(44100 * 3)]) == pytest.approx(balance.active(tone), abs=.5)


def test_no_render_approval_when_the_sole_passage_has_no_music_to_add(book, monkeypatch):
    monkeypatch.setattr(book.model, "ask", lambda *args, **kwargs: {})
    before = fingerprint(project(book))
    card = score.propose(book, "Use music just for the highlights.", dict(book.context, enhance="chapter"),
                         None, book.model, choice=dict(layers=["music"], sparse_music=True), resolve_targets=True)
    assert not card.get("confirm") and not card.get("render") and not card.get("execute"), card
    assert "music" in card["detail"].lower()
    assert fingerprint(project(book)) == before


def test_backing_never_anchors_to_a_locked_line(book):
    p = project(book)
    row = speech(book)[3][0]
    p.clip(row).extra[LOCKED] = True
    book.store.save(p)
    layout = chapter_strip.layout(book.workflow.engine.root, rows(book), book.workflow.engine.pace)["lines"]
    before = fingerprint(project(book))
    proposal = score.propose(book, "Add a score.", dict(book.context, enhance="chapter", line=None), None, book.model,
                             choice=dict(layers=["music"], music_mood="memory"), resolve_targets=True)
    draft = proposal["render"](threading.Event())
    backing, hz = sf.read(io.BytesIO(draft["audio"][2]["bytes"]))
    for line in layout[:3]:
        start = round((line["start_s"] + .1) * hz)
        samples = backing[start:start + int(1.8 * hz)]
        assert len(samples) and abs(samples).max() > .0001
    assert fingerprint(project(book)) == before
    receipt = draft["execute"]()
    latest = project(book)
    assert latest.clip(row).extra[LOCKED] is True
    for track in chapter_strip.shown(latest):
        assert all(latest.clip(cid).placement["anchor"] != row for cid in track.clips)
    receipt["undo"]()
    assert fingerprint(project(book)) == before


def test_preserving_dialogue_does_not_automatically_remove_its_background(book):
    choice = dict(layers=["ambience"])
    proposal = score.propose(book, "Add ambience, but leave the dialogue unchanged.",
                             dict(book.context, enhance="chapter", line=None), None, book.model,
                             choice=choice, resolve_targets=True)
    assert proposal["detail"] == "Chapter 1 · lines 1–4"
    receipt = proposal["render"](threading.Event())["execute"]()
    track, = chapter_strip.shown(project(book))
    assert len(track.clips) == 1
    receipt["undo"]()


def test_existing_music_never_invokes_the_music_reader_or_claims_a_new_mood(book, monkeypatch):
    preview(book, choice=dict(layers=["music"]))["execute"]()
    assert stems(book) == ["music"]
    monkeypatch.setattr(book.model, "palette", lambda *a: pytest.fail("keep existing music"))
    proposal = ask(book)
    assert proposal["warning"]
    assert any("Kept existing music" in d for d in proposal["details"])
    assert not any("Music" in d or "grief" in d or "unscored" in d for d in proposal["details"])
    draft = proposal["render"](threading.Event())
    assert any("Kept existing music" in row for row in draft["details"])
    draft["execute"]()
    assert set(stems(book)) == {"music", "ambience"}


def test_skip_satisfied_opening_without_skipping_later_chapters_or_placement(book, monkeypatch):
    ambience = dict(layers=["ambience"])
    preview(book, choice=ambience)["execute"]()
    saved = fingerprint(project(book))
    bound = []
    monkeypatch.setattr(book.model, "bind", lambda p: bound.append(p.id) or book.model)
    proposal = ask(book, choice=ambience, enhance="book")
    assert not bound
    draft = proposal["render"](threading.Event())
    assert bound == [project(book, 2).id]
    receipt = draft["execute"]()
    assert fingerprint(project(book)) == saved and stems(book, 2) == ["ambience"]
    receipt["undo"]()
    placed = preview(book, choice=dict(ambience, place_voices=True))["execute"]()
    assert project(book).extra["voice_pan"] and stems(book) == ["ambience"]
    assert len(bound) == 1
    placed["undo"]()


def test_additional_beds_never_replace_existing_tracks_and_removal_preserves_a_lock(book):
    preview(book)["execute"]()
    p = project(book)
    track = next(t for t in p.tracks if t.extra.get("layer") == "music")
    track.extra[LOCKED] = True
    track.gain_db = -4.
    book.store.save(p)
    current = fingerprint(p)
    plan = ask(book, choice=REMOVE)
    assert plan["warning"]
    receipt = plan["execute"]()
    assert stems(book) == ["music"] and project(book).track(track.id) == track
    receipt["undo"]()
    assert current == fingerprint(project(book))


def test_short_lead_in_starts_at_a_line_boundary_in_all_auditions(book):
    p, _ = chapter_strip.companion(book.store, book.bid, 1, "Chapter", create=True)
    track = chapter_strip.shown(p)[0]
    take = book_project.narration_clips(p)[1].take
    book.store.add_clip(p.id, track.id, takes=[take], name="Cue", start_s=1.7)
    edit = ask(book, choice=dict(change="mute", layers=["music"]))
    assert "from 0.0s" in edit["details"][0]
    (a, rate), (b, _) = [sf.read(io.BytesIO(x["bytes"]), dtype="float32") for x in edit["audio"][:2]]
    assert np.array_equal(a[:int(1.6 * rate)], b[:int(1.6 * rate)])
    assert np.max(abs(a[2 * rate:3 * rate] - b[2 * rate:3 * rate])) > .05


def test_late_manual_cue_is_audible_in_the_change_sample_and_undo_restores_it(book):
    lines = rows(book)
    path = "studio/cache/long-opening.wav"
    time = np.arange(54 * 24000) / 24000
    sf.write(book.workflow.engine.root / path, .08 * np.sin(2 * np.pi * 180 * time), 24000)
    lines[0]["res"] = dict(path=path, dur=54, ref_id="long")
    book.workflow.shelf.save_lines(book.bid, 1, lines)
    p, _ = chapter_strip.companion(book.store, book.bid, 1, "Chapter", create=True)
    track = chapter_strip.shown(p)[0]
    take = book_project.narration_clips(p)[1].take
    book.store.add_clip(p.id, track.id, takes=[take], name="Manual", start_s=52)
    original = fingerprint(project(book))
    for change in ("mute", "remove"):
        edit = ask(book, choice=dict(change=change, layers=["music"]))
        assert "51.0s" in edit["details"][0]
        (a, rate), (b, _) = [sf.read(io.BytesIO(x["bytes"]), dtype="float32") for x in edit["audio"][:2]]
        assert np.array_equal(a[:rate], b[:rate])
        assert np.max(abs(a[rate:2 * rate] - b[rate:2 * rate])) > .05
        assert fingerprint(project(book)) == original
        edit["execute"]()["undo"]()
        assert fingerprint(project(book)) == original


def test_score_audition_adds_chapter_loudness_once_without_saving_it(book):
    engine = book.workflow.engine
    lines = rows(book)
    for i, line in enumerate(lines):
        source, sr = sf.read(engine.root / line["res"]["path"])
        path = f"studio/cache/quiet-{i}.wav"
        sf.write(engine.root / path, source * .1, sr)
        line["res"] = dict(path=path, dur=2, ref_id="quiet")
    book.workflow.shelf.save_lines(book.bid, 1, lines)
    layout = chapter_strip.chapter_layout(engine.root, book.bid, 1, engine.pace, book.store)
    assert layout["level_db"] > 10
    original = fingerprint(project(book))
    draft = preview(book, choice=dict(layers=["ambience"]))
    dry, mix, backing = [sf.read(io.BytesIO(x["bytes"]), dtype="float32")[0] for x in draft["audio"]]
    first = layout["lines"][0]
    voice, sr = sf.read(engine.root / first["path"])
    expected = voice * 10 ** ((layout["level_db"] + first["gain_db"]) / 20)
    np.testing.assert_allclose(dry[:sr, 0], expected[:sr], atol=4e-5)
    np.testing.assert_allclose(mix[:sr] - backing[:sr], dry[:sr], atol=1e-4)
    assert fingerprint(project(book)) == original
    receipt = draft["execute"]()
    assert book_project.narration_track(project(book)).gain_db == 0
    receipt["undo"]()
    assert fingerprint(project(book)) == original


def test_cancelled_preview_and_changed_chapter_cannot_apply_or_undo(book):
    render = ask(book)["render"]
    stop = threading.Event()
    stop.set()
    with pytest.raises(ValueError, match="Cancelled"):
        render(stop)
    assert not stems(book)
    a, b = preview(book), preview(book)
    receipt = a["execute"]()
    with pytest.raises(ValueError):
        b["execute"]()
    p = project(book)
    chapter_strip.shown(p)[0].gain_db = -3.
    book.store.save(p)
    with pytest.raises(ValueError):
        receipt["undo"]()
    assert fingerprint(project(book)) == fingerprint(p)


def test_whole_book_is_all_or_nothing_on_save_failure(book, monkeypatch):
    draft = preview(book, enhance="book")
    saved = {n: fingerprint(project(book, n)) for n in (1, 2)}
    prior = book.store.save
    def fail(p):
        if p.id == project(book, 2).id and chapter_strip.shown(p):
            raise OSError("simulated write failure")
        return prior(p)
    monkeypatch.setattr(book.store, "save", fail)
    with pytest.raises(ValueError):
        draft["execute"]()
    assert {n: fingerprint(project(book, n)) for n in (1, 2)} == saved


def test_position_is_opt_in_and_respects_manual_seats(book):
    p = project(book)
    cast = speech(book)
    p.extra["voice_pan"] = {cast[1][0]: .45}
    book.store.save(p)
    draft = preview(book, choice=dict(layers=["ambience"], place_voices=True))
    assert [s["id"] for s in draft["subjects"] if s["kind"] == "line"] == ["4"]
    result = draft["execute"]()
    assert speech(book) == cast
    positions = project(book).extra["voice_pan"]
    line, = (s for s in draft["subjects"] if s["kind"] == "line")
    assert line["controls"] == [{"field": "pan", "from": 0, "to": positions[cast[3][0]]}]
    assert set(positions) == {cast[1][0], cast[3][0]} and positions[cast[1][0]] == .45
    result["undo"]()
    assert project(book).extra["voice_pan"] == p.extra["voice_pan"]


def test_fallback_is_disclosed_and_cannot_create_ungrounded_events(book, monkeypatch):
    monkeypatch.setattr(Director, "available", property(lambda self: False))
    book.model = Director()
    draft = preview(book)
    assert "script cues" in draft["warning"]
    draft["execute"]()
    assert "effects" not in stems(book)


@pytest.mark.parametrize("value", [
    ("Did the door slam?", "A", "door"), ("桌上的纸条写着门铃响了。", "A", "bell"),
    ("She had imagined the knock.", "N", "knock"), ("The clock had never ticked.", "N", "clock"),
])
def test_a_generated_event_requires_current_narration_evidence(value):
    text, role, effect = value
    row = plan.Line("a", role, text, 0., 3.)
    proposal = dict(colors={"1": "tension"}, location="office", cues={"1": dict(sound=effect, air="alone")})
    answer = reading.read([row], lambda *a, **kw: proposal)
    assert not plan.plan(answer.lines, 3., answer.mood, answer.setting).effects


@pytest.mark.parametrize("query", ["add some sad music", "加一点悲伤的配乐"])
def test_music_on_recorded_line_with_unfinished_neighbours(book, query, monkeypatch):
    from kakapo import books
    from kakapo.project.model import ProjectError
    from kakapo.reviewer import mix_stream

    saved = rows(book)
    for i in (0, 3):
        line = saved[i]
        line.update(text="Still being written.", res=None)
        line["req"] = dict(line["req"], text=line["text"])
        line["key"] = books.line_key(line["req"])
    book.workflow.shelf.save_lines(book.bid, 1, saved)
    original = fingerprint(project(book))
    voices = speech(book)
    monkeypatch.setattr(book.model, "palette", lambda *a: pytest.fail("story palette cannot override the request"))
    # The model reads "sad" from the request and fills the typed mood; Studio does not parse the words.
    music = dict(layers=["music"], music_mood="grief")
    with pytest.raises(Clarify):
        ask(book, query, music, enhance="auto", line=1)
    proposal = ask(book, query, music, enhance="auto", line=2)
    assert "grief" in proposal["details"][-1] and "silent" in proposal["warning"]
    draft = proposal["render"](threading.Event())
    before, mix, backing = [sf.read(io.BytesIO(item["bytes"]))[0] for item in draft["audio"]]
    assert not before[:1000].any() and np.std(before) > 0
    assert np.std(backing) > 0 and not np.array_equal(before, mix)
    assert fingerprint(project(book)) == original
    receipt = draft["state"]["level"](delta_db=-3)["execute"]()
    current = project(book)
    assert speech(book) == voices and len(book_project.narration_track(current).clips) == 4
    track, = [t for t in chapter_strip.shown(current) if t.clips]
    assert current.clip(track.clips[0]).placement["anchor"] == voices[1][0]
    with pytest.raises(ProjectError, match="incomplete"):
        mix_stream.Timeline(current, book.store.artifacts)
    receipt["undo"]()
    assert fingerprint(project(book)) == original


@pytest.mark.parametrize("layers", [["effects"], ["music"], ["ambience"], ALL])
def test_without_a_selected_line_the_score_covers_the_open_chapter(book, layers):
    before = fingerprint(project(book))
    card = ask(book, "Score this chapter where appropriate.", dict(layers=layers), enhance="auto", line=None)
    assert card["detail"] == "Chapter 1 · lines 1–4" and card["render"]
    assert fingerprint(project(book)) == before


def test_automatic_scope_follows_the_selection_not_the_playhead(book):
    ctx = dict(enhance="auto", line=None, playheadLine=3)
    assert "lines 1–4" in ask(book, "Make it cinematic", **ctx)["detail"]
    assert "line 3" in ask(book, "Make it cinematic", **dict(ctx, line=3))["detail"]


def test_brief_can_direct_a_progression_without_changing_voice_or_silence():
    calls = []

    def ask_model(prompt, schema, **kw):
        calls.append(prompt)
        if "delivery" in schema["properties"]:
            return {"delivery": {"1": "normal", "2": "normal"}}
        return {"colors": {"1": "suspicion", "2": "release"}}

    lines = [plan.Line("1", "A", "Perhaps.", 0, 4, emotion="happy"),
             plan.Line("2", "A", "There.", 4, 9, emotion="sad")]
    result = reading.read(lines, ask_model, layers={"music"}, force_music=True, music_mood="changing",
                          brief="Start with doubt, end on hope.")
    delivery, colors = calls
    assert "Start with doubt" in colors and "Start with doubt" not in delivery
    assert [row.music_mood for row in result.lines] == ["suspicion", "release"]
    assert [row.emotion for row in result.lines] == ["happy", "sad"]
    assert not any(row.hushed or row.silence or row.no_music for row in result.lines)


def test_manual_lanes_are_reused_without_ownership_changes_and_undo_restores_them(book):
    from kakapo.studio.conversation.context import kind

    pid = project(book).id
    store = book.store
    for title, key in [("Protected", "locked"), ("Signed off", "approved"), ("Private", "hidden")]:
        p, lane = store.add_track(pid, title, "effects")
        lane.extra[key] = True
        store.save(p)
    _, muted = store.add_track(pid, "Off", "music")
    store.change_track(pid, muted.id, mute=True)
    store.add_track(pid, "Flow", "effects", "flow")
    _, music = store.add_track(pid, "Theme", "music")
    _, sounds = store.add_track(pid, "Sounds", "effects")
    p, dedicated = store.add_track(pid, "Room tone", "effects")
    dedicated.extra["layer"] = "ambience"
    store.save(p)
    original = project(book)
    draft = preview(book)
    assert fingerprint(project(book)) == fingerprint(original)
    saved = draft["execute"]()
    after = project(book)
    assert [t.id for t in after.tracks] == [t.id for t in original.tracks]
    for lane in original.tracks:
        current = after.track(lane.id)
        if lane.id in (music.id, dedicated.id):
            assert current.name == lane.name and current.extra == lane.extra
            assert current.clips
            for cid in current.clips:
                clip = after.clip(cid)
                assert clip.track == lane.id
                assert kind(after, clip) == ("music" if lane.id == music.id else "ambience")
        else:
            assert current == lane
    assert after.track(sounds.id).clips == []
    remove = ask(book, choice=REMOVE)["execute"]()
    assert chapter_strip.shown(project(book)) == chapter_strip.shown(original)
    remove["undo"]()
    saved["undo"]()
    assert fingerprint(project(book)) == fingerprint(original)
