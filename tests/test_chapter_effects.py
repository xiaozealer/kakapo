"""Script-based Foley should survive routing, passage boundaries, existing cues and undo."""
from threading import Event

import pytest

from kakapo import books
from kakapo.studio import assistant_book_effect, chapter_strip
from kakapo.studio.conversation import score
from kakapo.studio.conversation.director import Director
from kakapo.studio.conversation.preview import fingerprint
from kakapo.studio.narration import line_request
from tests.scene_reader import reader
from tests.test_assistant_book_crowd import sfx as sfx
from tests.test_assistant_plans import KEEP, plan
from tests.test_assistant_plans import model as model
from tests.test_conversation import act
from tests.test_conversation import desk as desk
from tests.test_conversation_dialogue import book as ask
from tests.test_conversation_dialogue import studio as studio
from tests.test_conversation_score import book as book
from tests.test_conversation_score import project, speech
from tests.test_pool import install_plugins, make_registry
from tests.test_projects_api import wav_bytes

REQUEST = "Add sound effects based on context for the entire chapter"


def story(studio, texts):
    script = []
    for i, text in enumerate(texts):
        name = f"studio/cache/sp_foley_{i}.wav"
        (studio.workflow.engine.root / name).write_bytes(wav_bytes(2, sr=24000, freq=275 + i))
        line = dict(text=text, label="NARRATOR", voice="Host", res=dict(path=name, dur=2, ref_id="r"))
        line["req"] = line_request(line)
        line["key"] = books.line_key(line["req"])
        script.append(line)
    studio.workflow.shelf.save_lines(studio.context["book"], 1, script)


def cues(p):
    return [(p.clip(cid).name, p.clip(cid).placement["anchor"])
            for track in chapter_strip.shown(p) for cid in track.clips]


def test_whole_chapter_effects_via_conversation(desk, studio, model, monkeypatch):
    queue, _ = model
    read = reader({"The bell rang twice.": ("bell", "bell rang", 2), "门突然打开了。": ("door", "打开")})
    monkeypatch.setattr(Director, "ask", lambda self, *a, **kw: read(*a, **kw))
    queue.extend([plan(dict(op="score", layers=["effects"])), KEEP])
    story(studio, ["The bell rang twice.", "Nobody moved.", "门突然打开了。", "She imagined a knock."])
    # No line selected: the typed score covers the open chapter.
    result = ask(desk, studio, REQUEST, line=None)
    assert result["action"] == "book-score" and "lines 1–4" in result["detail"], result
    get = lambda: chapter_strip.find_companion(desk.store, studio.context["book"], 1)
    before = fingerprint(get())
    preview = act(desk, result)
    assert preview.get("audio") and preview.get("token"), preview
    assert fingerprint(get()) == before
    done = act(desk, preview)
    assert [name for name, _ in cues(get())] == ["Bell", "Door"]
    act(desk, done, undo=True)
    assert fingerprint(get()) == before


@pytest.mark.parametrize("proposal", [
    dict(kind="tool", name="sound", arguments=dict(role="effects", source="generate", description="footsteps")),
    plan(dict(op="sfx/1", role="effects", description="footsteps")),
    dict(kind="tool", name="sound", arguments=dict(role="effects", source="generate", description="footsteps", passage=[1, 2])),
])
def test_model_can_replan_a_rejected_tool_on_the_same_chapter(studio, desk, model, monkeypatch, proposal):
    queue, calls = model
    monkeypatch.setattr(assistant_book_effect, "MAX_DURATION", 3.)
    monkeypatch.setattr(Director, "ask", lambda *a, **kw: {})
    queue.extend([proposal, plan(dict(op="score", layers=["effects"]))])
    result = ask(desk, studio, "Read the chapter and add sound effects wherever they make it more cinematic.", line=None)
    assert result["action"] == "book-score" and "lines 1–4" in result["detail"], result
    assert result["details"][0] == "Synchronized effects" and "audio" not in result
    # The host's reason reaches the model as a refused result it can act on.
    problem = calls[1][0]["rejected"][-1]
    assert len(calls) == 2 and problem["status"] == "refused" and problem["code"] == "needs_clarification"
    assert calls[1][0]["tools"] == calls[0][0]["tools"]


