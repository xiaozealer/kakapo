"""Scoped file commands never forward model-supplied paths to the project routes."""
import io
import subprocess
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo.project.store import LOCKED
from kakapo.studio import archive_api, projects_api
from tests.test_action_registry import actions, post
from tests.test_assistant_books import studio as studio
from tests.test_conversation import desk as desk
from tests.test_conversation import stamp
from tests.test_projects_api import HAVE_FFMPEG, wav_bytes


@pytest.fixture
def ctx(desk):
    return dict(workspace="timeline", project=desk.p.id)


@pytest.fixture
def files(desk):
    app = FastAPI()
    app.include_router(projects_api.make_router(desk.store.workspace, executor=desk.service.workflow.plans))
    app.include_router(archive_api.make_router(desk.store.workspace, store=desk.store))
    with TestClient(app) as client:
        yield client


def proposal(desk, ctx, op, status=200, **args):
    return post(desk, "preview", ctx, status, steps=[dict(op=op, **args)])


def test_scoped_project_licenses_and_actions(desk, ctx):
    before = stamp(desk)
    for op in ("list_project_actions", "list_add_clip_actions", "project_licenses"):
        result = proposal(desk, ctx, op)
        assert result["details"] and not result.get("token")
        assert str(desk.store.workspace) not in str(result)
    assert stamp(desk) == before
    for op in ("save_project_archive", "import_media", "delete_project"):
        assert op in actions(desk, ctx) and op not in actions(desk, ctx, external=True)
        assert op not in actions(desk, dict(ctx, clip="c1", direct=True))
    proposal(desk, ctx, "delete_project", 409, name="Other")
    proposal(desk, ctx, "open_project_file", 422, path="/tmp")
    proposal(desk, ctx, "save_project_archive", 422, takes="all", destination="invalid")
    proposal(desk, ctx, "import_media", 422, track="Theme", url="private")
    proposal(desk, ctx, "import_media", 409, track="Missing")
    desk.p.track("t2").extra[LOCKED] = True
    desk.store.save(desk.p)
    proposal(desk, ctx, "import_media", 409, track="Theme")
    assert "delete_project" not in actions(desk, ctx)


@pytest.mark.parametrize("takes", ["all", "chosen"])
def test_archive_then_open_as_new_project_without_writing_the_original(desk, ctx, files, takes):
    pid = desk.p.id
    before = stamp(desk)
    result = proposal(desk, ctx, "save_project_archive", takes=takes)
    args = result["commandArgs"]
    assert result["command"] == "project_handoff" and args["takes"] == takes
    url = f"/api/projects/{pid}/archive"
    params = dict(expected=args["revision"], takes=takes)
    response = files.get(url, params=params)
    assert response.status_code == 200 and zipfile.is_zipfile(io.BytesIO(response.content))
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert ".vsproj" in response.headers["content-disposition"]
    assert proposal(desk, ctx, "open_project_file")["commandArgs"] == {}
    opened = files.post("/api/projects/open-archive", files={"file": ("source.vsproj", response.content)})
    assert opened.status_code == 200 and opened.json()["id"] != pid
    assert stamp(desk) == before
    desk.store.rename(pid, "Changed")
    assert files.get(url, params=params).status_code == 409


def test_pick_media_and_confirm_delete_are_bound_to_reviewed_revision(desk, ctx, files):
    before, pid = stamp(desk), desk.p.id
    args = proposal(desk, ctx, "import_media", track="Theme", start_s=1.125)["commandArgs"]
    delete = proposal(desk, ctx, "delete_project", name=desk.p.name)["commandArgs"]
    assert stamp(desk) == before
    data = dict(expected=args["revision"], track=args["track"], start_s=args["start"])
    url = f"/api/projects/{pid}"
    file = {"file": ("field.wav", wav_bytes(1))}
    response = files.post(url + "/import", files=file, data=data)
    assert response.status_code == 200, response.text
    clip = response.json()["clip"]
    assert clip["track"] == "t2" and clip["start_s"] == 1.125
    saved = stamp(desk)
    assert files.post(url + "/import", files=file, data=data).status_code == 409
    assert files.delete(url, params={"expected": delete["revision"]}).status_code == 409
    assert stamp(desk) == saved
    fresh = proposal(desk, ctx, "delete_project", name=desk.p.name)["commandArgs"]
    assert files.delete(url, params={"expected": fresh["revision"]}).status_code == 200
    assert not desk.store.exists(pid)


