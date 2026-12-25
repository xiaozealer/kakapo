"""Choosing a narrator (kakapo/narrators.py): the options, their order, the terminal and the installer. Nothing is
downloaded: set-up is a stand-in wherever a choice reaches it."""
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

from kakapo import config, memory, models, narrators
from kakapo.runtime import registry, remote_config, setup

ROOT = Path(__file__).resolve().parents[1]
DRAMA, VOX, COSY = "fishaudio.drama3", "openbmb.voxcpm2", "funaudiollm.cosyvoice3"
MAC = {"where": "mac", "name": "", "total_gb": 48.0, "room_gb": 33.6}
GPU = {"where": "gpu", "name": "Test GPU", "total_gb": 32.0, "room_gb": 31.0}


@pytest.fixture
def here(tmp_path, monkeypatch):
    """here(backend, room, ready=...) -> the bundled registry of that computer, in an empty workspace."""
    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path))
    for name in ("KAKAPO_SPEECH", "LC_ALL", "LC_MESSAGES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    real = setup.state

    def make(backend="mlx", room=None, ready=()):
        monkeypatch.setenv("KAKAPO_BACKEND", backend)
        monkeypatch.setattr(models, "llm_room", lambda: dict(room or (MAC if backend == "mlx" else GPU)))
        monkeypatch.setattr(setup, "state", lambda p, *a, **k: {**real(p, *a, **k), **({"ready": True} if p.id in ready else {})})
        return registry.load(backend=backend, platform="darwin-arm64" if backend == "mlx" else "linux-x86_64", installed=False)
    return make


def answers(*said):
    """A terminal that types these, then is gone. `asked` holds the questions."""
    left, asked = list(said), []

    def answer(question):
        asked.append(question)
        return left.pop(0) if left else None
    answer.asked = asked
    return answer


def pick(rows, plugin):
    return str(1 + [r["plugin"] for r in narrators.ranked(rows)].index(plugin))


def test_only_what_runs_here_is_offered(here, tmp_path):
    mac = {r["plugin"]: r for r in narrators.options(here("mlx"), tmp_path)}
    assert {DRAMA, VOX, COSY} <= set(mac)  # a narrator outside the catalogue is one too
    assert all(r["way"] == "download" and r["download_mb"] > 0 and r["memory_gb"] and r["licence"]["name"] for r in mac.values())
    gpu = {r["plugin"]: r for r in narrators.options(here("cuda"), tmp_path)}
    assert COSY not in gpu  # it has no build for NVIDIA
    server = gpu[DRAMA]
    assert (server["way"], server["download_mb"], server["memory_gb"], server["fit"]) == ("server", 0, None, None)  # its client's 0.1 GB says nothing


@pytest.mark.parametrize("platform, backend", [("windows-x86_64", "cuda"), ("windows-x86_64", "cpu"), ("linux-x86_64", "cpu")])
def test_a_computer_the_large_narrators_have_no_build_for_is_offered_a_small_one(tmp_path, monkeypatch, platform, backend):
    from kakapo.runtime import manifest_rules

    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("KAKAPO_BACKEND", backend)
    monkeypatch.setattr(manifest_rules, "current_platform", lambda: platform)
    offered = {}
    for preview in ("0", "", "1"):
        monkeypatch.setenv("KAKAPO_PREVIEW_BUILDS", preview)
        reg = registry.load(backend=backend, platform=platform, installed=False)
        assert not reg.problems
        offered[preview] = [r["plugin"] for r in narrators.ranked(narrators.options(reg, tmp_path, room=16.0))]
        audio = reg.get("kakapo.audio-cpp")  # its own builds here are previews: other models of it stay hidden
        assert (audio.variant is not None) == (preview != "0")
    large = [VOX, "fishaudio.drama3"] if platform.startswith("windows") and backend == "cuda" else []  # still being tested there: after the tested one
    assert offered == {"0": ["hexgrad.kokoro-82m"], "": ["hexgrad.kokoro-82m", *large], "1": ["hexgrad.kokoro-82m", *large]}


def test_a_linux_computer_with_a_gpu_uses_the_small_narrators_tested_build(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "host_backends", lambda: ("cuda", "cpu"))
    names = {}
    for preview in ("0", "", "1"):
        monkeypatch.setenv("KAKAPO_PREVIEW_BUILDS", preview)
        reg = registry.load(backend="cuda", platform="linux-x86_64", installed=False)
        names[preview] = reg.get("hexgrad.kokoro-82m").variant.name
        assert VOX in {r["plugin"] for r in narrators.options(reg, tmp_path, room=23.0)}
    assert names == {"0": "cpu", "": "cpu", "1": "vulkan"}  # a tested build before a faster one that is not


def test_a_model_that_cannot_be_set_up_is_left_out(here, tmp_path, monkeypatch):
    reg, known = here("mlx"), setup.state
    monkeypatch.setattr(setup, "state", lambda p, *a, **k: {**known(p, *a, **k), "environment": {"ready": False, "makes": p.id != VOX}})
    assert VOX not in {r["plugin"] for r in narrators.options(reg, tmp_path)}


@pytest.mark.parametrize("room, order", [(33.6, [COSY, VOX, DRAMA]), (7.0, [COSY, VOX, DRAMA]), (3.0, [COSY, VOX, DRAMA])])
def test_lighter_choices_come_first_and_oversized_ones_later(here, tmp_path, room, order):
    rows = narrators.options(here("mlx", {**MAC, "room_gb": room}), tmp_path)
    shown = [r["plugin"] for r in narrators.ranked(rows)]
    assert [p for p in shown if p in order] == order
    if room == 7.0:
        assert [r["fit"] for r in narrators.ranked(rows) if r["plugin"] in order] == ["fits", "tight", "too_large"]


def test_a_limited_computer_shows_each_fit_in_words_and_in_order(here, tmp_path):
    room = {**MAC, "total_gb": 10.0, "room_gb": 7.0}
    reg, state = here("mlx", room), narrators.options
    rows = [r for r in state(reg, tmp_path) if r["plugin"] in (DRAMA, VOX, COSY)]
    server = {**next(r for r in state(here("cuda"), tmp_path) if r["plugin"] == DRAMA), "name": "Server"}
    unknown = {**rows[1], "name": "Unknown", "memory_gb": None, "fit": None, "fit_label": memory.FIT_LABELS[None]}
    shown = narrators.ranked([server, unknown, *rows])
    assert [(r["name"], r["fit_label"]["en"]) for r in shown] == [
        ("CosyVoice3 0.5B", "Should fit"), ("VoxCPM2", "Tight on memory"), ("Unknown", "Memory unknown"),
        ("Fish Audio Drama 3", "Exceeds memory budget"), ("Server", "Depends on server")]
    text = narrators.listing(shown, room)
    places = [text.index(f"[{r['fit_label']['en']}]") for r in shown]
    assert places == sorted(places)
    with mock.patch.dict(os.environ, LANG="zh_CN.UTF-8"):
        zh = narrators.listing(shown, room)
    assert all(f"[{r['fit_label']['zh']}]" in zh and r["fit_label"]["en"] not in zh for r in shown)


def test_a_computer_whose_memory_cannot_be_read_says_unknown(here, tmp_path):
    rows = narrators.options(here("mlx", {**MAC, "total_gb": 0.0, "room_gb": 0.0}), tmp_path)
    assert {r["fit_label"]["en"] for r in rows} == {"Memory unknown"}


def test_a_server_still_to_set_up_is_last_and_a_ready_model_first(here, tmp_path):
    assert narrators.ranked(narrators.options(here("cuda", {**GPU, "room_gb": 2.0}), tmp_path))[-1]["plugin"] == DRAMA  # after an oversized one
    assert narrators.ranked(narrators.options(here("cuda", ready=(DRAMA,)), tmp_path))[0]["plugin"] == DRAMA
    assert narrators.ranked(narrators.options(here("mlx", ready=(DRAMA,)), tmp_path))[0]["plugin"] == DRAMA


def test_the_order_shown_does_not_change_the_narrator_at_startup(here, tmp_path):
    reg = here("mlx", ready=(DRAMA, VOX, COSY))
    rows = narrators.options(reg, tmp_path)
    assert narrators.ranked(rows)[0]["plugin"] == COSY
    with mock.patch.object(registry, "load", lambda *a, **k: reg):
        assert narrators.in_use(rows)["speech"] == config.speech_model() == "drama3"  # [catalogue] order, as before
    assert narrators.in_use(rows, "voxcpm2")["plugin"] == VOX
    server = narrators.options(here("cuda", ready=(DRAMA,)), tmp_path)
    assert narrators.in_use(server) is None and narrators.in_use(server, "drama3")["plugin"] == DRAMA


def test_the_list_says_what_is_known_and_what_is_not(here, tmp_path):
    rows = narrators.ranked(narrators.options(here("cuda"), tmp_path))
    text = narrators.listing(rows, GPU)
    assert "Test GPU: 32 GB of graphics memory, about 31 GB for models." in text
    assert "measured on a test computer" in text and "plus its runtime packages" in text
    assert "Kakapo downloads nothing" in text
    assert "an estimate, not measured" in narrators.listing(narrators.options(here("mlx"), tmp_path), MAC)
    with mock.patch.dict(os.environ, LANG="zh_CN.UTF-8"):
        zh = narrators.listing(rows, GPU)
    assert "本地服务" in zh and "许可" in zh and "Licence" not in zh


def test_enter_no_terminal_and_a_refused_licence_download_nothing(here, tmp_path, capsys):
    reg, set_up = here("mlx"), mock.Mock()
    rows = narrators.options(reg, tmp_path)
    for said in ((), ("",), ("99", "x", ""), (pick(rows, VOX), "no", ""), (pick(rows, VOX), ""), (pick(rows, VOX),)):
        assert narrators.choose(reg, tmp_path, answer=answers(*said), set_up=set_up) is None
    set_up.assert_not_called()
    assert narrators.saved(tmp_path) is None
    assert "Nothing was downloaded" in capsys.readouterr().out


@pytest.mark.parametrize("plugin, speech", [(VOX, "voxcpm2"), (COSY, COSY)])
def test_the_chosen_model_and_no_other_is_set_up_and_kept(here, tmp_path, plugin, speech):
    reg, set_up = here("mlx"), mock.Mock()
    ask = answers(pick(narrators.options(reg, tmp_path), plugin), "yes")
    assert narrators.choose(reg, tmp_path, answer=ask, set_up=set_up) == speech
    assert [c.args[0].id for c in set_up.call_args_list] == [plugin]
    assert "licence" in ask.asked[-1] and narrators.saved(tmp_path) == speech


def test_a_failed_set_up_is_not_saved(here, tmp_path):
    reg = here("mlx")
    ask = answers(pick(narrators.options(reg, tmp_path), VOX), "y")
    with pytest.raises(SystemExit, match="VoxCPM2 failed"):
        narrators.choose(reg, tmp_path, answer=ask, set_up=mock.Mock(side_effect=setup.SetupError("no space left")))
    assert narrators.saved(tmp_path) is None


def test_an_earlier_choice_is_kept(here, tmp_path, capsys):
    narrators.remember(tmp_path, "voxcpm2")
    ask = answers("1", "yes")
    reg = here("mlx", ready=(DRAMA, VOX))
    assert narrators.choose(reg, tmp_path, if_needed=True, answer=ask) is None
    assert ask.asked == [] and "VoxCPM2" in capsys.readouterr().out and narrators.saved(tmp_path) == "voxcpm2"
    assert narrators.remember(tmp_path, "drama3", replace=False) is False and narrators.saved(tmp_path) == "voxcpm2"
    # asked for, a model that is ready is used without a licence question or a set-up
    set_up = mock.Mock()
    assert narrators.choose(reg, tmp_path, answer=answers(pick(narrators.options(reg, tmp_path), DRAMA)), set_up=set_up) == "drama3"
    set_up.assert_not_called()


def test_a_connected_server_nobody_chose_does_not_end_the_question(here, tmp_path):
    ask = answers("")
    narrators.choose(here("cuda", ready=(DRAMA,)), tmp_path, if_needed=True, answer=ask)
    assert len(ask.asked) == 1


def test_a_stopped_server_is_checked_before_the_choice_is_saved(here, tmp_path, capsys):
    remote_config.set_local(tmp_path, DRAMA, 8011)
    narrators.remember(tmp_path, "voxcpm2")
    reg = here("cuda", ready=(DRAMA,))
    n = pick(narrators.options(reg, tmp_path), DRAMA)
    with mock.patch.object(remote_config, "check_local", side_effect=remote_config.RemoteConfigError("Start the local server on port 8011.")) as check:
        assert narrators.choose(reg, tmp_path, answer=answers(n, "")) is None
    check.assert_called_once_with(8011)
    out = capsys.readouterr().out
    assert "Start the local server on port 8011." in out and "Your narrator was not changed." in out
    assert narrators.saved(tmp_path) == "voxcpm2"
    with mock.patch.object(remote_config, "check_local"):
        assert narrators.choose(reg, tmp_path, answer=answers(n)) == "drama3"


def test_a_server_to_set_up_explains_itself_and_downloads_nothing(here, tmp_path, capsys):
    reg, set_up = here("cuda"), mock.Mock()
    n = pick(narrators.options(reg, tmp_path), DRAMA)
    assert narrators.choose(reg, tmp_path, answer=answers(n, ""), set_up=set_up) is None
    set_up.assert_not_called()
    assert "Connect local server" in capsys.readouterr().out


def test_models_named_for_an_unattended_install(here, tmp_path):
    reg = here("mlx")
    with mock.patch.object(registry, "load", lambda *a, **k: reg), mock.patch.object(config, "enter_workspace"), \
            mock.patch.object(setup, "set_up") as set_up:
        models.main(["install", "--narrate", COSY, "drama3"])
        assert [c.args[0].id for c in set_up.call_args_list] == [COSY, DRAMA]
        assert narrators.saved(tmp_path) == COSY  # the first named, not the first in the catalogue
        models.main(["install", "--narrate", "voxcpm2"])
        assert narrators.saved(tmp_path) == COSY  # an earlier choice stays
        (tmp_path / "studio/custom/settings.json").unlink()
        models.main(["install", "voxcpm2"])
        assert narrators.saved(tmp_path) is None  # only a set-up asked to


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="needs bash")
@pytest.mark.parametrize("value, command, folder", [
    ("voxcpm2 " + COSY, "models install --narrate voxcpm2 " + COSY, None),
    ("none", None, None),
    (None, "models choose --if-needed", None),
    ("/disk/kakapo models", "models choose --if-needed", "/disk/kakapo models")])