def test_valid_choice_survives_without_a_phrase_override(desk, studio, model):
    queue, calls = model
    queue.append(plan(dict(op="sfx/1", role="effects", description="distant footsteps")))
    result = ask(desk, studio, REQUEST)
    assert result.get("confirm") and result["action"] != "book-score", result
    assert len(calls) == 1


def test_existing_cue_only_blocks_its_own_time_and_later_windows_are_scored(book):
    story(book, ["The bell rang.", "The door slammed."] + [f"Nothing moved {i}." for i in range(18)]
          + ["站钟响了两声。"])
    voices = speech(book)
    book.model.ask = reader({"The bell rang.": ("bell", "bell rang"), "The door slammed.": ("door", "slammed"),
                             "站钟响了两声。": ("bell", "响了", 2)})

    def render(text, **selection):
        # The selection sets the scope: one line, or the whole chapter.
        plan = score.propose(book, text, dict(book.context, **(selection or dict(enhance="chapter"))), None, book.model,
                             choice=dict(layers=["effects"]))
        return plan["render"](Event())

    render("Add sound effects on line 1", enhance="auto", line=1)["execute"]()
    original = fingerprint(project(book))
    first = cues(project(book))
    assert first == [("Bell", voices[0][0])]
    draft = render(REQUEST)
    assert fingerprint(project(book)) == original
    receipt = draft["execute"]()
    after = project(book)
    assert sorted(cues(after)) == sorted([*first, ("Door", voices[1][0]), ("Bell", voices[20][0])])
    assert speech(book) == voices
    again = render(REQUEST)
    assert "execute" not in again
    assert fingerprint(project(book)) == fingerprint(after)
    receipt["undo"]()
    assert fingerprint(project(book)) == original


STORY = ["Birds were chirping in the garden.", "She walked up the gravel path.", "Nobody answered.",
         "Her keys slipped and dropped onto the stone step.", "She remembered the thunder of that night."]


def test_chapter_uses_new_ready_provider_before_saved_uninstalled_model(desk, studio, sfx, model, tmp_path):
    queue, _ = model
    story(studio, STORY)
    plans = sfx.workflow.plans
    folder = install_plugins(tmp_path, ("test.foley", "test.sfx", [])) / "test.foley"
    manifest = folder / "plugin.toml"
    manifest.write_text(manifest.read_text().replace("Test Effects", "Alternate Foley"))
    worker = folder / "worker.py"
    worker.write_text(worker.read_text().replace("test.sfx@", "test.foley@"))
    plans.reload = lambda: make_registry(tmp_path)
    plans.prefer = lambda op, ready: ("test.sfx", None)
    plans.installed = lambda: {"test.foley"}
    found = [dict(line=1, quote="chirping in the garden", sound="distant finches"),
             dict(line=4, quote="dropped onto the stone step", sound="clinking keys")]
    queue.extend([plan(dict(op="cues", cues=found)), dict(kind="reply", text="Keep.")])
    card = ask(desk, studio, "为这一章设计音效", line=None)
    assert card["details"][0] == "Alternate Foley" and not card.get("links"), card
    draft = act(desk, card)
    assert draft.get("audio") and "2 sounds" in draft["detail"]
    receipt = act(desk, draft)
    project = chapter_strip.find_companion(desk.store, studio.context["book"], 1)
    track, = chapter_strip.shown(project)
    assert len(track.clips) == 2
    assert all(plans.artifacts.record(project.clip(cid).take)["plugin"] == "test.foley@1.0.0" for cid in track.clips)
    act(desk, receipt, undo=True)
    assert not chapter_strip.shown(chapter_strip.find_companion(desk.store, studio.context["book"], 1))


