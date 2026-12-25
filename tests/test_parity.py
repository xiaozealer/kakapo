"""Linux and Windows are offered the same models: what a computer is offered follows from what a build needs (its GPU),
never from the system's name or from a build still being tested there."""
from unittest import mock

import pytest

from kakapo import config, models
from kakapo.runtime import lockfiles, manifest, manifest_rules, registry, select

LINUX, WINDOWS = "linux-x86_64", "windows-x86_64"
# what is in the way of a build for Windows; anything else on Linux is on Windows too
GAPS = {"indexteam.indextts2"}  # its optional package links its downloads together, which Windows refuses an ordinary user


def offered(platform, nvidia, monkeypatch):
    """Every bundled plugin by the build picked on such a computer, with the settings a new user has."""
    for name in ("KAKAPO_PREVIEW_BUILDS", "KAKAPO_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(manifest_rules, "current_platform", lambda: platform)
    monkeypatch.setattr(manifest, "current_platform", lambda: platform)
    monkeypatch.setattr(config, "host_backends", lambda: ("cuda", "cpu") if nvidia else ("cpu",))
    reg = registry.Registry(backend="cuda", platform=platform, installed=False)
    assert not reg.problems
    return reg, {p.id: p.variant for p in reg.plugins() if p.variant and p.variant.backend != "remote"}


@pytest.mark.parametrize("nvidia", (True, False))
def test_linux_and_windows_are_offered_the_same(monkeypatch, nvidia):
    _, linux = offered(LINUX, nvidia, monkeypatch)
    _, windows = offered(WINDOWS, nvidia, monkeypatch)
    assert set(linux) - GAPS == set(windows) - GAPS
    assert {"openbmb.voxcpm2", "qwen.qwen3-asr", "kakapo.director-2b", "funasr.paraformer-zh", "dots.tts-edit"} <= set(windows)
    if not nvidia:  # no build that cannot do without the GPU, and the same build on both
        assert {k: v.name for k, v in linux.items() if k not in GAPS} == {k: v.name for k, v in windows.items()}
        assert not any(v.needs_gpu for v in (*linux.values(), *windows.values()))
        assert windows["kakapo.faster-whisper"].backend == "cpu"


CUDA = '''[plugin]
id = "me.one"
name = "One"
version = "1.0.0"
code_licence = "MIT"
[about]
en = "Speaks."
zh = "朗读。"
[licence]
weights = "MIT"
commercial_use = "yes"
outputs = "unrestricted"
hosted_service = "yes"
[[variant]]
backend = "cuda"
python = "3.13"
memory_gb = 1
%s
[[op]]
contract = "emotion/1"
labels = ["calm"]
'''


@pytest.mark.parametrize("platform", (LINUX, WINDOWS))
def test_a_build_is_left_out_for_the_gpu_it_needs_not_for_being_tested(monkeypatch, platform):
    def pick(more, nvidia):
        monkeypatch.delenv("KAKAPO_PREVIEW_BUILDS", raising=False)
        monkeypatch.setattr(manifest_rules, "current_platform", lambda: platform)
        monkeypatch.setattr(manifest, "current_platform", lambda: platform)
        monkeypatch.setattr(config, "host_backends", lambda: ("cuda", "cpu") if nvidia else ("cpu",))
        m = manifest.parse(manifest.tomllib.loads(CUDA % more))
        return m, select.local_variant(m, "cuda", platform)

    for more in ("", "preview = true"):  # its worker uses the processor when there is no GPU
        assert pick(more, True)[1] and pick(more, False)[1]
    m, got = pick("needs_gpu = true", False)
    assert got is None and pick("needs_gpu = true", True)[1]
    said = manifest.unavailable(m.name, m.variants, platform)
    assert "needs an NVIDIA GPU" in said["en"] and "NVIDIA" in said["zh"]


def test_what_cannot_run_says_which_library_is_in_the_way(monkeypatch):
    reg, windows = offered(WINDOWS, True, monkeypatch)
    for pid in ("openmoss.moss-soundeffect-2", "kakapo.mlx-audio"):
        p = reg.get(pid)
        assert pid not in windows and "MLX" in manifest.unavailable(p.name, p.manifest.variants, WINDOWS)["en"]


def test_every_named_runtime_has_packages_for_both_systems():
    for name, (_, _, lock, _) in models.env_table("cuda").items():
        text = lock.read_text(encoding="utf-8")
        here = {p: lockfiles.here(text, p, "3.13") for p in (LINUX, WINDOWS)}
        torch = next(x for x in here[WINDOWS].splitlines() if x.startswith("torch "))
        assert "download.pytorch.org/whl/cu" in torch, name  # PyPI's for Windows runs on the CPU only
        assert not any(x.startswith(("nvidia-", "triton")) for x in here[WINDOWS].splitlines()), name


@pytest.mark.parametrize("command,wants", (("models", True), ("plugins", True), ("render", False)))
def test_the_commands_that_set_models_up_have_an_ffmpeg(monkeypatch, command, wants):
    from types import SimpleNamespace

    from kakapo import cli

    asked = []
    monkeypatch.setattr(config, "ensure_ffmpeg", lambda: asked.append(True))
    monkeypatch.setattr(cli.importlib, "import_module", lambda name: SimpleNamespace(main=lambda argv: 0))
    assert command in cli.COMMANDS and cli.main([command]) == 0 and bool(asked) == wants


def test_a_lock_written_with_overrides_is_installed_as_it_is():
    """What a library pins for itself (another PyTorch) is not what its lock has: uv must not weigh the two again."""
    from types import SimpleNamespace

    from kakapo.runtime import plugins_cli, setup

    reg = registry.Registry(backend="cuda", platform=WINDOWS, installed=False)
    for pid, own in (("acestep.ace-step-1.5", True), ("stabilityai.stable-audio-3-sfx", True), ("kakapo.transformers", False)):
        p = reg.get(pid)
        v = next(x for x in p.manifest.variants if x.backend == "cuda")
        installed = setup.env_commands(SimpleNamespace(variant=v, code_folder=p.folder), "/env", tool="uv")[1]
        assert ("--no-deps" in installed) == own, pid
        assert ("--override" in plugins_cli.lock_command(p.folder, v, "x.in")) == own, pid


@pytest.mark.parametrize("windows", (True, False))
def test_the_command_line_sets_up_a_runtime_on_either_system(monkeypatch, tmp_path, windows):
    from kakapo import portable
    from kakapo.runtime import setup

    ran = []
    monkeypatch.setenv("KAKAPO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("KAKAPO_BACKEND", "cuda")
    monkeypatch.setattr(setup, "run_command", lambda cmd, **_: ran.append(cmd))
    monkeypatch.setattr(models, "uv", lambda: "uv")
    monkeypatch.setattr(config, "has_packages", lambda names: False)  # an empty install, whatever this Python has
    with mock.patch.object(portable, "WINDOWS", windows):
        models.main(["env", "voxcpm", "pipeline"])
        assert len([c for c in ran if "venv" in c]) == 2
        if windows:
            with pytest.raises(SystemExit, match="comes with the desktop app"):
                models.main(["env", "main"])
