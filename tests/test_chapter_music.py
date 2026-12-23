"""Installed local workers are usable directly from the script, with a reversible audition."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from kakapo.studio import chapter_strip
from kakapo.studio.conversation.model_catalog_ops import installed_tools
from kakapo.studio.conversation.preview import fingerprint
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_books import studio as studio
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act, ask, stamp
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book
from tests.test_pool import install_plugins, make_registry


def music(**kwargs):
    return plan(dict(op="music/1", prompt="soft instrumental piano", **kwargs))


def test_book_uses_local_music_on_selected_passage_and_restores_it(desk, studio, model):
    queue, calls = model
    queue.extend([music(model="Test Music"), KEEP])
    get = lambda: chapter_strip.find_companion(desk.store, studio.context["book"], 1)
    before = fingerprint(get())
    reply = book(desk, studio, "给选中的台词加背景音乐", line=None, startLine=2, endLine=3)
    assert "Test Music" in calls[0][0]["installed_local_models_by_operation"]["music/1"]
    assert reply["confirm"] == "Render preview" and "Test Music" in reply["details"], reply
    assert not studio.workflow.plans.jobs
    draft = act(desk, reply)
    assert len(draft["audio"]) == 3 and fingerprint(get()) == before
    done = act(desk, draft)
    project = get()
    track, = chapter_strip.shown(project)
    assert track.kind == "music"
    clip = project.clip(track.clips[0])
    assert clip.kind == "music" and "model" not in clip.payload
    times = desk.store.times(project)
    speech = chapter_strip.narration_track(project).clips
    start, duration = times[clip.id]
    assert start == pytest.approx(times[speech[1]][0], abs=.001)
    assert start + duration == pytest.approx(sum(times[speech[2]]), abs=.001)
    act(desk, done, undo=True)
    assert fingerprint(get()) == before


@pytest.mark.parametrize("args", [dict(model="Unknown"), dict(dur_s=599), dict(start_s=600)])
def test_requested_worker_or_span_cannot_silently_change(desk, studio, model, args):
    queue, _ = model
    queue.extend([music(**args)] * 3)
    result = book(desk, studio, "Add instrumental music", line=2)
    assert not result.get("token") and not studio.workflow.plans.jobs


def test_model_evidence_is_current_local_and_only_public_names():
    def worker(name, network="setup", remote=False):
        return SimpleNamespace(id=name, name=name, variant=SimpleNamespace(network=network), remote=remote, ops=["music/1"])

    workers = [worker("Local"), worker("Cloud", remote=True), worker("Online", network="run"), worker("/private/path")]
    ready = {p.id for p in workers}
    executor = SimpleNamespace(registry=SimpleNamespace(plugins=lambda: workers), ready=lambda: ready, bindings={"music/1": 1})
    assert installed_tools(executor) == {"music/1": ["Local"]}
    ready.clear()
    assert installed_tools(executor) == {}


def test_named_music_model_is_resolved_on_project_timeline_too(desk, model):
    queue, _ = model
    before = stamp(desk)
    queue.extend([music(model="Test Music", dur_s=2, placement="background"), KEEP])
    proposal = ask(desk, "Add 2 seconds of piano with Test Music")
    assert "Test Music" in str(proposal["details"]) and proposal.get("token")
    preview = act(desk, proposal)
    assert preview.get("audio") and stamp(desk) == before
    receipt = act(desk, preview)
    act(desk, receipt, undo=True)
    assert stamp(desk) == before


def test_a_length_the_model_leaves_out_is_shown_before_anything_renders(desk, studio, model):
    # Studio no longer matches numbers in the words. The card states the length; the user approves it.
    queue, log = model
    queue.extend([music(), KEEP])
    result = book(desk, studio, "Generate only 2 seconds of piano", line=None)
    assert result.get("token") and not log[0][0].get("rejected") and not studio.workflow.plans.jobs
    assert result["detail"] == "Chapter 1 · 0.0–8.8 s"  # The whole span the model chose, stated before approval.


def test_new_music_worker_is_discovered_between_turns_and_pinned_through_render(desk, studio, model, tmp_path):
    queue, calls = model
    plans = studio.workflow.plans
    plans.reload = lambda: make_registry(tmp_path)
    queue.extend([music(model="Test Music"), music(model="Second Composer"), KEEP])
    first = book(desk, studio, "Add music with Test Music", line=2)
    assert first.get("token")
    assert "Second Composer" not in calls[0][0]["installed_local_models_by_operation"]["music/1"]

    # Register another provider without changing the action, server or conversation.
    plugins = install_plugins(tmp_path, ("test.second", "test.music", []))
    manifest = plugins / "test.second" / "plugin.toml"
    manifest.write_text(manifest.read_text().replace("Test Music", "Second Composer"))
    worker = manifest.with_name("worker.py")
    worker.write_text(worker.read_text().replace("test.music@", "test.second@"))
    second = book(desk, studio, "Use Second Composer instead", previous=first, line=2)
    assert "Second Composer" in calls[1][0]["installed_local_models_by_operation"]["music/1"]
    assert "Second Composer" in second["details"]
    draft = act(desk, second)
    assert len(draft["audio"]) == 3
    done = act(desk, draft)
    project = chapter_strip.find_companion(desk.store, studio.context["book"], 1)
    track, = chapter_strip.shown(project)
    clip = project.clip(track.clips[0])
    assert plans.artifacts.record(clip.take)["plugin"] == "test.second@1.0.0"
    act(desk, done, undo=True)


@pytest.mark.parametrize("workspace", ["chapter", "timeline"])
def test_setup_follows_registry_and_rechecks_readiness(desk, studio, model, workspace):
    queue, _ = model
    plans = studio.workflow.plans
    installed = set()
    plans.installed = lambda: installed

    def propose():
        queue.append(music(dur_s=2))
        if workspace == "chapter":
            return book(desk, studio, "Add piano", line=None)
        return ask(desk, "Add two seconds of piano")

    card = propose()
    assert not card.get("token") and not plans.jobs
    assert card["links"][0]["plugin"] == "test.music", card
    assert "Test Music" in card["links"][0]["label"]
    installed.add("test.music")
    assert propose().get("token")
    assert not plans.jobs


def test_setup_never_recommends_instrumental_worker_for_lyrics(desk, studio, model):
    queue, _ = model
    plans = studio.workflow.plans
    plans.installed = lambda: set()
    queue.extend([music(lyrics="Night falls"), KEEP])
    card = book(desk, studio, 'Sing "Night falls" softly', line=None)
    assert card["links"][0]["target"] == "models" and "plugin" not in card["links"][0]
    assert not card.get("token") and not plans.jobs


@pytest.mark.parametrize("change", ["none", "unready", "changed_project", "followup", "different_plugin"])
def test_dependency_resume_rechecks_exact_turn_and_provider(desk, studio, model, change):
    from tests.test_agent_loop import advance

    queue, calls = model
    plans = studio.workflow.plans
    installed = set()
    plans.installed = lambda: installed
    queue.extend([music(dur_s=2), KEEP])
    card = ask(desk, "Add two seconds of piano")
    assert card["setupPlugin"] == "test.music" and card["canAdvance"]
    assert not card.get("token")
    if change != "unready":
        installed.add("test.music")
    if change == "changed_project":
        desk.store.change_clip(desk.p.id, "c1", pan=.3)
    if change == "followup":
        queue.append(KEEP)
        ask(desk, "Tell me about this scene", previous=card)
    if change == "different_plugin":
        with (Path(plans.registry.get("test.music").folder) / "plugin.toml").open("a") as f:
            f.write("\n# revised\n")
    before, count = stamp(desk), len(calls)
    result = advance(desk, card, status=200 if change == "none" else 409)
    if change == "none":
        assert result.get("token") and not result.get("audio") and not result.get("setupPlugin")
        advance(desk, card, status=409)
    assert stamp(desk) == before and not plans.jobs and len(calls) == count