def test_unavailable_provider_links_to_exact_setup_without_rendering(desk, studio, sfx, model):
    queue, _ = model
    story(studio, STORY)
    plans = studio.workflow.plans
    plans.installed = lambda: set()
    found = [dict(line=1, quote="chirping in the garden", sound="a finch singing"),
             dict(line=4, quote="dropped onto the stone step", sound="a key falling")]
    queue.append(plan(dict(op="cues", cues=found)))
    card = ask(desk, studio, "Design the soundtrack", line=None)
    assert card["setupPlugin"] == card["links"][0]["plugin"] == "test.sfx", card
    assert card["canAdvance"]
    assert "2 sounds" in card["details"][0]
    assert not card.get("token") and not plans.jobs
    assert all(any(cue["sound"] in row for row in card["details"]) for cue in found)
    plans.installed = lambda: {"test.sfx"}
    ctx = dict(studio.context, enhance="auto", playheadLine=1, line=None)
    def advance():
        return desk.client.post("/api/assistant/advance", json=dict(turn=card["turn"], context=ctx))
    response = advance()
    assert response.status_code == 200, response.text
    resumed = response.json()
    assert resumed["confirm"] == "Render preview" and not plans.jobs
    assert resumed["details"][1:3] == card["details"][-2:]
    assert advance().status_code == 409


def test_the_assistant_places_the_sounds_it_finds_in_the_story(desk, studio, sfx, model):
    """No list of supported sounds. The model names a line and a sound, and Studio makes and places it."""
    queue, calls = model
    story(studio, STORY)
    # The model miscounts the second line. Its quote still puts the sound where the words are.
    found = [dict(line=1, quote="chirping in the garden", sound="small birds chirping in a garden"),
             dict(line=3, quote="dropped onto the stone step", sound="keys dropping on a stone step")]
    queue.extend([plan(dict(op="cues", cues=found)), dict(kind="reply", text="Keep.")])
    card = ask(desk, studio, "add sound effects for all the lines in the chapter", line=None)
    assert card["confirm"] == "Render preview" and "lines 1–4 · 2 sounds" in card["detail"], card
    assert card["details"][1].startswith("line 1 · small birds chirping in a garden · at ")
    assert card["details"][2].startswith("line 4 · keys dropping on a stone step · at ")
    offered = calls[0][0]["tools"]["plan"]["operations"]["cues"]
    record = offered["arguments"]["cues"]["items"]
    assert set(record["properties"]) == {"line", "quote", "sound", "dur_s"} and record["additionalProperties"] is False
    assert "$ref" not in str(offered) and "title" not in record["properties"]["line"]
    get = lambda: chapter_strip.find_companion(desk.store, studio.context["book"], 1)
    before = fingerprint(get())
    preview = act(desk, card)
    assert preview.get("audio") and preview.get("token"), preview
    assert fingerprint(get()) == before
    done = act(desk, preview)
    project = get()
    narration = project.tracks[-1].clips
    assert cues(project) == [("small birds chirping in a garden", narration[0]), ("keys dropping on a stone step", narration[3])]
    track, = chapter_strip.shown(project)
    birds, keys = (project.clip(cid) for cid in track.clips)
    assert track.extra["layer"] == "effects" and birds.payload["prompt"] == "small birds chirping in a garden"
    # The sound starts at the quoted words, not at the top of the line.
    assert 0 < birds.placement["offset_s"] < 2 and keys.placement["offset_s"] > birds.placement["offset_s"]
    act(desk, done, undo=True)
    assert fingerprint(get()) == before


def test_sounds_for_missing_lines_or_mismatched_lists_are_never_rendered(desk, studio, sfx, model):
    queue, _ = model
    story(studio, STORY)
    bark = dict(line=9, quote="a dog barked", sound="a dog barking twice")
    for step in (dict(op="cues", cues=[bark]), dict(op="cues", cues=[dict(bark, line=2, path="/tmp/bark.wav")]),
                 dict(op="cues", cues=[dict(bark, line=2, sound=["bark"])]), dict(op="cues", cues=[])):
        queue.clear()
        queue.extend([plan(step)] * 4)
        card = ask(desk, studio, "add a dog bark", line=None)
        assert "token" not in card and "render" not in card and card["action"] == "clarify", card