def test_registered_project_and_plugin_actions_appear_without_clip_only_actions(desk, ctx):
    from kakapo.studio.conversation.planning import Args

    @desk.service.actions.action("measure_mix", Args, description="Measure the mix", group="analysis", scope="project")
    @desk.service.actions.action("layer_jingle", Args, description="Add a local jingle", group="plugins", scope="project")
    @desk.service.actions.action("clip_match", Args, description="Match a clip", group="plugins", scope="clip")
    def staged(chat, steps):
        raise AssertionError("Discovery cannot prepare a registered action")

    before = stamp(desk)
    selected = dict(ctx, clip="c1")
    project = proposal(desk, selected, "list_project_actions")
    layers = proposal(desk, selected, "list_add_clip_actions")
    assert "measure_mix" in str(project["details"]) and "measure_mix" not in str(layers["details"])
    assert "layer_jingle" in str(layers["details"]) and "import_media" in str(layers["details"])
    assert "clip_match" not in str(project["details"] + layers["details"])
    assert stamp(desk) == before


def test_import_rejects_a_replacement_even_after_decoding_begins(desk, ctx, files, monkeypatch):
    from kakapo.project import media

    args = proposal(desk, ctx, "import_media", start_s=2)["commandArgs"]
    decode = media._store_streams

    def concurrent(*values, **kwargs):
        result = decode(*values, **kwargs)
        desk.store.rename(desk.p.id, "Changed while decoding")
        return result

    monkeypatch.setattr(media, "_store_streams", concurrent)
    response = files.post(f"/api/projects/{desk.p.id}/import", files={"file": ("test.wav", wav_bytes(1))},
                          data=dict(expected=args["revision"], start_s=2))
    assert response.status_code == 409
    project = desk.store.load(desk.p.id)
    assert project.name == "Changed while decoding" and project.clips == desk.p.clips


def test_reject_outdated_approval_before_decoding_or_caching_media(desk, ctx, files, monkeypatch):
    from kakapo.project import media

    args = proposal(desk, ctx, "import_media")["commandArgs"]
    desk.store.rename(desk.p.id, "Edited after preview")
    monkeypatch.setattr(media, "_store_streams", lambda *args: pytest.fail("Stale approval must not decode media"))
    result = files.post(f"/api/projects/{desk.p.id}/import", files={"file": ("test.wav", wav_bytes(1))},
                        data=dict(expected=args["revision"]))
    assert result.status_code == 409


@pytest.mark.skipif(not HAVE_FFMPEG, reason="FFmpeg required")
def test_video_import_never_replaces_a_reference_or_discards_requested_timing(desk, ctx, files, tmp_path):
    video = tmp_path / "sample.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=10:duration=1",
                    "-c:v", "mpeg4", str(video)], check=True)
    upload = {"file": ("sample.mp4", video.read_bytes())}

    def place(**fields):
        args = proposal(desk, ctx, "import_media", **fields)["commandArgs"]
        return files.post(f"/api/projects/{desk.p.id}/import", files=upload,
                          data=dict(expected=args["revision"], **fields))

    before = stamp(desk)
    assert place(start_s=1).status_code == 409
    assert stamp(desk) == before
    first = place(start_s=0)
    assert first.status_code == 200 and first.json()["reference"]["name"] == "sample.mp4"
    saved = stamp(desk)
    assert saved != before and place().status_code == 409
    assert saved == stamp(desk)


@pytest.mark.parametrize("short,long_name,message", [
    ("Radio", "Radio Cut", "Delete project ‘Radio Cut’, leave Radio untouched."),
    ("雾", "雾中灯", "只删除雾中灯，保留雾。"),
])
def test_project_deletion_names_the_exact_project_and_needs_the_native_confirmation(desk, ctx, short, long_name, message):
    desk.store.rename(desk.p.id, short)
    other = desk.store.create(long_name)
    selected = dict(ctx, project=other.id)
    approval = post(desk, "preview", selected, message=message, steps=[dict(op="delete_project", name=long_name)])
    assert approval["command"] == "project_handoff" and not approval.get("token")
    assert desk.store.exists(other.id) and desk.store.exists(desk.p.id)
    assert proposal(desk, ctx, "delete_project", name=short)["command"] == "project_handoff"


def test_project_names_must_resolve_exactly_and_unambiguously(desk, ctx):
    desk.store.rename(desk.p.id, "Harbor")
    other = desk.store.create("Harbor Lights")
    card = post(desk, "preview", ctx, message="Open Harbor Lights, leave Harbor alone",
                steps=[dict(op="open_project", name="Harbor Lights")])
    assert card["detail"] == other.name and card.get("token")
    # Deletion acts on the open project by identity; another project with the same name is untouched.
    twin = desk.store.create("Harbor")
    card = proposal(desk, ctx, "delete_project", name="Harbor")
    assert card["command"] == "project_handoff" and not card.get("token")
    assert desk.store.exists(twin.id) and desk.store.exists(desk.p.id)


def test_named_import_track_resolves_to_the_exact_track(desk, ctx):
    _, track = desk.store.add_track(desk.p.id, "Theme Reprise", "music")
    message = "Place the audio on Theme Reprise, leave Theme alone."
    result = post(desk, "preview", ctx, message=message, steps=[dict(op="import_media", track="Theme Reprise")])
    assert result["commandArgs"]["track"] == track.id
