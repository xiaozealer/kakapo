"""Chapter track batches through the assistant API with three independent synthetic tones."""
import io

import numpy as np
import pytest
import soundfile as sf

from kakapo import book_project
from kakapo.project.store import LOCKED, hidden
from kakapo.studio.conversation.preview import fingerprint
from tests.chapter_fixture import rows
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_chapter_ops import add_music, project
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book
from tests.test_projects_api import wav_bytes

REQUEST = "Set the Suite music track to -4 dB in this chapter, set the Arcade ambience track to -9 dB."
TONES = (440, 620, 820)


@pytest.fixture
def backing(studio):
    """The unrequested second music track makes a role-only choice ambiguous."""
    suite = add_music(studio)
    store = studio.workflow.plans.store
    pid = project(studio).id
    _, arcade = store.add_track(pid, "Arcade", "effects")
    _, reprise = store.add_track(pid, "Suite reprise", "music")
    tones = [store.artifacts.put_bytes(wav_bytes(2, sr=24000, freq=f, amp=.04), "wav") for f in TONES]
    store.add_clip(pid, arcade.id, [tones[1]], name=arcade.name)
    p, _ = store.add_clip(pid, reprise.id, [tones[2]], name=reprise.name)
    p.track(arcade.id).extra["layer"] = "ambience"
    p.clip(p.track(suite).clips[0]).takes = [tones[0]]
    store.save(p)
    return [suite, arcade.id, reprise.id]


def step(layer, name, db):
    return dict(op="backing_track", layer=layer, gain_db=db, **({"name": name} if name else {}))


def preview(desk, studio, model, message=REQUEST, *, lang="en", suite="Suite", arcade="Arcade", levels=(-4, -9)):
    queue, log = model
    queue.extend([plan(step("ambience", arcade, levels[1]), step("music", suite, levels[0])), KEEP])
    original = fingerprint(project(studio))
    card = book(desk, studio, message, lang=lang, line=None)
    assert "backing_track" in log[0][0]["tools"]["plan"]["operations"]
    assert fingerprint(project(studio)) == original
    return card


def amplitudes(desk, item):
    response = desk.client.get(item["url"])
    assert response.status_code == 200
    samples, rate = sf.read(io.BytesIO(response.content), always_2d=True)
    # One second makes each integer frequency an exact FFT bin.
    spectrum = np.abs(np.fft.rfft(samples[:rate].mean(axis=1)))
    return spectrum[list(TONES)]


@pytest.mark.parametrize("already_saved", [False, True])
def test_separation_and_subsequent_mix_round_trip_track_order(desk, studio, backing, model, already_saved):
    queue, log = model
    p = project(studio)
    target = p.track(backing[1]).clips[0]
    queue.append(plan("separate/1"))
    context = dict(workspace="timeline", project=p.id, clip=target)
    result = desk.client.post("/api/assistant", json=dict(message="Remove music from this recording.", context=context))
    assert result.status_code == 200
    audition = act(desk, result.json())
    assert audition.get("audio")
    act(desk, audition)
    assert not queue
    log.clear()
    separated = project(studio)
    assert [hidden(t) for t in separated.tracks] == [False, False, False, False, True]
    if already_saved:
        # Before the store invariant was shared, separation inserted the
        # muted stem after the hidden track. Do not migrate it during Undo.
        separated.tracks.insert(-1, separated.tracks.pop())
        studio.workflow.plans.store.save(separated)
    before = fingerprint(separated)
    approval = preview(desk, studio, model)
    receipt = act(desk, approval)
    act(desk, receipt, undo=True)
    assert fingerprint(project(studio)) == before


@pytest.mark.parametrize("lang,message", [
    ("en", REQUEST),
    ("en", REQUEST.replace(", ", "\n")),
    ("zh", "本章配乐轨「Suite」设为-4分贝，环境声轨「Arcade」调到-9分贝。"),
    ("zh", "本章配乐轨「Suite」设为-4分贝！环境声轨「Arcade」调到-9分贝。"),
])
def test_one_chapter_audition_applies_both_levels_and_undoes_together(desk, studio, backing, model, lang, message):
    original = project(studio)
    script = rows(studio)
    card = preview(desk, studio, model, message, lang=lang)
    assert card.get("token"), card
    chapter, = card["auditions"]["items"]
    assert chapter["chapter"] == 1 and chapter["changes"] == 2
    before, after = [amplitudes(desk, item) for item in card["audio"][:2]]
    np.testing.assert_allclose(20 * np.log10(after / before), [-4, -9, 0], atol=.05)
    receipt = act(desk, card)
    saved = project(studio)
    assert receipt["refresh"] == "book" and rows(studio) == script
    assert [(c.id, c.take, c.takes) for c in book_project.narration_clips(saved)] == [
        (c.id, c.take, c.takes) for c in book_project.narration_clips(original)]
    for tid, level in zip(backing, [-4, -9, 0], strict=True):
        assert saved.track(tid).to_dict() == dict(original.track(tid).to_dict(), gain_db=level)
        assert saved.clip(saved.track(tid).clips[0]) == original.clip(original.track(tid).clips[0])
    act(desk, card, status=409)
    act(desk, receipt, undo=True)
    assert fingerprint(project(studio)) == fingerprint(original) and rows(studio) == script


def test_an_ambiguous_binding_never_offers_partial_approval(desk, studio, backing, model):
    # Two saved music tracks: a role without a name cannot pick one, so the batch is refused whole.
    message = "Set a music track to -4 dB in this chapter, set an ambience track to -9 dB."
    card = preview(desk, studio, model, message, suite=None, arcade=None)
    assert "token" not in card and "undo" not in card, card


def test_locked_second_target_blocks_the_batch(desk, studio, backing, model):
    p = project(studio)
    p.clip(p.track(backing[0]).clips[0]).extra[LOCKED] = True
    desk.store.save(p)
    card = preview(desk, studio, model)
    assert "token" not in card, card


def test_stale_chapter_approval_keeps_every_manual_level(desk, studio, backing, model):
    ticket = preview(desk, studio, model)
    assert ticket.get("token"), ticket
    p = project(studio)
    p.track(backing[0]).gain_db = -7.
    desk.store.save(p)
    changed = fingerprint(project(studio))
    act(desk, ticket, status=409)
    assert fingerprint(project(studio)) == changed