def test_only_flat_closed_records_reach_a_model_as_list_items():
    from kakapo.action_schema import data_schema
    from kakapo.studio.conversation.cues import Cues

    def menu(items):
        return data_schema("cues", dict(type="object", properties=dict(cues=dict(type="array", items=items))))

    record = data_schema("cues", Cues.model_json_schema())["properties"]["cues"]["items"]
    assert menu(record) and "$ref" not in str(record)
    assert not menu(dict(record, additionalProperties=True)) and not menu({k: v for k, v in record.items() if k != "additionalProperties"})
    assert not menu(dict(record, properties=dict(record["properties"], path=dict(type="string"))))
    assert not menu(dict(record, properties=dict(record["properties"], more=dict(type="array", items=dict(type="string")))))
    assert not menu(dict(record, properties=dict(record["properties"], inner=record)))


@pytest.mark.parametrize("ctx", [
    dict(line=2, enhance=None, direct=True),
    dict(line=None, enhance="scene", startLine=1, endLine=2),
    dict(line=2, enhance="auto"),
])
def test_quote_correction_must_stay_in_selection(ctx, desk, studio, model):
    queue, _ = model
    story(studio, STORY)
    cue = dict(line=2, quote="dropped onto the stone step", sound="keys falling onto stone")
    queue.extend([plan(dict(op="cues", cues=[cue])), dict(kind="reply", text="Keep.")])
    card = ask(desk, studio, "Only add a sound to my selection", **ctx)
    assert not card.get("token") and card["action"] == "discussion" and card["detail"] == "Keep."


def test_partial_render_describes_only_successful_count(desk, studio, sfx, model, monkeypatch):
    from kakapo.project.model import ProjectError

    original = assistant_book_effect._generate

    def render(bound, ch, work, plan, renderer, cancel):
        if plan[0]["args"]["prompt"] == "keys falling on stone":
            raise ProjectError("Simulated worker failure")
        return original(bound, ch, work, plan, renderer, cancel)

    monkeypatch.setattr(assistant_book_effect, "_generate", render)
    story(studio, STORY)
    queue, _ = model
    queue.extend([plan(dict(op="cues", cues=[
        dict(line=1, quote="chirping", sound="birds chirping"),
        dict(line=4, quote="dropped", sound="keys falling on stone"),
    ])), dict(kind="reply", text="Keep.")])
    card = ask(desk, studio, "Add sounds where they occur.", line=None)
    draft = act(desk, card)
    assert "1 sound" in draft["detail"] and "4" in draft["warning"]
    assert not any("keys falling" in row for row in draft["details"])
    receipt = act(desk, draft)
    project = chapter_strip.find_companion(desk.store, studio.context["book"], 1)
    assert [name for name, _ in cues(project)] == ["birds chirping"]
    assert receipt["detail"] == draft["detail"]
    act(desk, receipt, undo=True)


def test_paged_chapter_has_one_audition_and_undo(desk, studio, sfx, model):
    queue, calls = model
    texts = [f"At gate {i}, " + "someone rang the bell. " * 7 for i in range(1, 36)]
    story(studio, texts)
    # Long verbatim anchors are valid evidence. No prefix-only proposal or approval per page.
    for start, end in ((1, 17), (17, 33), (33, 36)):
        queue.append(plan(dict(op="cues", cues=[
            dict(line=i, quote=texts[i - 1], sound=f"Bell number {i}") for i in range(start, end, 2)])))
    queue.append(dict(kind="reply", text="Keep."))
    card = ask(desk, studio, "Design the sound for the whole chapter.", line=None)
    assert "35 script lines" in card["checked"][0] and "18 sounds" in card["detail"]
    assert [row["line"] for frame, _ in calls for row in frame["reference"]["excerpt"]] == list(range(1, 36))
    get = lambda: chapter_strip.find_companion(desk.store, studio.context["book"], 1)
    before = fingerprint(get())
    preview = act(desk, card)
    assert preview["audio"] and fingerprint(get()) == before
    done = act(desk, preview)
    assert len(cues(get())) == 18
    act(desk, done, undo=True)
    assert fingerprint(get()) == before


