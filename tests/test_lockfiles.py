"""One lock file for several systems (runtime/lockfiles.py), and the bundled runtimes' shared locks."""
import re
from types import SimpleNamespace
from unittest import mock

import pytest
from packaging.markers import Marker

from kakapo.runtime import lockfiles, manifest_rules, setup
from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg

LINUX, WINDOWS, MAC = "linux-x86_64", "windows-x86_64", "darwin-arm64"
SHARED = """# a comment
numpy==2.4.6 ; (platform_machine == 'x86_64' and sys_platform == 'linux') or sys_platform == 'win32' \\
    --hash=sha256:aa
    # via -r all.in
msvc-runtime==14.5 ; sys_platform == 'win32' \\
    --hash=sha256:bb
torch==2.15.0 ; platform_machine == 'x86_64' and sys_platform == 'linux' \\
    --hash=sha256:cc
torch @ https://example.org/torch-win_amd64.whl ; sys_platform == 'win32' \\
    --hash=sha256:dd
"""


def names(text):
    return [line.split(" \\")[0] for line in text.splitlines() if line and line[0].isalpha()]


def test_each_system_gets_its_own_lines_without_the_markers():
    assert names(lockfiles.here(SHARED, LINUX, "3.13")) == ["numpy==2.4.6", "torch==2.15.0"]
    windows = lockfiles.here(SHARED, WINDOWS, "3.13")
    assert names(windows) == ["numpy==2.4.6", "msvc-runtime==14.5", "torch @ https://example.org/torch-win_amd64.whl"]
    assert "sha256:cc" not in windows and "sha256:dd" in windows  # a hash goes with its package
    assert lockfiles.here(windows, WINDOWS, "3.13") == windows     # a lock for one system is left as it is


def test_a_marker_is_written_only_where_the_systems_differ():
    short = lockfiles.tidy(SHARED, (LINUX, WINDOWS), "3.13")
    assert names(short) == ["numpy==2.4.6", "msvc-runtime==14.5 ; sys_platform == 'win32'", "torch==2.15.0 ; sys_platform == 'linux'",
                            "torch @ https://example.org/torch-win_amd64.whl ; sys_platform == 'win32'"]
    for system in (LINUX, WINDOWS):
        assert lockfiles.here(short, system, "3.13") == lockfiles.here(SHARED, system, "3.13")
    both = lockfiles.tidy(SHARED, (LINUX, "linux-aarch64", WINDOWS), "3.13")
    assert "platform_machine == 'x86_64'" in both  # one of Linux's two chips: only uv's own words say that


def test_a_shared_lock_makes_the_same_environment_as_one_for_this_system_alone(tmp_path):
    def key(text, here):
        (tmp_path / "lock.txt").write_text(text)
        plugin = SimpleNamespace(code_folder=tmp_path, variant=SimpleNamespace(lock="lock.txt", python="3.13", no_deps=()))
        setup._lock_key.cache_clear()
        with mock.patch.object(manifest_rules, "current_platform", return_value=here):
            return setup.lock_key(plugin)

    alone = lockfiles.here(SHARED, LINUX, "3.13")
    assert key(SHARED, LINUX) == key(alone, LINUX) != key(SHARED, WINDOWS)
    setup._lock_key.cache_clear()


def test_no_shared_lock_asks_windows_for_its_processor():
    """Windows on ARM runs the x86-64 packages, but its Python tells the chip's own name: a marker with AMD64 would leave
    every package out there."""
    seen = 0
    for path in rg.BUNDLED.glob("*/plugin.toml"):
        for v in mf.load(path).variants:
            if WINDOWS not in v.platforms or not v.lock:
                continue
            text = (path.parent / v.lock).read_text(encoding="utf-8")
            markers = [line.partition(" ; ")[2].rstrip(" \\") for line in text.splitlines() if line[:1].isalpha() and " ; " in line]
            env = {"sys_platform": "win32", "platform_system": "Windows", "os_name": "nt", "python_full_version": "3.13.1", "python_version": "3.13"}
            x86, arm = ([Marker(m).evaluate(env | {"platform_machine": chip}) for m in markers] for chip in ("AMD64", "ARM64"))
            assert x86 == arm and any(arm), path
            seen += 1
    assert seen >= 8


def test_a_shared_lock_keeps_every_systems_pytorch_at_one_version():
    for name in ("cuda", "cpu"):
        text = (rg.BUNDLED / "kakapo.transformers" / "locks" / f"{name}.txt").read_text(encoding="utf-8")
        systems = (LINUX, WINDOWS) if name == "cuda" else (LINUX, WINDOWS, MAC)
        found = {re.search(r"(?m)^torch(?:==| @ \S+/torch-)([\d.]+)", lockfiles.here(text, x, "3.13"))[1] for x in systems}
        assert len(found) == 1, (name, found)


def test_files_and_previews_follow_the_platform():
    manifest = mf.load(rg.BUNDLED / "kakapo.audio-cpp", platform=WINDOWS)
    program = next(v for v in manifest.variants if v.name == "vulkan").weights[0]
    assert [f.platforms for f in program.files] == [(WINDOWS,)] and program.size_mb == program.files[0].size_mb
    cuda = next(v for v in mf.load(rg.BUNDLED / "kakapo.transformers").variants if v.name == "cuda")
    assert cuda.previewed(WINDOWS) and not cuda.previewed(LINUX) and cuda.released().platforms == (LINUX,)


@pytest.mark.parametrize("change, said", [('preview = ["darwin-arm64"]', "some of the variant's own platforms"),
                                          ("preview = []", "some of the variant's own platforms")])
def test_a_preview_names_the_variants_own_platforms(change, said):
    data = mf.tomllib.loads((rg.BUNDLED / "kakapo.faster-whisper" / "plugin.toml").read_text(encoding="utf-8"))
    data["variant"][0] |= mf.tomllib.loads(change)
    with pytest.raises(manifest_rules.ManifestError, match=said):
        mf.parse(data)