def test_the_installer_never_uses_a_model_list_as_a_folder(tmp_path, value, command, folder):
    """scripts/install.sh with stand-ins for uv, Python and kakapo that log what they were given."""
    app, tools, log = tmp_path / "app", tmp_path / "bin", tmp_path / "log.txt"
    (app / "scripts").mkdir(parents=True)
    (app / ".venv/bin").mkdir(parents=True)
    tools.mkdir()
    shutil.copy(ROOT / "scripts/install.sh", app / "scripts")
    (app / "pyproject.toml").write_text('name = "kakapo"\n')
    (app / ".python-version").write_text("3.13\n")
    note = f'echo "$(basename "$0")|${{KAKAPO_MODELS-unset}}|$*" >> "{log}"\n'
    for path, body in ((tools / "uv", note), (app / ".venv/bin/python", note), (app / ".venv/bin/kakapo", note),
                       (tools / "uname", '[ "$1" = -m ] && echo x86_64 || echo Linux\n'), (tools / "cc", ""),
                       (tools / "nvidia-smi", "echo 'Test GPU, 24576 MiB, 580.1'\n")):
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
    env = {"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(tmp_path), "KAKAPO_APP": "none", **({} if value is None else {"KAKAPO_MODELS": value})}
    shell = "/bin/bash" if Path("/bin/bash").exists() else "bash"
    r = subprocess.run([shell, str(app / "scripts/install.sh")], env=env, capture_output=True, text=True, timeout=60,
                       stdin=subprocess.DEVNULL, start_new_session=True)
    assert r.returncode == 0, r.stdout + r.stderr
    calls = [line.split("|", 2) for line in log.read_text().splitlines()]
    assert len(calls) >= 4 and {c[1] for c in calls} == {folder or "unset"}
    assert [c[2] for c in calls if c[0] == "kakapo"] == ([command] if command else [])
    assert "kakapo models choose" in r.stdout  # nothing is set up in this stand-in: how to choose later