def test_paged_proposal_expires_if_another_edit_lands(desk, studio, sfx, model, monkeypatch):
    texts = [f"A bell rang near platform {i}." for i in range(20)]
    story(studio, texts)

    def turn(self, frame, schema):
        if frame.get("page") == 2:
            story(studio, list(reversed(texts)))
        row = frame["reference"]["excerpt"][0]
        return plan(dict(op="cues", cues=[dict(line=row["line"], quote=row["text"], sound="a little bell")]))

    monkeypatch.setattr(Director, "assistant_turn", turn)
    card = ask(desk, studio, "Choose sounds for this chapter.", line=None)
    assert "changed" in card["detail"] and "token" not in card and "audio" not in card


def test_paged_collection_keeps_more_than_64_cues_and_individual_durations(desk, studio, sfx, model):
    texts = [f"At gate {i} the hatch clicked." for i in range(65)]
    story(studio, texts)
    queue, _ = model
    for first in range(0, len(texts), 16):
        queue.append(plan(dict(op="cues", cues=[
            dict(line=i + 1, sound="latch clicking", quote=texts[i], dur_s=.4)
            for i in range(first, min(first + 16, len(texts)))])))
    card = ask(desk, studio, "Listen for every latch in this chapter.", line=None)
    assert "65 sounds" in card["detail"] and card.get("token"), card
    assert sum("0.4 s" in row for row in card["details"]) == 65
    assert not studio.workflow.plans.jobs


def test_custom_cue_durations_reach_the_worker_and_undo(desk, studio, sfx, model):
    story(studio, STORY)
    queue, _ = model
    queue.extend([plan(dict(op="cues", cues=[
        dict(line=1, sound="birds chirping", quote="chirping", dur_s=.75),
        dict(line=4, sound="keys falling", quote="dropped", dur_s=.25)])), dict(kind="reply", text="Keep.")])
    saved = lambda: chapter_strip.find_companion(desk.store, studio.context["book"], 1)
    before = fingerprint(saved())
    preview = act(desk, ask(desk, studio, "Spot the sounds, vary the lengths.", line=None))
    assert preview["audio"] and fingerprint(saved()) == before
    receipt = act(desk, preview)
    project = saved()
    track, = chapter_strip.shown(project)
    assert len(track.clips) == 2
    assert [job.plan[0]["args"]["dur_s"] for job in studio.workflow.plans.jobs.values()] == [.75, .25]
    act(desk, receipt, undo=True)
    assert fingerprint(saved()) == before


@pytest.mark.parametrize("inspected", [0, 2, 6])
def test_collection_uses_actual_read_coverage_and_only_requests_unseen_rows(desk, studio, sfx, model, inspected):
    texts = [f"At gate {i} a lock snapped." for i in range(22)]
    story(studio, texts)
    queue, calls = model
    if inspected:
        queue.append(dict(kind="tool", name="excerpt", arguments=dict(first=17, count=inspected)))
    queue.append(plan(dict(op="cues", cues=[
        dict(line=18, sound="latch snapping", quote=texts[17]),
        dict(line=2, sound="heavy latch", quote=texts[1])])))
    if inspected == 2:
        queue.append(dict(kind="tool", name="skip_page", arguments={}))
    card = ask(desk, studio, "Design effects for this chapter.", line=None)
    if not inspected:
        assert not card.get("token")
    else:
        assert card.get("token") and "2 sounds" in card["detail"], card
        assert "line 2 " in card["details"][1]
        assert len(calls) == (3 if inspected == 2 else 2)
        if inspected == 2:
            assert [r["line"] for r in calls[-1][0]["reference"]["excerpt"]] == [19, 20, 21, 22]


@pytest.mark.parametrize("route", ["button", "followup", "explicit", "stale", "stage"])
def test_manual_provider_keeps_existing_cues(desk, studio, sfx, model, tmp_path, route):
    queue, log = model
    story(studio, STORY)
    plans = sfx.workflow.plans
    folder = install_plugins(tmp_path, ("test.manual", "test.sfx", [])) / "test.manual"
    manifest = folder / "plugin.toml"
    manifest.write_text(manifest.read_text().replace("Test Effects", "Local Foley")
                        .replace("[[op]]", "[[op]]\nauto = false")
                        .replace('commercial_use = "yes"', 'commercial_use = "no"'))
    worker = folder / "worker.py"
    worker.write_text(worker.read_text().replace("test.sfx@", "test.manual@"))
    plans.reload = lambda: make_registry(tmp_path)
    plans.installed = lambda: {"test.manual"}
    found = [dict(line=1, quote="chirping in the garden", sound="distant finches", dur_s=.4),
             dict(line=4, quote="dropped onto the stone step", sound="clinking keys", dur_s=.3)]
    step = dict(op="cues", cues=found)
    if route == "stage":
        step = dict(op="arrange_audio", events=[
            dict(stage="Foley", source="effect", prompt="keys falling", line=1, dur_s=.4),
            dict(stage="Next", source="synth", prompt="noise", line=2, dur_s=.2)])
    if route == "explicit":
        step["model"] = "Local Foley"
    queue.append(plan(step))
    original = ask(desk, studio, "Add effects", line=None)
    if route == "explicit":
        card = original
    else:
        assert original["modelAlternatives"][0]["name"] == "Local Foley", original
        assert not original.get("token") and not plans.jobs
        ctx = dict(studio.context, enhance="auto", playheadLine=1, line=None)
        if route == "followup":
            queue.append(plan(dict(op="retry_with_model", model="Local Foley")))
            card = ask(desk, studio, "改用 Local Foley", original, line=None)
            assert log[-1][0]["pending_preview"]["operation"] == "cues"
        else:
            def advance(name):
                return desk.client.post("/api/assistant/advance", json=dict(turn=original["turn"], context=ctx, model=name))
            assert advance("Other").status_code == 409
            if route == "stale":
                story(studio, ["The script has changed."])
                assert advance("Local Foley").status_code == 409
                assert not plans.jobs
                return
            response = advance("Local Foley")
            assert response.status_code == 200, response.text
            card = response.json()
            assert advance("Local Foley").status_code == 409
            assert len(log) == 1
        if route == "stage":
            assert original["canReviseStep"] and original["remaining"] == card["remaining"] == ["Next (1)"]
            assert "Local Foley" in card["details"][0] and "keys falling" in card["details"][0]
            assert "non-commercial" in card["warning"] and not plans.jobs
            queue.append(dict(kind="reply", text="Keep."))
            receipt = act(desk, act(desk, card))
            assert receipt.get("canAdvance")
            act(desk, receipt, undo=True)
            return
        assert card["details"][1:3] == original["details"][-2:]
    assert card["confirm"] == "Render preview" and not plans.jobs, card
    assert card["details"][0] == "Local Foley" and "non-commercial" in card["warning"]
    queue.append(dict(kind="reply", text="Keep."))
    preview = act(desk, card)
    assert preview.get("audio") and "2 sounds" in preview["detail"], preview
    assert not chapter_strip.shown(chapter_strip.find_companion(desk.store, studio.context["book"], 1))


def test_retarget_43_lines_without_rewriting_16_sounds(desk, studio, sfx, model, tmp_path):
    queue, calls = model
    texts = [f"Along pier {i} the water lapped." for i in range(1, 44)]
    story(studio, texts)
    plans = studio.workflow.plans
    folder = install_plugins(tmp_path, ("test.waves", "test.sfx", [])) / "test.waves"
    manifest = folder / "plugin.toml"
    manifest.write_text(manifest.read_text().replace("Test Effects", "Shoreline").replace("[[op]]", "[[op]]\nauto = false"))
    plans.reload = lambda: make_registry(tmp_path)
    plans.installed = lambda: {"test.waves"}
    for first, last in [(1, 17), (17, 33), (33, 44)]:
        queue.append(plan(dict(op="cues", cues=[
            dict(line=i, quote="water", sound=f"a small wave at pier {i}", dur_s=.5)
            for i in range(first, last, 3)])))
    initial = ask(desk, studio, "Score the chapter", line=None)
    assert len(calls) == 3 and "16 sounds" in initial["details"][0]
    queue.append(plan(dict(op="retry_with_model", model="Shoreline")))
    switched = ask(desk, studio, "Try Shoreline", initial, line=None)
    assert len(calls) == 4 and not plans.jobs
    assert switched["details"][1:-1] == initial["details"][2:]
    assert switched["confirm"] == "Render preview"
