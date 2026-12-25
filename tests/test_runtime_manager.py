"""The runtime manager on stand-ins, in disposable folders: no network, no real installs, no real models or settings.

uv is a stand-in that writes what the real one would (a compiled lock, an environment with bin/python); the probe and
the inference check are stand-ins that answer as an environment and a model would."""
import json
import subprocess
import sys
import threading
import time
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import SimpleNamespace

import pytest

from kakapo import llm_builtin
from kakapo.runtime import chat_runtimes, runtime_sources
from kakapo.runtime import runtime_manager as rm

DIGEST = "a" * 64
COMMIT = "c" * 40
QWEN = {"model_type": "qwen3", "hidden_size": 8}
NEW = {"model_type": "brand_new", "hidden_size": 8}


@pytest.fixture
def ws(tmp_path, monkeypatch):
    """A disposable workspace and runtimes folder, on an Apple-silicon platform, with Studio's MLX-LM at 0.30.0."""
    monkeypatch.setenv("KAKAPO_RUNTIMES", str(tmp_path / "runtimes"))
    monkeypatch.setattr(rm.config, "workspace", lambda: tmp_path / "ws")
    from kakapo.runtime import manifest_rules

    monkeypatch.setattr(manifest_rules, "current_platform", lambda: "darwin-arm64")
    monkeypatch.setattr(rm, "app_version", lambda runtime: "0.30.0" if runtime == "mlx-lm" else None)
    # Simulate the legacy library's capabilities even when Studio has no MLX-LM installed.
    native(monkeypatch, ["qwen3"])
    monkeypatch.setattr(rm, "_uv", lambda: "/test/uv")
    monkeypatch.setattr(rm, "host_backends", lambda: ("mlx", "cpu"))
    # Plugin runtimes' worker integration (runtime_plugins) is tested on its own: here, no plugin models by default.
    from kakapo.runtime import runtime_plugins

    monkeypatch.setattr(runtime_plugins, "models", lambda runtime: [])
    monkeypatch.setattr(runtime_plugins, "validate", lambda *a: pytest.fail("a plugin worker was started unasked"))
    monkeypatch.setattr(runtime_plugins, "in_use", lambda env: False)
    (tmp_path / "ws").mkdir()
    return tmp_path


class FakeUV:
    """Answers uv's three commands. `lock` is what compile resolves to; `fail`/`stop_at` make a command fail or stop."""

    def __init__(self, lock="", fail=None, stop_at=None):
        self.lock, self.fail, self.stop_at, self.calls, self.stop = lock, fail, stop_at, [], threading.Event()

    def __call__(self, cmd, stopped, say):
        self.calls.append(cmd)
        verb = "compile" if "compile" in cmd else "venv" if "venv" in cmd else "install"
        say(f"uv {verb}")
        assert "--no-config" in cmd or verb == "venv"
        if verb != "venv":
            assert cmd[cmd.index("--default-index") + 1] == runtime_sources.PYPI_INDEX
        if verb == self.stop_at:
            self.stop.set()
            raise rm.Stopped()
        if verb == self.fail:
            raise RuntimeError("error: network unreachable")
        if verb == "compile":
            Path(cmd[cmd.index("-o") + 1]).write_text(self.lock)
        elif verb == "venv":
            root = Path(cmd[-1])
            (root / "bin").mkdir(parents=True)
            (root / "bin/python").write_text("")
        else:
            self.installed = Path(cmd[-1]).read_text()


class FakeSources:
    def __init__(self, offline=False):
        self.offline, self.asked = offline, []

    def _net(self, what):
        self.asked.append(what)
        if self.offline:
            raise runtime_sources.SourceError("Cannot reach the runtime source. Installed versions keep working offline.")

    def releases(self, package, limit=6):
        self._net(("releases", package))
        return [{"version": "0.31.0", "uploaded": "2026-12-01", "sha256": [DIGEST]},
                {"version": "0.30.1", "uploaded": "2026-11-01", "sha256": ["b" * 64]}][:limit]

    def release(self, package, version):
        for item in self.releases(package):
            if item["version"] == version:
                return item
        raise runtime_sources.SourceError("not a release")

    def commits(self, repo, limit=8):
        self._net(("commits", repo))
        return [{"commit": COMMIT, "date": "2026-12-18", "title": "Add brand_new"}]

    def commit(self, repo, sha):
        self._net(("commit", repo, sha))
        if sha != COMMIT:
            raise runtime_sources.SourceError("This commit is not in the runtime's repository.")
        return {"commit": sha, "date": "2026-12-18", "title": "Add brand_new"}

    def defines(self, repo, path, refs):
        self._net(("defines", repo, path))
        return "brand_new" in path


def probe_for(version=None, commit=None, supports=("qwen3",), fail=None):
    """An environment that reports `version`/`commit` and loads the listed model types."""
    seen = []

    def probe(python, request):
        seen.append((Path(python), request))
        if fail:
            return {"error": fail}
        models = {k: {"architecture": c.get("model_type") in supports, "quantization": None, "reason": ""}
                  for k, c in request.get("configs", {}).items()}
        return {"version": version, "commit": commit, "python": "3.13.0", "imports": {n: True for n in request.get("requires", [])},
                "packages": [["mlx", "0.33.0"], [request["package"], version or "git"]], "models": models}

    probe.seen = seen
    return probe


def model(tmp_path, name, cfg, roles=(), runtime="mlx-lm"):
    folder = tmp_path / "ws" / "models" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.json").write_text(json.dumps(cfg))
    return {"folder": str(folder), "label": name, "config": cfg, "runtime": runtime, "roles": list(roles)}


def latest_lock(version="0.31.0", digest=DIGEST, package="mlx-lm"):
    return (f"{package}=={version} \\\n    --hash=sha256:{digest}\n    # via -r in.txt\n"
            f"mlx==0.33.0 ; sys_platform == 'darwin' \\\n    --hash=sha256:{'d' * 64}\nxgrammar==0.2.9 \\\n"
            f"    --hash=sha256:{'e' * 64}\n")


def manager(uv, probe, models=(), smoke=None, sources=None, changes=None, listener=None, hear=None, reviewer=None):
    calls = [] if changes is None else changes
    return rm.Manager(run=uv, sources=sources or FakeSources(), probe=probe, models=lambda: list(models),
                      smoke=smoke or (lambda r, p, f, s: {"inference": "passed", "tools": "passed", "model": Path(f).name}),
                      on_change=calls.append, listener=listener or (lambda: None),
                      hear=hear or (lambda *a: pytest.fail("listening was checked unasked")),
                      reviewer=reviewer or (lambda: None))


# ---------------------------------------------------------------------------------------------------- source policy

def test_bundled_stable_locks_pass_the_source_policy():
    for runtime, spec in rm.CATALOG.items():
        for item in spec.get("stable", ()):
            entries = rm.parse_lock((rm.LOCKS / item["lock"]).read_text())
            assert rm.norm(spec["package"]) in entries
    assert rm.stable_versions("mlx-lm")[0]["label"].startswith("git-")  # a full commit of ml-explore/mlx-lm
    assert {s["uses"] for s in rm.CATALOG.values()} == {"chat", "plugins"}


@pytest.mark.parametrize("line", [
    "mlx-lm @ https://example.com/mlx_lm-1.0-py3-none-any.whl",
    "mlx-lm @ git+https://github.com/someone/mlx-lm.git@" + COMMIT,        # not the runtime's own repository
    "mlx-lm @ git+https://github.com/ml-explore/mlx-lm.git@main",           # a branch is not an immutable revision
    "mlx-lm @ git+https://github.com/ml-explore/mlx-lm.git@" + COMMIT[:12],  # nor is a short id
    "numpy @ git+https://github.com/ml-explore/mlx-lm.git@" + COMMIT,      # another package from that repository
    "--index-url https://evil.example/simple", "--extra-index-url https://evil.example/simple",
    "-e ./local", "-r other.txt", "./wheels/mlx_lm.whl", "mlx-lm>=0.31", "mlx-lm", "file:///tmp/x",
])
def test_lock_policy_rejects_anything_but_exact_releases_and_allowlisted_commits(line):
    with pytest.raises(rm.LockRejected):
        rm.parse_lock(f"numpy==2.0.0\n{line}\n")


def test_lock_policy_keeps_hashes_markers_and_commits():
    entries = rm.parse_lock(latest_lock() + f"mlx-vlm @ git+https://github.com/Blaizzy/mlx-vlm.git@{COMMIT}\n")
    assert entries["mlx-lm"] == {"version": "0.31.0", "hashes": [DIGEST]}
    assert entries["mlx-vlm"]["commit"] == COMMIT and entries["mlx"]["hashes"] == ["d" * 64]
    with pytest.raises(rm.LockRejected):
        rm.parse_lock("numpy==1\nnumpy==2\n")
    with pytest.raises(rm.LockRejected):
        rm.parse_lock(f"--hash=sha256:{DIGEST}\n")


def test_sources_reach_only_pypi_and_github(monkeypatch):
    for url in ("http://pypi.org/pypi/mlx-lm/json", "https://evil.example/pypi/mlx-lm/json",
                "https://files.pythonhosted.org/x", "https://github.com/ml-explore/mlx-lm"):
        with pytest.raises(runtime_sources.SourceError):
            runtime_sources._get(url)
    answers = {"https://pypi.org/pypi/mlx-lm/json": {"releases": {
        "0.31.0": [{"digests": {"sha256": DIGEST}, "upload_time_iso_8601": "2026-12-01"}],
        "0.32.0rc1": [{"digests": {"sha256": DIGEST}}],                       # pre-release: never offered as Latest
        "0.30.9": [{"digests": {"sha256": DIGEST}, "yanked": True}],          # yanked
        "0.30.8": [],                                                          # no files
        "0.29.0": [{"digests": {"sha256": "b" * 64}}]}}}
    asked = []
    sources = runtime_sources.Sources(get=lambda url: asked.append(url) or answers.get(url))
    assert [r["version"] for r in sources.releases("mlx-lm")] == ["0.31.0", "0.29.0"]
    with pytest.raises(runtime_sources.SourceError):
        sources.release("mlx-lm", "0.32.0rc1")
    with pytest.raises(runtime_sources.SourceError):
        sources.releases("../../etc")
    with pytest.raises(runtime_sources.SourceError):
        sources.commit("ml-explore/mlx-lm", "main")
    with pytest.raises(runtime_sources.SourceError):
        sources.commit("ml-explore/mlx-lm", COMMIT)  # GitHub does not confirm it
    assert all(u.startswith(("https://pypi.org/", "https://api.github.com/")) for u in asked)


# ---------------------------------------------------------------------------------------------------- install

def test_latest_install_is_resolved_verified_and_side_by_side_without_activation(ws):
    uv = FakeUV(latest_lock())
    probe = probe_for(version="0.31.0", supports=("qwen3",))
    changes = []
    m = manager(uv, probe, [model(ws, "qwen", QWEN, roles=["llm"])], changes=changes)
    phases = []
    vid = m.install("mlx-lm", "latest", "0.31.0", progress=phases.append)
    assert vid == "latest-0.31.0" and phases == ["resolve", "install", "verify"]
    record = rm.installs("mlx-lm")[vid]
    env = Path(record["env"])
    assert env.parent == ws / "runtimes" / "envs" and rm.env_ready(env)
    assert uv.installed == latest_lock() and record["packages"]
    assert rm.active_version("mlx-lm") == rm.APP and not changes  # installing never switches what models use
    assert rm.cached_support("mlx-lm", vid, QWEN) is True        # every local model was checked against it
    compile_cmd = uv.calls[0]
    assert compile_cmd[3].endswith("in.txt") and "--generate-hashes" in compile_cmd
    assert not any((ws / "ws").rglob("*.txt"))  # nothing of the runtime is written into the workspace


def test_latest_install_refuses_a_lock_whose_files_pypi_did_not_publish(ws):
    uv = FakeUV(latest_lock(digest="f" * 64))
    with pytest.raises(rm.LockRejected, match="digests"):
        manager(uv, probe_for("0.31.0")).install("mlx-lm", "latest", "0.31.0")
    assert not [c for c in uv.calls if "venv" in c] and not rm.installs("mlx-lm").keys() - {rm.APP}


def test_latest_refuses_an_unknown_or_prerelease_version(ws):
    with pytest.raises(runtime_sources.SourceError):
        manager(FakeUV(latest_lock()), probe_for("9.9")).install("mlx-lm", "latest", "9.9.9")


def test_experimental_install_pins_one_confirmed_commit(ws):
    lock = f"mlx-lm @ git+https://github.com/ml-explore/mlx-lm.git@{COMMIT}\n" + latest_lock().split("    # via -r in.txt\n")[1]
    uv = FakeUV(lock)
    vid = manager(uv, probe_for("0.32.0.dev1", commit=COMMIT)).install("mlx-lm", "experimental", commit=COMMIT)
    assert vid == f"experimental-git-{COMMIT[:12]}" and rm.installs("mlx-lm")[vid]["commit"] == COMMIT
    with pytest.raises(runtime_sources.SourceError):
        manager(FakeUV(lock), probe_for()).install("mlx-lm", "experimental", commit="d" * 40)
    other = lock.replace(COMMIT, "e" * 40)
    with pytest.raises(rm.LockRejected):  # the resolver pinned something other than what was chosen
        manager(FakeUV(other), probe_for()).install("mlx-lm", "experimental", commit=COMMIT)


def test_install_verifies_the_environment_before_recording_it(ws):
    with pytest.raises(ValueError, match="not 0.31.0"):
        manager(FakeUV(latest_lock()), probe_for("0.30.0")).install("mlx-lm", "latest", "0.31.0")
    with pytest.raises(ValueError, match="does not import"):
        manager(FakeUV(latest_lock()), probe_for(fail="mlx-lm does not import: ImportError")).install("mlx-lm", "latest", "0.31.0")
    assert set(rm.installs("mlx-lm")) == {rm.APP}


@pytest.mark.parametrize("where", ["compile", "venv", "install"])
def test_cancelled_install_leaves_nothing_and_retry_succeeds(ws, where):
    uv = FakeUV(latest_lock(), stop_at=where)
    m = manager(uv, probe_for("0.31.0"))
    with pytest.raises(rm.Stopped):
        m.install("mlx-lm", "latest", "0.31.0", stopped=uv.stop.is_set)
    envs = ws / "runtimes" / "envs"
    assert not envs.exists() or not list(envs.iterdir())
    assert set(rm.installs("mlx-lm")) == {rm.APP}
    uv.stop_at = None
    assert m.install("mlx-lm", "latest", "0.31.0") == "latest-0.31.0"


def test_failed_install_keeps_the_active_version(ws):
    m = manager(FakeUV(latest_lock(), fail="install"), probe_for("0.31.0"))
    with pytest.raises(RuntimeError):
        m.install("mlx-lm", "latest", "0.31.0")
    assert rm.active_version("mlx-lm") == rm.APP and set(rm.installs("mlx-lm")) == {rm.APP}


def test_every_runtime_has_the_same_actions(ws):
    view = {r["id"]: r for r in rm.view(models=[])["runtimes"]}
    for runtime in ("mlx-lm", "mlx-vlm", "mlx-audio", "transformers"):
        assert view[runtime]["manage"] and "install" in view[runtime]["actions"], runtime


def test_identical_locks_share_one_environment(ws):
    uv = FakeUV()
    m = manager(uv, probe_for("0.32.3", commit=rm.stable_versions("mlx-lm")[0]["entry"]["commit"]))
    lm = m.install("mlx-lm", "stable")
    vlm = manager(uv, probe_for("0.8.5")).install("mlx-vlm", "stable")
    assert rm.installs("mlx-lm")[lm]["env"] == rm.installs("mlx-vlm")[vlm]["env"]
    assert len([c for c in uv.calls if "venv" in c]) == 1


# ---------------------------------------------------------------------------------------------------- activation

def installed(ws, models=(), **kw):
    m = manager(FakeUV(latest_lock()), probe_for("0.31.0", **kw), models, changes=kw.get("changes"))
    return m, m.install("mlx-lm", "latest", "0.31.0")


def test_activation_validates_inference_and_tools_then_switches(ws, monkeypatch):
    qwen = model(ws, "qwen", QWEN, roles=["assistant"])
    tiny = model(ws, "tiny", QWEN)
    ran = []
    changes = []
    m = manager(FakeUV(latest_lock()), probe_for("0.31.0"), [qwen, tiny], changes=changes,
                smoke=lambda r, p, f, s: ran.append((r, p, f)) or {"inference": "passed", "tools": "passed", "model": Path(f).name})
    vid = m.install("mlx-lm", "latest", "0.31.0")
    result = m.activate("mlx-lm", vid)
    assert result["ok"] and result["inference"] == "passed" and result["tools"] == "passed"
    assert ran[0][2] == qwen["folder"]                      # a model a role uses is the one tested
    assert rm.active_version("mlx-lm") == vid and changes == ["mlx-lm"]
    assert load_state()["history"]["mlx-lm"] == [rm.APP]
    # the agent's model now runs in the managed environment, through the same isolated worker as MLX-VLM
    monkeypatch.setattr(chat_runtimes.config, "backend", lambda: "mlx")
    assert chat_runtimes.isolated("mlx-lm", qwen["folder"])
    assert chat_runtimes.worker_python("mlx-lm", qwen["folder"]) == Path(rm.installs("mlx-lm")[vid]["env"]) / "bin/python"


def load_state():
    return rm.load_state()


def test_failed_validation_keeps_the_previous_version(ws):
    qwen = model(ws, "qwen", QWEN, roles=["llm"])

    def broken(runtime, python, folder, stopped):
        raise RuntimeError("tool_parser missing")

    m = manager(FakeUV(latest_lock()), probe_for("0.31.0"), [qwen], smoke=broken)
    vid = m.install("mlx-lm", "latest", "0.31.0")
    with pytest.raises(ValueError, match="Validation failed on qwen.*unchanged"):
        m.activate("mlx-lm", vid)
    assert rm.active_version("mlx-lm") == rm.APP
    assert rm.installs("mlx-lm")[vid]["validation"]["ok"] is False


def test_activation_refuses_to_strand_a_model_a_role_uses_until_it_is_pinned(ws, monkeypatch):
    native(monkeypatch, ["retired"])  # Studio's own MLX-LM still loads it
    old = model(ws, "old-arch", {"model_type": "retired"}, roles=["llm"])
    m = manager(FakeUV(latest_lock()), probe_for("0.31.0", supports=("qwen3",)), [old])
    vid = m.install("mlx-lm", "latest", "0.31.0")
    with pytest.raises(ValueError, match="cannot load old-arch"):
        m.activate("mlx-lm", vid)
    assert rm.active_version("mlx-lm") == rm.APP
    m.pin(old["folder"], "mlx-lm", rm.APP)  # keep it on Studio's own version
    result = m.activate("mlx-lm", vid)
    assert result["inference"] == "no local model"  # the only model stays where it is pinned
    assert rm.binding("mlx-lm", old["folder"]) == {"version": rm.APP, "python": None}


def test_rollback_returns_to_the_earlier_version(ws):
    m, vid = installed(ws, [model(ws, "qwen", QWEN)])
    m.activate("mlx-lm", vid)
    m.rollback("mlx-lm")
    assert rm.active_version("mlx-lm") == rm.APP
    with pytest.raises(ValueError, match="no earlier version"):
        m.rollback("mlx-lm")
    m.activate("mlx-lm", vid)
    assert rm.active_version("mlx-lm") == vid


def test_pins_choose_a_version_per_model_and_are_checked(ws):
    qwen = model(ws, "qwen", QWEN)
    new = model(ws, "new", NEW, runtime=None)
    m = manager(FakeUV(latest_lock()), probe_for("0.31.0", supports=("qwen3", "brand_new")), [qwen, new])
    vid = m.install("mlx-lm", "latest", "0.31.0")
    m.pin(new["folder"], "mlx-lm", vid)
    assert rm.pinned_runtime(new["folder"]) == "mlx-lm"
    assert chat_runtimes.resolve(Path(new["folder"]), "mlx") == "mlx-lm"
    assert rm.binding("mlx-lm", new["folder"])["version"] == vid and rm.binding("mlx-lm", qwen["folder"])["version"] == rm.APP
    with pytest.raises(ValueError):
        manager(FakeUV(), probe_for("0.31.0", supports=())).pin(qwen["folder"], "mlx-lm", vid)
    with pytest.raises(ValueError, match="local model"):
        m.pin(str(ws / "elsewhere"), "mlx-lm", vid)
    m.pin(new["folder"], "mlx-lm", None)
    assert rm.pinned(new["folder"]) == {}


# ---------------------------------------------------------------------------------------------------- removal

def test_chat_pin_switches_loader_instead_of_accumulating_pins(ws):
    qwen = model(ws, "qwen", QWEN)
    lm, first = installed(ws, [qwen])
    lm.pin(qwen["folder"], "mlx-lm", first)
    vlm = manager(FakeUV(), probe_for("0.8.5"), [qwen])
    second = vlm.install("mlx-vlm", "stable")
    vlm.pin(qwen["folder"], "mlx-vlm", second)
    assert rm.pinned(qwen["folder"]) == {"mlx-vlm": second}
    assert rm.pinned_runtime(qwen["folder"]) == "mlx-vlm"
    assert not lm.removable("mlx-lm", first)


def test_install_only_preserves_active_environment_and_validation(ws):
    qwen = model(ws, "qwen", QWEN)
    m, vid = installed(ws, [qwen])
    m.activate("mlx-lm", vid)
    before = rm.installs("mlx-lm")[vid]
    uv = FakeUV(latest_lock().replace("mlx==0.33.0", "mlx==0.33.1"))
    again = manager(uv, probe_for("0.31.0"), [qwen])
    assert again.install("mlx-lm", "latest", "0.31.0") == vid
    assert rm.installs("mlx-lm")[vid] == before
    assert not any("venv" in cmd for cmd in uv.calls)


def test_removal_protects_the_actual_fallback_worker(ws, monkeypatch):
    from kakapo.studio import runtimes_api

    m, vid = installed(ws, [])
    env = Path(rm.installs("mlx-lm")[vid]["env"])
    assert rm.active_version("mlx-lm") == rm.APP
    worker = SimpleNamespace(loaded=True, command=[str(env / "bin/python"), "-P", "-m", "worker"])
    monkeypatch.setattr(llm_builtin, "_STATE", {"engine": "worker", "model": worker, "path": ws})
    with pytest.raises(ValueError, match="running a model"):
        m.remove("mlx-lm", vid, loaded_env=runtimes_api._loaded_env())
    assert env.exists()
    worker.loaded = False
    assert runtimes_api._loaded_env() is None


def test_removal_only_of_unused_versions(ws):
    qwen = model(ws, "qwen", QWEN)
    m, vid = installed(ws, [qwen])
    env = Path(rm.installs("mlx-lm")[vid]["env"])
    m.activate("mlx-lm", vid)
    for target, why in ((vid, "active"), (rm.APP, "Studio's own")):
        with pytest.raises(ValueError, match=why):
            m.remove("mlx-lm", target)
    m.activate("mlx-lm", rm.APP)
    m.pin(qwen["folder"], "mlx-lm", vid)
    with pytest.raises(ValueError, match="pinned"):
        m.remove("mlx-lm", vid)
    m.pin(qwen["folder"], "mlx-lm", None)
    with pytest.raises(ValueError, match="running a model"):
        m.remove("mlx-lm", vid, loaded_env=env)
    m.remove("mlx-lm", vid)
    assert not env.exists() and vid not in rm.installs("mlx-lm")


def test_shared_environment_stays_while_another_version_uses_it(ws):
    commit = rm.stable_versions("mlx-lm")[0]["entry"]["commit"]
    uv = FakeUV()
    lm = manager(uv, probe_for("0.32.3", commit=commit)).install("mlx-lm", "stable")
    vlm = manager(uv, probe_for("0.8.5")).install("mlx-vlm", "stable")
    env = Path(rm.installs("mlx-vlm")[vlm]["env"])
    manager(uv, probe_for()).remove("mlx-lm", lm)
    assert rm.env_ready(env) and vlm in rm.installs("mlx-vlm")


# ---------------------------------------------------------------------------------------------------- existing installs

def legacy(ws):
    env = rm.legacy_env("chat-mlx-vlm.txt")
    (env / "bin").mkdir(parents=True)
    (env / "bin/python").write_text("")
    (env / rm.READY).write_text("")
    return env


def test_an_environment_made_by_an_earlier_studio_is_adopted_in_place(ws):
    env = legacy(ws)
    found = rm.installs("mlx-vlm")
    stable = rm.stable_versions("mlx-vlm")[0]["id"]
    assert found[stable]["env"] == str(env) and found[stable]["source"] == "existing"
    assert rm.binding("mlx-vlm")["python"] == env / "bin/python"     # MLX-VLM models keep working as before
    assert rm.active_version("mlx-lm") == rm.APP                     # and MLX-LM stays in Studio's process
    assert "earlier Studio" in rm.Manager().removable("mlx-vlm", stable)
    uv = FakeUV()
    manager(uv, probe_for("0.8.5")).install("mlx-vlm", "stable")
    assert not uv.calls and rm.env_ready(env)                       # reused, never rebuilt or moved
    assert chat_runtimes.executable("mlx-vlm") == env / "bin/python"


def test_no_state_means_todays_behaviour(ws):
    assert rm.binding("mlx-lm") == {"version": rm.APP, "python": None}
    assert rm.binding("mlx-vlm") is None
    assert not chat_runtimes.isolated("mlx-lm") and chat_runtimes.isolated("mlx-vlm")
    with pytest.raises(chat_runtimes.NeedsSetup):
        chat_runtimes.worker_python("mlx-vlm")


# ---------------------------------------------------------------------------------------------------- offline

def test_installed_versions_work_offline(ws):
    qwen = model(ws, "qwen", QWEN, roles=["llm"])
    m, vid = installed(ws, [qwen])
    offline = FakeSources(offline=True)
    m.sources = offline
    with pytest.raises(runtime_sources.SourceError):
        m.check("mlx-lm")
    m.activate("mlx-lm", vid)
    m.pin(qwen["folder"], "mlx-lm", rm.APP)
    m.rollback("mlx-lm")
    view = rm.view(models=[qwen])
    assert {v["id"] for v in view["runtimes"][0]["versions"]} == {rm.APP, vid}
    assert m.offers(NEW) == [] and offline.asked  # offers say nothing rather than fail
    assert rm.load_state()["updates"] == {}


def test_update_check_records_releases_and_commits_without_installing(ws):
    uv = FakeUV()
    m = manager(uv, probe_for())
    m.check("mlx-lm")
    runtime = next(r for r in rm.view(models=[])["runtimes"] if r["id"] == "mlx-lm")
    assert [r["version"] for r in runtime["updates"]["releases"]] == ["0.31.0", "0.30.1"]
    assert runtime["updates"]["commits"][0]["commit"] == COMMIT and not uv.calls


# ---------------------------------------------------------------------------------------------------- compatibility

def native(monkeypatch, types):
    def lookup(cfg):
        if cfg["model_type"] not in types:
            raise ValueError("unsupported")
        return object, object
    module = SimpleNamespace(__spec__=ModuleSpec("mlx_lm", None), utils=SimpleNamespace(_get_classes=lookup))
    monkeypatch.setitem(sys.modules, "mlx_lm", module)


def test_model_setup_follows_the_active_versions_checked_support(ws, monkeypatch):
    native(monkeypatch, ["qwen3"])                         # Studio's own MLX-LM knows qwen3 only
    with pytest.raises(ValueError):
        chat_runtimes.options(NEW, "mlx")
    m, vid = installed(ws, [model(ws, "qwen", QWEN), model(ws, "new", NEW, runtime=None)], supports=("brand_new",))
    m.activate("mlx-lm", vid, smoke=False)
    assert chat_runtimes.options(NEW, "mlx") == ["mlx-lm"]          # the active version was checked against it
    with pytest.raises(ValueError):
        chat_runtimes.options(QWEN, "mlx")                          # and is known not to load this one
    assert chat_runtimes.options(QWEN, "mlx", managed=False) == ["mlx-lm"]  # a worker judges its own library


def test_first_hub_inspection_uses_the_active_loader_for_a_new_config(ws, monkeypatch):
    from kakapo.studio import chat_hub

    native(monkeypatch, ["qwen3"])
    monkeypatch.setattr(llm_builtin, "engine", lambda: "mlx")
    m, vid = installed(ws, supports=("brand_new",))
    m.activate("mlx-lm", vid)
    probe = probe_for("0.31.0", supports=("brand_new",))
    monkeypatch.setattr(rm, "run_probe", probe)
    with pytest.raises(ValueError):
        chat_runtimes.options(NEW, "mlx")
    assert not probe.seen
    assert chat_hub._supported(NEW) == ["mlx-lm"]
    assert chat_hub._supported(NEW) == ["mlx-lm"]
    assert chat_runtimes.options(NEW, "mlx") == ["mlx-lm"]
    assert len(probe.seen) == 1
    with pytest.raises(ValueError):
        chat_hub._supported(QWEN)


def test_offers_installed_versions_first_then_a_compatible_upstream_release(ws):
    m, vid = installed(ws, supports=("brand_new",))
    offers = m.offers(NEW)
    assert offers == [{"runtime": "mlx-lm", "version": vid, "label": "0.31.0", "installed": True, "active": False,
                       "channel": "latest"}]
    m2 = manager(FakeUV(), probe_for(supports=()))
    m2.sources = FakeSources()
    upstream = m2.offers(NEW)
    assert {"runtime": "mlx-lm", "version": "latest-0.31.0", "label": "0.31.0", "installed": False, "active": False,
            "channel": "latest"} in upstream
    assert not any(o["runtime"] == "mlx-vlm" for o in upstream)  # MLX-VLM runs only reviewed families
    assert m2.offers(dict(NEW, model_file="evil.py")) == [] and m2.offers({"model_type": "../x"}) == []


def test_quantization_is_part_of_compatibility(ws):
    quant = dict(QWEN, quantization={"bits": 3, "group_size": 64, "mode": "mxfp9"})

    def probe(python, request):
        return {"version": "0.31.0", "imports": {"xgrammar": True}, "packages": [],
                "models": {k: {"architecture": True, "quantization": "mode" not in str(c.get("quantization")),
                               "reason": "Quantization not supported"} for k, c in request.get("configs", {}).items()}}

    m = manager(FakeUV(latest_lock()), probe, [model(ws, "q", quant)])
    vid = m.install("mlx-lm", "latest", "0.31.0")
    assert rm.cached_support("mlx-lm", vid, quant) is False
    assert not any(o["version"] == vid for o in m.offers(quant))  # an unsupported quantization is not offered


# ---------------------------------------------------------------------------------------------------- inference

def test_no_installation_during_inference_and_fallback_on_a_broken_version(ws, monkeypatch):
    qwen = model(ws, "qwen", QWEN, roles=["llm"])
    m, vid = installed(ws, [qwen])
    m.activate("mlx-lm", vid)
    monkeypatch.setattr(rm.Manager, "install", lambda *a, **k: pytest.fail("installed during inference"))
    from kakapo.runtime import chat_client

    started = []

    def start(runtime, path, python=None):
        started.append(python)
        raise RuntimeError("worker exited: ImportError")

    monkeypatch.setattr(chat_client, "start", start)
    assert llm_builtin._start_worker("mlx-lm", Path(qwen["folder"]), rm.binding("mlx-lm", qwen["folder"])["python"]) is None
    notice = rm.load_state()["notices"]["mlx-lm"]
    assert notice["version"] == vid and notice["fallback"] == rm.APP and "ImportError" in notice["error"]
    assert rm.active_version("mlx-lm") == vid  # the user's choice is unchanged; the failure is shown
    # MLX-VLM has no in-process version: a broken worker with nothing validated before it fails visibly
    with pytest.raises(RuntimeError):
        llm_builtin._start_worker("mlx-vlm", Path(qwen["folder"]), Path("/x/bin/python"))


def test_missing_managed_environment_is_reported_not_installed(ws, monkeypatch):
    qwen = model(ws, "qwen", QWEN)
    for name in ("tokenizer.json", "model.safetensors"):
        (Path(qwen["folder"]) / name).write_text("{}")
    m, vid = installed(ws, [qwen])
    m.pin(qwen["folder"], "mlx-lm", vid)
    monkeypatch.setattr(chat_runtimes.config, "backend", lambda: "mlx")
    (Path(rm.installs("mlx-lm")[vid]["env"]) / rm.READY).unlink()   # the environment was damaged since
    assert rm.binding("mlx-lm", qwen["folder"])["version"] == rm.APP  # its pin falls back to the active version
    assert llm_builtin.problem(Path(qwen["folder"])) in ("", llm_builtin.problem(Path(qwen["folder"])))


def test_worker_runs_mlx_lm_with_its_own_environment(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "sdk"))  # the worker shim, as the client adds it
    monkeypatch.setenv("KAKAPO_CHAT_RUNTIME", "mlx-lm")
    import importlib

    from kakapo.runtime import chat_worker

    worker = importlib.reload(chat_worker)
    try:
        assert worker.ChatWorker.variant == "mlx-lm" and worker.LOADERS["mlx-lm"] is worker.load_lm
    finally:
        monkeypatch.delenv("KAKAPO_CHAT_RUNTIME")
        importlib.reload(chat_worker)


def test_probe_reads_only_configurations_in_an_isolated_interpreter(tmp_path):
    request = {"runtime": "other", "package": "pytest", "module": "pytest", "requires": ["json"],
               "configs": {"a": {"model_type": "x", "auto_map": {"AutoModel": "evil.Model"}}}}
    done = subprocess.run([sys.executable, "-I", str(rm.PROBE)], input=json.dumps(request), capture_output=True,
                          text=True, timeout=60, cwd=tmp_path)
    answer = json.loads(done.stdout)
    assert answer["version"] and answer["imports"] == {"json": True}
    assert answer["models"]["a"]["architecture"] is False and "custom code" in answer["models"]["a"]["reason"]
    missing = subprocess.run([sys.executable, "-I", str(rm.PROBE)], capture_output=True, text=True, timeout=60,
                             input=json.dumps(dict(request, package="not-a-package", module="not_a_module")))
    assert "does not import" in json.loads(missing.stdout)["error"]


# ---------------------------------------------------------------------------------------------------- HTTP

def test_runtimes_api_runs_one_job_with_progress_cancel_and_retry(ws):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from kakapo.studio import runtimes_api

    gate = threading.Event()
    uv = FakeUV(latest_lock())
    fail = {"on": True}

    def slow(cmd, stopped, say):
        if "install" in cmd and "compile" not in cmd:
            if fail["on"]:
                while not stopped():
                    time.sleep(0.01)
                raise rm.Stopped()
            gate.wait(5)
        uv(cmd, stopped, say)

    app = FastAPI()
    runtimes_api.mount(app, make=lambda: manager(slow, probe_for("0.31.0")))
    client = TestClient(app)

    def wait():
        for _ in range(500):
            job = client.get("/api/runtimes/job").json()
            if job["state"] != "running":
                return job
            time.sleep(0.01)
        raise AssertionError("the job did not finish")

    listing = client.get("/api/runtimes").json()
    assert {r["id"] for r in listing["runtimes"]} == set(rm.CATALOG) and listing["job"]["state"] == "idle"
    started = client.post("/api/runtimes/install", json={"runtime": "mlx-lm", "channel": "latest", "version": "0.31.0"}).json()
    assert started["state"] == "running" and started["kind"] == "install"
    assert client.post("/api/runtimes/install", json={"runtime": "mlx-lm", "channel": "stable"}).status_code == 409
    client.post("/api/runtimes/cancel")
    assert wait()["state"] == "stopped"
    fail["on"] = False
    gate.set()
    assert client.post("/api/runtimes/retry").json()["state"] == "running"
    done = wait()
    assert done["state"] == "done" and done["result"]["version"] == "latest-0.31.0" and done["log"]
    for bad in ({"runtime": "mlx-lm", "channel": "latest", "version": "https://evil.example/x.whl"},
                {"runtime": "mlx-lm", "channel": "experimental", "commit": "main"},
                {"runtime": "../mlx-lm", "channel": "stable"}, {"runtime": "mlx-lm", "channel": "nightly"}):
        assert client.post("/api/runtimes/install", json=bad).status_code == 422
    assert client.post("/api/runtimes/probe", json={"runtime": "mlx-audio", "version": "x"}).status_code == 400
    assert client.post("/api/runtimes/install", json={"runtime": "nope", "channel": "stable"}).status_code == 400
    assert client.post("/api/runtimes/remove", json={"runtime": "mlx-lm", "version": "app"}).status_code == 400
    removed = client.post("/api/runtimes/remove", json={"runtime": "mlx-lm", "version": "latest-0.31.0"}).json()
    assert [v["id"] for v in next(r for r in removed["runtimes"] if r["id"] == "mlx-lm")["versions"]] == [rm.APP]
    assert client.post("/api/runtimes/retry").status_code == 400


# ---------------------------------------------------------------------------------------------------- review regressions

GOOD_JSON = {"ok": True, "text": '{"ok": true}'}


def tool_answer(*calls, content=""):
    return {"ok": True, "message": {"content": content, "tool_calls": [{"function": c} for c in calls]}}


GOOD_TOOL = tool_answer({"name": "report_status", "arguments": {"status": "ready"}})


class FakeClient:
    """The chat worker as default_smoke sees it: answers in order, and remembers that it was stopped."""

    def __init__(self, *answers):
        self.answers, self.asked, self.stopped = list(answers), [], False

    def run(self, op, items, retry_oom=False):
        self.asked.append((op, items[0]))
        return {"items": [self.answers.pop(0)]}

    def stop(self):
        self.stopped = True


def fake_worker(monkeypatch, client):
    from kakapo.runtime import chat_client

    monkeypatch.setattr(chat_client, "start", lambda runtime, path, python=None: client)
    return client


@pytest.mark.parametrize("answer", [
    {"ok": True, "text": "{}"},                       # the review's case: an empty object is not the answer asked for
    {"ok": True, "text": '{"ok": false}'},
    {"ok": True, "text": '{"ok": "true"}'},
    {"ok": True, "text": '{"ok": 1}'},
    {"ok": True, "text": "[true]"},
    {"ok": True, "text": "yes"},
    {"ok": True, "text": ""},
    {"ok": True},
    {"ok": False, "error": {"message": "out of memory"}},
])
def test_smoke_requires_the_ok_boolean(monkeypatch, answer):
    client = fake_worker(monkeypatch, FakeClient(answer, GOOD_TOOL))
    with pytest.raises(ValueError):
        rm.default_smoke("mlx-lm", Path("/py"), "/models/qwen", lambda: False)
    assert client.stopped


@pytest.mark.parametrize("answer", [
    {"ok": True, "message": {"content": "", "tool_calls": []}},                  # the review's case: no call at all
    tool_answer({"name": "report_status", "arguments": {}}),                     # the review's case: no status
    tool_answer({"name": "report_status", "arguments": "{}"}),
    tool_answer({"name": "report_status", "arguments": {"status": "busy"}}),
    tool_answer({"name": "report_status", "arguments": {"status": True}}),
    tool_answer({"name": "report_status", "arguments": "not json"}),
    tool_answer({"name": "report_status", "arguments": None}),
    tool_answer({"name": "other", "arguments": {"status": "ready"}}),
    tool_answer({"name": "report_status", "arguments": {"status": "ready"}}, {"name": "report_status", "arguments": {}}),
    {"ok": True, "message": {"content": "ready", "tool_calls": None}},
    {"ok": True, "message": None},
    {"ok": True},
    {"ok": True, "unsupported": "yes"},                                           # only the worker's explicit True counts
    {"ok": False, "error": {"message": "template error"}},
])
def test_smoke_requires_a_real_report_status_call(monkeypatch, answer):
    client = fake_worker(monkeypatch, FakeClient(GOOD_JSON, answer))
    with pytest.raises(ValueError):
        rm.default_smoke("mlx-lm", Path("/py"), "/models/qwen", lambda: False)
    assert client.stopped


def test_smoke_passes_only_the_requested_answers(monkeypatch):
    client = fake_worker(monkeypatch, FakeClient(GOOD_JSON, GOOD_TOOL))
    assert rm.default_smoke("mlx-lm", Path("/py"), "/models/qwen", lambda: False) == {
        "inference": "passed", "tools": "passed", "model": "qwen"}
    (op1, chat), (op2, tool) = client.asked
    assert (op1, op2) == ("chat/1", "tool_chat/1") and chat["schema"]["required"] == ["ok"]
    assert tool["tools"] == [rm.SMOKE_TOOL] and rm.SMOKE_STATUS in tool["prompt"][0]["content"]
    as_text = tool_answer({"name": "report_status", "arguments": json.dumps({"status": " Ready."})})
    fake_worker(monkeypatch, FakeClient(GOOD_JSON, as_text))
    assert rm.default_smoke("mlx-lm", Path("/py"), "/models/qwen", lambda: False)["tools"] == "passed"
    # a chat template without tools, as the worker says explicitly: inference is still required
    fake_worker(monkeypatch, FakeClient(GOOD_JSON, {"ok": True, "unsupported": True}))
    assert rm.default_smoke("mlx-lm", Path("/py"), "/models/qwen", lambda: False)["tools"] == "not applicable"
    fake_worker(monkeypatch, FakeClient({"ok": True, "text": "{}"}, {"ok": True, "unsupported": True}))
    with pytest.raises(ValueError):
        rm.default_smoke("mlx-lm", Path("/py"), "/models/qwen", lambda: False)


def test_empty_answers_fail_activation_and_keep_the_previous_version(ws, monkeypatch):
    qwen = model(ws, "qwen", QWEN, roles=["assistant"])
    m = manager(FakeUV(latest_lock()), probe_for("0.31.0"), [qwen], smoke=rm.default_smoke)
    vid = m.install("mlx-lm", "latest", "0.31.0")
    client = fake_worker(monkeypatch, FakeClient({"ok": True, "text": "{}"},
                                                 {"ok": True, "message": {"content": "", "tool_calls": []}}))
    with pytest.raises(ValueError, match="Validation failed on qwen.*unchanged"):
        m.activate("mlx-lm", vid)
    assert client.stopped and rm.active_version("mlx-lm") == rm.APP
    assert rm.installs("mlx-lm")[vid]["validation"]["ok"] is False
    # the JSON answer is right but the tool call has no status: still refused, still the previous version
    fake_worker(monkeypatch, FakeClient(GOOD_JSON, tool_answer({"name": "report_status", "arguments": {}})))
    with pytest.raises(ValueError, match="report_status"):
        m.activate("mlx-lm", vid)
    assert rm.active_version("mlx-lm") == rm.APP and rm.binding("mlx-lm", qwen["folder"])["version"] == rm.APP
    fake_worker(monkeypatch, FakeClient(GOOD_JSON, GOOD_TOOL))
    assert m.activate("mlx-lm", vid)["tools"] == "passed" and rm.active_version("mlx-lm") == vid


def test_pinning_cannot_bypass_failed_validation(ws):
    qwen = model(ws, "qwen", QWEN, roles=["assistant"])
    other = model(ws, "other", QWEN)
    verdict = {"pass": False}
    ran = []

    def smoke(runtime, python, folder, stopped):
        ran.append(Path(folder).name)
        if not verdict["pass"]:
            raise ValueError("The model did not call report_status.")
        return {"inference": "passed", "tools": "passed", "model": Path(folder).name}

    m = manager(FakeUV(latest_lock()), probe_for("0.31.0"), [qwen, other], smoke=smoke)
    vid = m.install("mlx-lm", "latest", "0.31.0")
    with pytest.raises(ValueError, match="Validation failed"):
        m.activate("mlx-lm", vid)
    for folder in (qwen["folder"], other["folder"]):     # neither the failed model nor another one gets around it
        with pytest.raises(ValueError, match="Validation failed.*keeps the version"):
            m.pin(folder, "mlx-lm", vid)
        assert rm.pinned(folder) == {} and rm.binding("mlx-lm", folder)["version"] == rm.APP
    assert ran == ["qwen", "qwen", "other"]
    assert rm.installs("mlx-lm")[vid]["pinned_checks"][rm._folder_key(other["folder"])]["ok"] is False
    verdict["pass"] = True
    m.pin(other["folder"], "mlx-lm", vid)                  # validated on the model that will run it
    assert ran[-1] == "other" and rm.binding("mlx-lm", other["folder"])["version"] == vid
    assert rm.installs("mlx-lm")[vid]["validation"]["ok"] is False  # the version's own activation result stands
    m.pin(other["folder"], "mlx-lm", None)
    m.pin(other["folder"], "mlx-lm", vid)                  # it passed on this model: not loaded again
    assert ran.count("other") == 2
    m.activate("mlx-lm", vid)
    m.pin(qwen["folder"], "mlx-lm", vid)                   # activation passed on qwen: not loaded again
    assert ran.count("qwen") == 3
    m.pin(qwen["folder"], "mlx-lm", rm.APP)                # Studio's own version is not a candidate to validate
    assert ran.count("qwen") == 3


def test_a_cancelled_pin_changes_nothing(ws):
    qwen = model(ws, "qwen", QWEN)
    m, vid = installed(ws, [qwen])
    with pytest.raises(rm.Stopped):
        m.pin(qwen["folder"], "mlx-lm", vid, stopped=lambda: True)
    assert rm.pinned(qwen["folder"]) == {}


def test_probe_bounds_untrusted_quantization_before_allocating(monkeypatch):
    from kakapo.runtime import runtime_probe

    sizes = []
    fake = SimpleNamespace(float32="f32", zeros=lambda shape, dtype=None: sizes.append(shape) or "w",
                           quantize=lambda w, group_size, bits, mode: ("q",), eval=lambda *a: None)
    monkeypatch.setitem(sys.modules, "mlx", SimpleNamespace(core=fake))
    monkeypatch.setitem(sys.modules, "mlx.core", fake)
    for q in ({"group_size": 10 ** 12, "bits": 4}, {"group_size": 2 ** 40}, {"group_size": 0}, {"group_size": -64},
              {"group_size": True}, {"group_size": 64.0}, {"group_size": "64"}, {"group_size": None},
              {"group_size": 64, "bits": 10 ** 9}, {"group_size": 64, "bits": 0}, {"group_size": 64, "bits": "4"},
              {"group_size": 64, "mode": "x" * 100}, {"group_size": 64, "mode": ["affine"]},
              {"group_size": runtime_probe.MAX_GROUP + 1}):
        ok, why = runtime_probe._quantization({"quantization": q})
        assert ok is False and "outside" in why and len(why) < 200
    assert sizes == []                                      # nothing was allocated for any of them
    assert runtime_probe._quantization({"quantization": {"group_size": 64, "bits": 4}}) == (True, "")
    assert runtime_probe._quantization({"quantization": {"group_size": runtime_probe.MAX_GROUP, "bits": 8,
                                                         "mode": "mxfp4"}}) == (True, "")
    assert sizes == [(8, 256), (8, 4 * runtime_probe.MAX_GROUP)]


@pytest.mark.parametrize("target", [
    "http://pypi.org/pypi/mlx-lm/json",                  # an allowed host, but not HTTPS
    "http://api.github.com/repos/ml-explore/mlx-lm",
    "https://evil.example/pypi/mlx-lm/json",
    "https://files.pythonhosted.org/x",
    "https://pypi.org:8443/pypi/mlx-lm/json",
    "https://user:pw@pypi.org/pypi/mlx-lm/json",
    "ftp://pypi.org/x", "file:///etc/passwd",
])
def test_source_redirects_must_stay_https_on_allowed_hosts(monkeypatch, target):
    import email.message
    import io
    import urllib.request
    import urllib.response

    start = "https://pypi.org/pypi/mlx-lm/json"
    followed = []

    class Server(urllib.request.BaseHandler):
        handler_order = 100

        def https_open(self, req):
            followed.append(req.full_url)
            headers = email.message.Message()
            if req.full_url == start:
                headers["Location"] = target
                response = urllib.response.addinfourl(io.BytesIO(b""), headers, req.full_url, 302)
            else:
                response = urllib.response.addinfourl(io.BytesIO(b"{}"), headers, req.full_url, 200)
            response.msg = "Found" if req.full_url == start else "OK"
            return response

        def http_open(self, req):
            followed.append(req.full_url)
            raise AssertionError("followed a redirect to plain HTTP")

    build = urllib.request.build_opener
    monkeypatch.setattr(runtime_sources.urllib.request, "build_opener", lambda *h: build(*h, Server))
    with pytest.raises(runtime_sources.SourceError):   # urllib itself already refuses file: and other schemes
        runtime_sources._get(start)
    assert followed == [start]                          # refused before anything at the target was asked
    assert not runtime_sources.allowed(target)
    # a redirect between the allowed hosts over HTTPS is still followed
    target = "https://api.github.com/repos/ml-explore/mlx-lm"
    followed.clear()
    assert runtime_sources._get(start) == {} and followed == [start, target]


def test_runtimes_api_pins_through_a_validated_job(ws):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from kakapo.studio import runtimes_api

    qwen = model(ws, "qwen", QWEN)
    verdict = {"pass": False}

    def smoke(runtime, python, folder, stopped):
        if not verdict["pass"]:
            raise ValueError("The model did not call report_status.")
        return {"inference": "passed", "tools": "passed", "model": Path(folder).name}

    vid = manager(FakeUV(latest_lock()), probe_for("0.31.0"), [qwen]).install("mlx-lm", "latest", "0.31.0")
    app = FastAPI()
    runtimes_api.mount(app, make=lambda: manager(FakeUV(), probe_for("0.31.0"), [qwen], smoke=smoke))
    client = TestClient(app)

    def wait():
        for _ in range(500):
            job = client.get("/api/runtimes/job").json()
            if job["state"] != "running":
                return job
            time.sleep(0.01)
        raise AssertionError("the job did not finish")

    body = {"runtime": "mlx-lm", "folder": qwen["folder"], "version": vid}
    assert client.post("/api/runtimes/pin", json=body).json()["kind"] == "pin"
    failed = wait()
    assert failed["state"] == "error" and "Validation failed" in failed["error"] and rm.pinned(qwen["folder"]) == {}
    verdict["pass"] = True
    client.post("/api/runtimes/retry")
    assert wait()["state"] == "done" and rm.pinned(qwen["folder"]) == {"mlx-lm": vid}
    unpinned = client.post("/api/runtimes/pin", json=dict(body, version=None)).json()
    assert "runtimes" in unpinned and rm.pinned(qwen["folder"]) == {}


# ---------------------------------------------------------------------------------------------------- second review

VLM = {"model_type": "minicpm5_moe", "hidden_size": 8}


def ready_env(path):
    (path / "bin").mkdir(parents=True)
    (path / "bin/python").write_text("")
    (path / rm.READY).write_text("lock")
    return path


def test_an_installed_candidate_is_never_active_until_activated(ws):
    """The review's case: a clean machine (no Studio MLX-VLM, no earlier environment) with one ready managed record."""
    env = ready_env(ws / "runtimes" / "envs" / "manual")
    state = rm.load_state()
    state["installs"]["mlx-vlm"] = {"latest-9.1": {"channel": "latest", "label": "9.1", "source": "pypi", "env": str(env),
                                                   "version": "9.1", "validation": {"ok": False, "error": "no tool call"}}}
    rm.save_state(state)
    assert "latest-9.1" in rm.installs("mlx-vlm")
    assert rm.default_version("mlx-vlm") is None and rm.active_version("mlx-vlm") is None
    assert rm.binding("mlx-vlm") is None and rm.binding("mlx-vlm", str(ws / "any")) is None
    assert chat_runtimes.executable("mlx-vlm") is None
    view = next(r for r in rm.view([])["runtimes"] if r["id"] == "mlx-vlm")
    assert view["active"] is None and not any(v["active"] for v in view["versions"])
    # the same once the validation is cleared: installed is still not chosen
    state["installs"]["mlx-vlm"]["latest-9.1"].pop("validation")
    rm.save_state(state)
    assert rm.active_version("mlx-vlm") is None


def test_install_only_never_promotes_even_stable(ws):
    stable = rm.stable_versions("mlx-vlm")[0]
    m = manager(FakeUV(), probe_for(**rm._expect(stable["entry"])))
    vid = m.install("mlx-vlm", "stable")
    assert vid == stable["id"] and vid in rm.installs("mlx-vlm")
    assert rm.active_version("mlx-vlm") is None and rm.binding("mlx-vlm") is None
    m2 = manager(FakeUV(latest_lock(package="mlx-vlm")), probe_for("0.31.0"))
    m2.install("mlx-vlm", "latest", "0.31.0")
    assert rm.active_version("mlx-vlm") is None
    assert rm.active_version("mlx-lm") == rm.APP                 # Studio's own default is kept


def test_failed_or_cancelled_first_activation_cannot_promote(ws):
    vlm = model(ws, "vlm", VLM, roles=["llm"], runtime="mlx-vlm")
    stable = rm.stable_versions("mlx-vlm")[0]

    def broken(runtime, python, folder, stopped):
        raise ValueError("The model did not call report_status.")

    m = manager(FakeUV(), probe_for(**rm._expect(stable["entry"]), supports=("minicpm5_moe",)), [vlm], smoke=broken)
    vid = m.install("mlx-vlm", "stable")
    with pytest.raises(ValueError, match="Validation failed"):
        m.activate("mlx-vlm", vid)
    assert rm.active_version("mlx-vlm") is None and rm.binding("mlx-vlm", vlm["folder"]) is None
    assert rm.load_state()["active"].get("mlx-vlm") is None and rm.load_state()["history"].get("mlx-vlm") is None
    with pytest.raises(rm.Stopped):
        m.activate("mlx-vlm", vid, stopped=lambda: True)
    assert rm.active_version("mlx-vlm") is None
    with pytest.raises(ValueError, match="no earlier version"):
        m.rollback("mlx-vlm")
    with pytest.raises(ValueError, match="Validation failed"):
        m.pin(vlm["folder"], "mlx-vlm", vid)                      # nor through a pin
    assert rm.binding("mlx-vlm", vlm["folder"]) is None


def test_explicit_model_setup_activates_what_it_installed_after_validation(ws):
    from kakapo.runtime import setup

    vlm = model(ws, "vlm", VLM, roles=["llm"], runtime="mlx-vlm")
    stable = rm.stable_versions("mlx-vlm")[0]
    verdict = {"pass": False}

    def smoke(runtime, python, folder, stopped):
        if not verdict["pass"]:
            raise ValueError("The model did not call report_status.")
        return {"inference": "passed", "tools": "passed", "model": Path(folder).name}

    m = manager(FakeUV(), probe_for(**rm._expect(stable["entry"]), supports=("minicpm5_moe",)), [vlm], smoke=smoke)
    with pytest.raises(ValueError, match="Validation failed"):
        chat_runtimes.prepare("mlx-vlm", lambda: False, m)          # set-up failed: installed, not active
    assert stable["id"] in rm.installs("mlx-vlm") and chat_runtimes.executable("mlx-vlm") is None
    stops = iter([False, True])
    with pytest.raises(setup.Stopped):
        chat_runtimes.prepare("mlx-vlm", lambda: next(stops, True), m)  # cancelled between install and activation
    assert chat_runtimes.executable("mlx-vlm") is None
    verdict["pass"] = True
    chat_runtimes.prepare("mlx-vlm", lambda: False, m)
    assert rm.active_version("mlx-vlm") == stable["id"] and chat_runtimes.executable("mlx-vlm")
    assert rm.installs("mlx-vlm")[stable["id"]]["validation"]["ok"] is True


def test_bundled_and_earlier_environments_stay_defaults(ws):
    assert rm.default_version("mlx-lm") == rm.APP
    env = legacy(ws)
    stable = rm.stable_versions("mlx-vlm")[0]["id"]
    assert rm.default_version("mlx-vlm") == stable == rm.active_version("mlx-vlm")
    assert rm.binding("mlx-vlm")["python"] == env / "bin/python"
    state = rm.load_state()                                          # even after a failed attempt to re-activate it
    state["installs"]["mlx-vlm"] = {stable: dict(rm._adopted(rm.installs("mlx-vlm")[stable]), validation={"ok": False})}
    rm.save_state(state)
    assert rm.active_version("mlx-vlm") == stable


# The audio Reviewer on managed versions: a switch checks that the Reviewer's model still listens there (its adapter, or
# the environment's own audio input), and never turns listening off silently.

class Ears:
    """A stand-in listening check: answers `result` (or raises it) and counts the calls."""

    def __init__(self, result="passed"):
        self.result, self.calls = result, []

    def __call__(self, runtime, python, folder, stopped):
        self.calls.append((runtime, Path(python), folder))
        if isinstance(self.result, BaseException):
            raise self.result
        return {"listening": self.result, "route": "library"}


def listening(ws, monkeypatch, result="passed", listens_now=True):
    reviewer = model(ws, "audio-reviewer", QWEN, roles=["reviewer"])
    for name in ("tokenizer.json", "model.safetensors"):
        (Path(reviewer["folder"]) / name).touch()
    other = model(ws, "other", QWEN)
    key = rm._folder_key(reviewer["folder"])
    ears = Ears(result)
    m = manager(FakeUV(latest_lock()), probe_for("0.31.0"), [reviewer, other], hear=ears,
                listener=lambda: key if listens_now else None, reviewer=lambda: key)
    return m, reviewer, other, ears


def test_the_reviewer_keeps_listening_on_a_version_that_hears_it(ws, monkeypatch):
    m, reviewer, other, ears = listening(ws, monkeypatch)
    vid = m.install("mlx-lm", "latest", "0.31.0")
    validation = m.activate("mlx-lm", vid)
    assert validation["listening"] == "passed" and len(ears.calls) == 1 and ears.calls[0][2] == reviewer["folder"]
    assert rm.binding("mlx-lm", reviewer["folder"])["version"] == vid and rm.listens("mlx-lm", reviewer["folder"])
    assert not rm.listens("mlx-lm", other["folder"])                 # checked per model, never by the version alone
    with pytest.raises(rm.KeepsListening) as refused:                 # Studio's own version cannot listen to it
        m.activate("mlx-lm", rm.APP)
    assert refused.value.keep == vid and rm.active_version("mlx-lm") == vid


def test_replacing_audio_weights_in_place_requires_a_new_check(ws, monkeypatch):
    m, reviewer, _, ears = listening(ws, monkeypatch)
    vid = m.install("mlx-lm", "latest", "0.31.0")
    m.activate("mlx-lm", vid)
    folder = Path(reviewer["folder"])
    assert rm.listens("mlx-lm", folder)
    (folder / "audio").mkdir()
    (folder / "audio/model.safetensors").write_bytes(b"replacement")
    assert not rm.listens("mlx-lm", folder)
    m.pin(folder, "mlx-lm", vid)
    assert len(ears.calls) == 2 and rm.listens("mlx-lm", folder)


def two_versions(m):
    """Two managed versions of MLX-LM, 0.31.0 and 0.30.1, and a probe on `m` that reports each one's own version."""
    a = m.install("mlx-lm", "latest", "0.31.0")
    b = manager(FakeUV(latest_lock("0.30.1", digest="b" * 64)), probe_for("0.30.1")).install("mlx-lm", "latest", "0.30.1")
    found = rm.installs("mlx-lm")
    versions = {rm.python_of(found[v]["env"]): ("0.31.0" if v == a else "0.30.1") for v in (a, b)}
    m.probe = lambda python, request: probe_for(versions[Path(python)])(python, request)
    return a, b


class EarsBy(Ears):
    """A listening check that answers by environment: {python: result}."""

    def __init__(self, results):
        super().__init__()
        self.results = results

    def __call__(self, runtime, python, folder, stopped):
        self.result = self.results[Path(python)]
        return super().__call__(runtime, python, folder, stopped)


def test_moss_listens_in_the_managed_worker_first(ws, monkeypatch):
    monkeypatch.setattr(rm, "in_process_listens", lambda folder: True)  # Studio's adapter: it listens in Studio now
    m, reviewer, other, ears = listening(ws, monkeypatch)
    vid = m.install("mlx-lm", "latest", "0.31.0")
    assert m.activate("mlx-lm", vid)["listening"] == "passed" and len(ears.calls) == 1
    assert rm.listens("mlx-lm", reviewer["folder"]) and rm.listening_result("mlx-lm", reviewer["folder"]) == "passed"
    assert m.activate("mlx-lm", rm.APP)["ok"]                         # back to Studio's own version: still listens


@pytest.mark.parametrize("result, recorded", [("unsupported", "unsupported"), (ValueError("no audio tower"), "failed")])
def test_moss_keeps_listening_through_studios_version_where_the_worker_cannot(ws, monkeypatch, result, recorded):
    monkeypatch.setattr(rm, "in_process_listens", lambda folder: True)
    m, reviewer, other, ears = listening(ws, monkeypatch, result=result)
    vid = m.install("mlx-lm", "latest", "0.31.0")
    validation = m.activate("mlx-lm", vid)                            # never refused: the bundled path still listens
    assert validation["ok"] and validation["listening"] == "bundled" and rm.active_version("mlx-lm") == vid
    assert rm.listening_result("mlx-lm", reviewer["folder"]) == recorded and not rm.listens("mlx-lm", reviewer["folder"])
    m.pin(reviewer["folder"], "mlx-lm", rm.APP)
    m.pin(reviewer["folder"], "mlx-lm", None)                         # unpinning onto it is allowed too


def test_a_library_listener_is_refused_where_it_could_not_listen(ws, monkeypatch):
    m, reviewer, other, ears = listening(ws, monkeypatch)             # no adapter: Studio's process cannot listen
    a, b = two_versions(m)
    found = rm.installs("mlx-lm")
    m.hear = ears = EarsBy({rm.python_of(found[a]["env"]): "passed", rm.python_of(found[b]["env"]): "unsupported"})
    assert m.activate("mlx-lm", a)["listening"] == "passed"           # it listens on a, through the library
    with pytest.raises(rm.KeepsListening) as refused:
        m.activate("mlx-lm", b)
    assert refused.value.folder == reviewer["folder"] and refused.value.code == "listening"
    assert refused.value.keep == a and rm.active_version("mlx-lm") == a   # the version it listens with now
    assert rm.installs("mlx-lm")[b]["listening"][rm._folder_key(reviewer["folder"])]["result"] == "unsupported"
    m.pin(reviewer["folder"], "mlx-lm", refused.value.keep)            # the way out the page offers
    assert m.activate("mlx-lm", b)["ok"] and len(ears.calls) == 2     # the Reviewer no longer moves: no second check
    assert rm.binding("mlx-lm", reviewer["folder"])["version"] == a and rm.listens("mlx-lm", reviewer["folder"])
    with pytest.raises(rm.KeepsListening):
        m.pin(reviewer["folder"], "mlx-lm", None)                    # unpinning would move it to b
    with pytest.raises(rm.KeepsListening):
        m.pin(reviewer["folder"], "mlx-lm", b)                       # cached: refused without loading it again
    with pytest.raises(rm.KeepsListening):
        m.pin(reviewer["folder"], "mlx-lm", rm.APP)                  # Studio's own process has no route for it
    assert len(ears.calls) == 2
    m.pin(other["folder"], "mlx-lm", b)                              # other models are free to move


def test_a_failed_listening_check_is_a_refusal_with_its_reason(ws, monkeypatch):
    m, reviewer, other, ears = listening(ws, monkeypatch)
    a, b = two_versions(m)
    m.activate("mlx-lm", a)
    m.hear = Ears(ValueError("audio tower missing"))
    with pytest.raises(rm.KeepsListening, match="audio tower missing"):
        m.activate("mlx-lm", b)
    assert rm.active_version("mlx-lm") == a


def test_unpinning_a_library_listener_onto_an_unchecked_version_is_refused_without_loading(ws, monkeypatch):
    m, reviewer, other, ears = listening(ws, monkeypatch)
    a, b = two_versions(m)
    m.pin(reviewer["folder"], "mlx-lm", a)                            # checked there by the pin: it listens on a
    m.activate("mlx-lm", b)                                           # the Reviewer is pinned: not checked on b
    assert len(ears.calls) == 1
    with pytest.raises(rm.KeepsListening, match="not been checked"):
        m.pin(reviewer["folder"], "mlx-lm", None)                    # a quick request never loads a model
    m.pin(reviewer["folder"], "mlx-lm", b)                            # pinning there checks it (a job)
    assert len(ears.calls) == 2 and rm.listens("mlx-lm", reviewer["folder"])
    m.pin(reviewer["folder"], "mlx-lm", None)                         # now checked on the active version: allowed
    assert rm.listens("mlx-lm", reviewer["folder"])


def test_a_reviewer_that_does_not_listen_yet_may_move_and_starts_listening(ws, monkeypatch):
    m, reviewer, other, ears = listening(ws, monkeypatch, result=ValueError("out of memory"), listens_now=False)
    vid = m.install("mlx-lm", "latest", "0.31.0")
    assert m.activate("mlx-lm", vid)["listening"] == "failed"        # text is validated; listening simply stays off
    assert not rm.listens("mlx-lm", reviewer["folder"])
    later, *_ = listening(ws, monkeypatch, result="passed", listens_now=False)
    later.pin(reviewer["folder"], "mlx-lm", vid)                      # a failure is asked again; this time it hears
    assert rm.listens("mlx-lm", reviewer["folder"])


def test_an_unsupported_answer_stands_for_that_environment(ws, monkeypatch):
    m, reviewer, other, ears = listening(ws, monkeypatch, result="unsupported", listens_now=False)
    vid = m.install("mlx-lm", "latest", "0.31.0")
    assert m.activate("mlx-lm", vid)["listening"] == "unsupported"
    m.pin(reviewer["folder"], "mlx-lm", vid)
    assert len(ears.calls) == 1 and not rm.listens("mlx-lm", reviewer["folder"])


def test_a_cancelled_listening_check_changes_nothing(ws, monkeypatch):
    m, reviewer, other, ears = listening(ws, monkeypatch, result=rm.Stopped())
    vid = m.install("mlx-lm", "latest", "0.31.0")
    with pytest.raises(rm.Stopped):
        m.activate("mlx-lm", vid)
    assert rm.active_version("mlx-lm") == rm.APP and "listening" not in rm.installs("mlx-lm")[vid]


def test_a_rollback_that_would_stop_the_listening_is_refused(ws, monkeypatch):
    m, reviewer, other, ears = listening(ws, monkeypatch)
    vid = m.install("mlx-lm", "latest", "0.31.0")
    m.activate("mlx-lm", vid)                                         # listens there now (not through an adapter)
    with pytest.raises(rm.KeepsListening) as refused:
        m.rollback("mlx-lm")                                          # back to Studio's version, which cannot listen
    assert refused.value.keep == vid and rm.active_version("mlx-lm") == vid


def test_no_listening_reviewer_means_no_restriction(ws, monkeypatch):
    reviewer = model(ws, "text-reviewer", QWEN, roles=["reviewer"])
    m = manager(FakeUV(latest_lock()), probe_for("0.31.0"), [reviewer], listener=lambda: None)
    vid = m.install("mlx-lm", "latest", "0.31.0")
    assert m.activate("mlx-lm", vid)["ok"]


def test_the_listener_is_found_by_capability(ws, monkeypatch):
    from kakapo import llm

    folder = ws / "ws" / "models" / "any-name"
    monkeypatch.setattr(rm.config, "reviewer_path", lambda: folder)
    monkeypatch.setattr(llm, "can_listen", lambda path: Path(path) == folder)
    assert rm.current_listener() == rm._folder_key(folder)
    monkeypatch.setattr(llm, "can_listen", lambda path: False)       # a text-only Reviewer listens to nothing
    assert rm.current_listener() is None
    monkeypatch.setattr(rm.config, "reviewer_path", lambda: None)
    assert rm.current_listener() is None


def test_runtimes_api_explains_a_refused_switch_and_marks_the_listener(ws, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from kakapo.studio import runtimes_api

    m, reviewer, other, ears = listening(ws, monkeypatch)            # listens through the library on a
    a, vid = two_versions(m)
    m.activate("mlx-lm", a)
    found = rm.installs("mlx-lm")
    ears = EarsBy({rm.python_of(found[a]["env"]): "passed", rm.python_of(found[vid]["env"]): "unsupported"})
    monkeypatch.setattr(rm, "current_listener", lambda: rm._folder_key(reviewer["folder"]))
    monkeypatch.setattr(rm, "chat_models", lambda: [reviewer, other])

    def make():
        made = manager(FakeUV(), m.probe, [reviewer, other], hear=ears, listener=rm.current_listener,
                       reviewer=rm.current_listener)
        return made
    app = FastAPI()
    runtimes_api.mount(app, make=make)
    client = TestClient(app)

    def wait():
        for _ in range(500):
            job = client.get("/api/runtimes/job").json()
            if job["state"] != "running":
                return job
            time.sleep(0.01)
        raise AssertionError("the job did not finish")

    client.post("/api/runtimes/activate", json={"runtime": "mlx-lm", "version": vid})
    refused = wait()
    assert refused["state"] == "error" and refused["code"] == "listening"
    assert refused["folder"] == reviewer["folder"] and refused["label"] == "audio-reviewer" and refused["keep"] == a
    listing = client.get("/api/runtimes").json()
    assert listing["listener"] == {"folder": reviewer["folder"], "label": "audio-reviewer"}
    users = [u for v in next(r for r in listing["runtimes"] if r["id"] == "mlx-lm")["versions"] for u in v["models"]]
    assert any(u["listens"] for u in users) and not any(u["listens"] for u in users if u["label"] == "other")
    heard = next(u for u in users if u["listens"])
    assert heard["hears"] == [a] and not heard["bundled"]             # the page offers only moves that keep it listening
    client.post("/api/runtimes/pin", json={"runtime": "mlx-lm", "folder": reviewer["folder"], "version": refused["keep"]})
    assert wait()["state"] == "done"
    assert client.post("/api/runtimes/retry").status_code == 400     # the pin finished: nothing to retry
    client.post("/api/runtimes/activate", json={"runtime": "mlx-lm", "version": vid})
    assert wait()["state"] == "done" and rm.active_version("mlx-lm") == vid
    assert client.post("/api/runtimes/pin", json={"runtime": "mlx-lm", "folder": reviewer["folder"],
                                                  "version": None}).status_code == 400


# ---------------------------------------------------------------------------------------------------- UI feedback

def test_job_results_name_the_version_and_stale_results_are_cleared(ws):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from kakapo.studio import runtimes_api

    qwen = model(ws, "qwen", QWEN)
    app = FastAPI()
    runtimes_api.mount(app, make=lambda: manager(FakeUV(latest_lock()), probe_for("0.31.0"), [qwen]))
    client = TestClient(app)

    def wait():
        for _ in range(500):
            job = client.get("/api/runtimes/job").json()
            if job["state"] != "running":
                return job
            time.sleep(0.01)
        raise AssertionError("the job did not finish")

    client.post("/api/runtimes/install", json={"runtime": "mlx-lm", "channel": "latest", "version": "0.31.0",
                                               "activate": True})
    switched = wait()
    assert switched["result"]["version"] == "latest-0.31.0" and switched["result"]["label"] == "0.31.0"
    assert switched["result"]["validation"]["inference"] == "passed"
    client.post("/api/runtimes/rollback", json={"runtime": "mlx-lm"})
    back = wait()
    assert back["kind"] == "rollback" and back["result"]["version"] == rm.APP and back["result"]["label"] == "0.30.0"
    # each later change forgets the finished job, so its result is never shown as current
    removed = client.post("/api/runtimes/remove", json={"runtime": "mlx-lm", "version": "latest-0.31.0"}).json()
    assert removed["job"]["state"] == "idle" and client.get("/api/runtimes").json()["job"]["state"] == "idle"
    client.post("/api/runtimes/install", json={"runtime": "mlx-lm", "channel": "latest", "version": "0.31.0"})
    installed = wait()
    assert installed["result"] == {"version": "latest-0.31.0", "label": "0.31.0"}   # installed only: no validation
    assert client.post("/api/runtimes/check", json={"runtime": "mlx-lm"}).json()["job"]["state"] == "idle"
    client.post("/api/runtimes/activate", json={"runtime": "mlx-lm", "version": "latest-0.31.0"})
    assert wait()["state"] == "done"
    probed = client.post("/api/runtimes/probe", json={"runtime": "mlx-lm", "version": "latest-0.31.0"}).json()
    assert probed["job"]["state"] == "idle"


def test_a_switch_with_no_local_model_reports_only_the_environment_check(ws):
    m, vid = installed(ws, [])
    validation = m.activate("mlx-lm", vid)
    assert validation["ok"] and validation["inference"] == "no local model" and validation["tools"] == "not tested"


# ---------------------------------------------------------------------------------------------------- one recommended action

def entry_of(runtime, models=()):
    return next(r for r in rm.view(list(models))["runtimes"] if r["id"] == runtime)


def verified(monkeypatch, version):
    """A stable pin (verified with this Studio) of MLX-LM at `version`."""
    item = {"id": f"stable-{version}", "label": version, "lock": "chat-mlx-vlm.txt", "verified": "2026-12-19",
            "entry": {"version": version, "hashes": [DIGEST]}}
    real = rm.stable_versions
    monkeypatch.setattr(rm, "stable_versions", lambda runtime: [dict(item)] if runtime == "mlx-lm" else real(runtime))
    return item["id"]


def test_nothing_running_recommends_installing_the_verified_version(ws):
    rec = entry_of("mlx-vlm")["recommended"]
    stable = rm.stable_versions("mlx-vlm")[0]
    assert rec == {"action": "install", "version": stable["id"], "label": stable["label"], "installed": False}
    for runtime in ("mlx-audio", "transformers"):                    # plugin runtimes: the same, from their plugin
        stable = rm.stable_versions(runtime)[0]
        assert entry_of(runtime)["recommended"] == {"action": "install", "version": stable["id"],
                                                     "label": stable["label"], "installed": False}


def test_update_is_recommended_only_for_a_newer_verified_version(ws, monkeypatch):
    sid = verified(monkeypatch, "0.31.0")                            # Studio's own MLX-LM is 0.30.0 here
    assert entry_of("mlx-lm")["recommended"] == {"action": "update", "version": sid, "label": "0.31.0", "from": "0.30.0",
                                                 "installed": False}
    monkeypatch.setattr(rm, "app_version", lambda runtime: "0.32.3.dev27+g7b35ab571" if runtime == "mlx-lm" else None)
    assert entry_of("mlx-lm")["recommended"]["action"] == "check"   # never a downgrade, even from a dev build
    monkeypatch.setattr(rm, "app_version", lambda runtime: "0.31.0" if runtime == "mlx-lm" else None)
    assert entry_of("mlx-lm")["recommended"]["action"] == "check"   # the same version is not an update


def test_update_is_not_recommended_when_it_failed_or_would_strand_a_role_model(ws, monkeypatch):
    sid = verified(monkeypatch, "0.31.0")
    qwen = model(ws, "qwen", QWEN, roles=["llm"])
    state = rm.load_state()
    state["probes"]["mlx-lm"] = {sid: {rm.config_digest(QWEN): {"architecture": False, "quantization": None}}}
    rm.save_state(state)
    assert entry_of("mlx-lm", [qwen])["recommended"]["action"] == "check"
    state["probes"]["mlx-lm"] = {}
    env = ready_env(ws / "runtimes" / "envs" / "s")
    state["installs"]["mlx-lm"] = {sid: {"channel": "stable", "label": "0.31.0", "env": str(env), "version": "0.31.0",
                                         "validation": {"ok": False, "error": "no tool call"}}}
    rm.save_state(state)
    assert entry_of("mlx-lm", [qwen])["recommended"]["action"] == "check"
    state["installs"]["mlx-lm"][sid]["validation"] = {"ok": True}
    rm.save_state(state)
    assert entry_of("mlx-lm", [qwen])["recommended"]["action"] == "update"


def test_upstream_releases_are_counted_but_never_recommended(ws):
    m = manager(FakeUV(), probe_for("0.31.0"))
    m.check("mlx-lm")                                                 # 0.31.0 and 0.30.1 upstream; 0.30.0 in use
    rec = entry_of("mlx-lm")["recommended"]
    assert rec == {"action": "check", "upstream_newer": 2}


def test_rollback_target_is_listed_after_a_switch(ws):
    m, vid = installed(ws, [model(ws, "qwen", QWEN)])
    assert entry_of("mlx-lm")["previous"] is None
    m.activate("mlx-lm", vid)
    assert entry_of("mlx-lm")["previous"] == {"id": rm.APP, "label": "0.30.0"}
    m.rollback("mlx-lm")
    assert entry_of("mlx-lm")["previous"] is None


def test_an_installed_but_unused_recommended_version_is_used_not_reinstalled(ws):
    """The review's case: Stable MLX-VLM installed on a clean machine stays inactive; the row offers to use it."""
    vlm = model(ws, "vlm", VLM, roles=["llm"], runtime="mlx-vlm")
    stable = rm.stable_versions("mlx-vlm")[0]
    uv = FakeUV()
    m = manager(uv, probe_for(**rm._expect(stable["entry"]), supports=("minicpm5_moe",)), [vlm])
    m.install("mlx-vlm", "stable")
    built = len(uv.calls)
    entry = entry_of("mlx-vlm", [vlm])
    assert entry["active"] is None and [v["id"] for v in entry["versions"]] == [stable["id"]]
    assert entry["recommended"] == {"action": "use", "version": stable["id"], "label": stable["label"], "installed": True}
    m.activate("mlx-vlm", entry["recommended"]["version"])         # what the button does: activate, validated
    assert len(uv.calls) == built and rm.active_version("mlx-vlm") == stable["id"]
    assert entry_of("mlx-vlm", [vlm])["recommended"]["action"] == "check"


def test_an_installed_update_target_is_activated_not_reinstalled(ws, monkeypatch):
    sid = verified(monkeypatch, "0.31.0")
    env = ready_env(ws / "runtimes" / "envs" / "s")
    state = rm.load_state()
    state["installs"]["mlx-lm"] = {sid: {"channel": "stable", "label": "0.31.0", "env": str(env), "version": "0.31.0"}}
    rm.save_state(state)
    assert entry_of("mlx-lm")["recommended"] == {"action": "update", "version": sid, "label": "0.31.0", "from": "0.30.0",
                                                 "installed": True}


def test_other_installed_versions_stay_opt_in(ws):
    m = manager(FakeUV(latest_lock(package="mlx-vlm")), probe_for("0.31.0"))
    m.install("mlx-vlm", "latest", "0.31.0")                         # installed by hand, not the recommended pin
    rec = entry_of("mlx-vlm")["recommended"]
    assert rec["action"] == "install" and rec["version"] == rm.stable_versions("mlx-vlm")[0]["id"]
    assert rm.active_version("mlx-vlm") is None


# ---------------------------------------------------------------------------------------------------- plugin runtimes
# MLX Audio and Transformers through the same manager: their provider plugin's variant locks are the stable versions,
# its worker validates a candidate (runtime_plugins, here a stand-in), and nothing chat-only applies to them.

def plugin_manager(uv, probe, models=(), validate=None, in_use=None, changes=None):
    calls = [] if changes is None else changes
    seen = []

    def check(runtime, python, folder, stopped):
        seen.append((runtime, Path(python), folder))
        return validate(runtime, python, folder, stopped) if validate else {
            "inference": "model loaded" if folder else "worker checked", "tools": "not applicable",
            "model": Path(folder).name if folder else ""}

    m = rm.Manager(run=uv, sources=FakeSources(), probe=probe, models=lambda: [],
                   smoke=lambda *a: pytest.fail("a chat check ran on a plugin runtime"), on_change=calls.append,
                   listener=lambda: None, plugin_models=lambda runtime: [dict(x) for x in models if x["runtime"] == runtime],
                   validate=check, in_use=in_use or (lambda env: False))
    m.seen = seen
    return m


def speech(tmp_path, name, runtime="mlx-audio", ready=True):
    folder = tmp_path / "ws" / "models" / name
    folder.mkdir(parents=True, exist_ok=True)
    return {"folder": str(folder), "label": name, "roles": [], "runtime": runtime, "ready": ready}


AUDIO = "0.6.10"


def test_plugin_runtimes_use_their_plugins_own_locks_per_build(ws, monkeypatch):
    audio, = rm.stable_versions("mlx-audio")
    assert (audio["id"], audio["variant"], audio["backend"]) == (f"stable-{AUDIO}-mlx", "mlx", "mlx")
    assert Path(audio["path"]).parts[-3:] == ("kakapo.mlx-audio", "locks", "mlx.txt")   # read where it is
    tf, = rm.stable_versions("transformers")
    assert tf["id"].endswith("-cpu") and tf["backend"] == "cpu"                              # a Mac: PyTorch's MPS build
    from kakapo.runtime import manifest_rules

    monkeypatch.setattr(manifest_rules, "current_platform", lambda: "linux-x86_64")
    monkeypatch.setattr(rm, "host_backends", lambda: ("cuda", "cpu"))                       # Linux with an NVIDIA GPU
    assert [v["id"].rsplit("-", 1)[1] for v in rm.stable_versions("transformers")] == ["cuda"]
    assert not rm.available("mlx-audio")
    monkeypatch.setattr(rm, "host_backends", lambda: ("cpu",))                              # Linux without one
    assert rm.stable_versions("transformers") == [] and not rm.available("transformers")


@pytest.mark.parametrize("backends", [("cuda", "cpu"), ("cpu",)])
def test_windows_says_transformers_comes_with_its_models(ws, monkeypatch, backends):
    from kakapo.runtime import manifest_rules

    monkeypatch.setattr(manifest_rules, "current_platform", lambda: "windows-x86_64")
    monkeypatch.setattr(rm, "host_backends", lambda: backends)
    monkeypatch.setattr(rm, "plugin_versions", lambda runtime: {"5.1.0": ["A voice"]} if runtime == "transformers" else {})
    monkeypatch.setenv("KAKAPO_PREVIEW_BUILDS", "1")
    row = {r["id"]: r for r in rm.view(models=[])["runtimes"]}
    tf = row["transformers"]
    assert (tf["available"], tf["manage"], tf["recommended"], tf["reason"]) == (True, False, None, rm.WITH_MODELS)
    assert [(v["label"], v["models"][0]["label"], v["removable"]) for v in tf["versions"]] == [("5.1.0", "A voice", False)]
    assert not rm.manageable("transformers")  # no channel installs a version of its own here
    assert not row["mlx-audio"]["available"] and not row["mlx-lm"]["available"]
    monkeypatch.setenv("KAKAPO_PREVIEW_BUILDS", "0")
    assert not {r["id"]: r for r in rm.view(models=[])["runtimes"]}["transformers"]["available"]


def test_a_lock_may_name_pytorchs_own_wheels_and_no_other_address():
    url = "https://download.pytorch.org/whl/cu132/torch-2.15.0%2Bcu132-cp313-cp313-win_amd64.whl"
    good = f"    --hash=sha256:{'a' * 64}\n"
    assert rm.parse_lock(f"torch @ {url} \\\n{good}")["torch"] == {"version": "2.15.0", "hashes": ["a" * 64]}
    for line in (f"torch @ {url}\n", f"numpy @ {url} \\\n{good}", f"torch @ {url.replace('https', 'http', 1)} \\\n{good}",
                 f"torch @ {url.replace('pytorch.org', 'pytorch.org.example.com')} \\\n{good}",
                 f"torch @ {url.replace('whl/cu132/', 'whl/cu132/../../x/')} \\\n{good}"):
        with pytest.raises(rm.LockRejected):
            rm.parse_lock(line)


def test_a_build_that_is_no_longer_a_preview_has_its_versions_managed(ws, monkeypatch):
    """The provider's builds decide, on every system: no list of platforms is kept beside them."""
    from dataclasses import replace

    from kakapo.runtime import manifest_rules

    monkeypatch.setattr(manifest_rules, "current_platform", lambda: "windows-x86_64")
    monkeypatch.setattr(rm, "host_backends", lambda: ("cuda", "cpu"))
    assert not rm.manageable("transformers") and rm.set_up_with_models("transformers")
    folder, m = rm._provider(rm.CATALOG["transformers"]["plugin"])
    tested = replace(m, variants=tuple(replace(v, preview=False) for v in m.variants))
    monkeypatch.setattr(rm, "_provider", lambda plugin: (folder, tested))
    assert rm.manageable("transformers") and not rm.set_up_with_models("transformers")
    assert rm.stable_versions("transformers")[0]["backend"] == "cuda"
    assert not any("platforms" in x for x in rm.CATALOG.values() if x["uses"] == "plugins")


def test_an_environments_packages_are_found_on_every_system(tmp_path):
    mac, windows = tmp_path / "mac/lib/python3.13/site-packages", tmp_path / "windows/Lib/site-packages"
    for folder in (mac, windows):
        folder.mkdir(parents=True)
    assert rm._site_packages(tmp_path / "mac") == [mac]
    assert [p.samefile(windows) for p in rm._site_packages(tmp_path / "windows")] == [True]
    assert rm._site_packages(tmp_path / "none") == []


def test_cuda_is_assumed_only_where_there_is_an_nvidia_gpu(monkeypatch):
    monkeypatch.delenv("KAKAPO_BACKEND", raising=False)
    monkeypatch.setattr(rm.config, "apple_silicon", lambda: False)
    monkeypatch.setattr(rm.config, "nvidia_gpus", lambda: ())
    assert rm.host_backends() == ("cpu",)
    monkeypatch.setattr(rm.config, "nvidia_gpus", lambda: ({"name": "GPU", "vram_gb": 24, "driver": "1"},))
    assert rm.host_backends() == ("cuda", "cpu")
    monkeypatch.setattr(rm.config, "apple_silicon", lambda: True)
    assert rm.host_backends() == ("mlx", "cpu")
    monkeypatch.setenv("KAKAPO_BACKEND", "cpu")
    assert rm.host_backends() == ("cpu",)


def test_latest_resolves_with_the_workers_dependencies(ws):
    uv = FakeUV(latest_lock("0.31.0", package="mlx-audio"))
    m = plugin_manager(uv, probe_for("0.31.0"))
    vid = m.install("mlx-audio", "latest", "0.31.0")
    assert vid == "latest-0.31.0-mlx" and rm.installs("mlx-audio")[vid]["variant"] == "mlx"
    tf = rm.worker_requirements("transformers", rm.stable_versions("transformers")[0])
    assert tf[0] == "" and "torch==2.15.0" in tf[1] and not any(x.startswith("transformers") for x in tf[1])
    assert rm.worker_requirements("mlx-audio", rm.stable_versions("mlx-audio")[0]) == ("[tts,stt]", [])


def test_the_library_keeps_its_extras_upstream(ws, monkeypatch):
    seen = {}
    real = rm.Manager._compile

    def spy(self, runtime, line, stopped, say):
        seen["line"] = line
        return real(self, runtime, line, stopped, say)

    monkeypatch.setattr(rm.Manager, "_compile", spy)
    plugin_manager(FakeUV(latest_lock("0.31.0", package="mlx-audio")), probe_for("0.31.0")).plan("mlx-audio", "latest", "0.31.0")
    assert seen["line"] == "mlx-audio[tts,stt]==0.31.0"


def test_a_plugin_version_is_validated_by_its_worker_on_a_ready_model(ws):
    ready, waiting = speech(ws, "kokoro"), speech(ws, "unfetched", ready=False)
    changes = []
    m = plugin_manager(FakeUV(), probe_for(AUDIO), [ready, waiting], changes=changes)
    vid = m.install("mlx-audio", "stable")
    assert rm.active_version("mlx-audio") is None                      # installing never activates
    validation = m.activate("mlx-audio", vid)
    assert m.seen == [("mlx-audio", rm.python_of(rm.installs("mlx-audio")[vid]["env"]), ready["folder"])]
    assert validation["inference"] == "model loaded" and validation["tools"] == "not applicable"
    assert rm.binding("mlx-audio", ready["folder"])["python"] == rm.python_of(rm.installs("mlx-audio")[vid]["env"])
    assert changes == ["mlx-audio"]


def test_without_a_ready_model_the_worker_protocol_is_checked(ws):
    m = plugin_manager(FakeUV(), probe_for(AUDIO), [speech(ws, "unfetched", ready=False)])
    m.activate("mlx-audio", m.install("mlx-audio", "stable"))
    assert m.seen[0][2] is None


def test_a_failed_worker_check_changes_nothing(ws):
    def broken(*a):
        raise ValueError("The worker did not report the expected model and operations.")

    m = plugin_manager(FakeUV(), probe_for(AUDIO), [speech(ws, "kokoro")], validate=broken)
    vid = m.install("mlx-audio", "stable")
    with pytest.raises(ValueError, match="Validation failed on kokoro.*unchanged"):
        m.activate("mlx-audio", vid)
    assert rm.active_version("mlx-audio") is None and rm.binding("mlx-audio") is None
    assert rm.installs("mlx-audio")[vid]["validation"]["ok"] is False


def test_the_first_switch_rolls_back_to_the_plugins_own_environment(ws):
    m = plugin_manager(FakeUV(latest_lock("0.31.0", package="mlx-audio")), probe_for("0.31.0"), [speech(ws, "kokoro")])
    m.activate("mlx-audio", m.install("mlx-audio", "latest", "0.31.0"))
    previous = entry_of("mlx-audio")["previous"]
    assert previous == {"id": rm.DEFAULT, "label": AUDIO, "default": True}
    result = m.rollback("mlx-audio")
    assert result["default"] and rm.active_version("mlx-audio") is None and rm.binding("mlx-audio") is None
    assert entry_of("mlx-audio")["previous"] is None
    with pytest.raises(ValueError, match="no earlier version"):
        m.rollback("mlx-audio")


def test_another_computers_build_is_never_offered_or_run(ws):
    env = ready_env(ws / "runtimes" / "envs" / "cuda")
    state = rm.load_state()
    state["installs"]["transformers"] = {
        "latest-5.30.0-cuda": {"channel": "latest", "label": "5.30.0", "env": str(env), "version": "5.30.0",
                               "variant": "cuda", "backend": "cuda"},
        "latest-5.29.0": {"channel": "latest", "label": "5.29.0", "env": str(env), "version": "5.29.0"}}
    state["active"]["transformers"] = "latest-5.30.0-cuda"
    state["history"]["transformers"] = ["latest-5.29.0"]
    rm.save_state(state)
    assert rm.installs("transformers") == {} and rm.binding("transformers") is None
    assert entry_of("transformers")["previous"] is None                # no rollback into another build either


def test_the_plugins_own_environment_is_adopted_with_its_python(ws):
    from kakapo.runtime import setup

    item, = rm.stable_versions("mlx-audio")
    folder, m = rm._provider("kakapo.mlx-audio")
    variant = next(v for v in m.variants if v.name == item["variant"])
    shared = ws / "ws" / "work" / "envs" / f"{setup.LOCK_ENV}{setup.lock_key(SimpleNamespace(id=m.id, variant=variant, code_folder=str(folder)))}"
    (shared / "bin").mkdir(parents=True)
    (shared / "bin/python").write_text("")
    (shared / setup.DONE).write_text("")
    found = rm.installs("mlx-audio")
    assert found[item["id"]]["plugin_env"] and found[item["id"]]["source"] == "plugin"
    assert rm.active_version("mlx-audio") == item["id"]                # what ran before: no "Not installed"
    assert rm.binding("mlx-audio", "/any/new/model")["python"] == shared.resolve() / "bin/python"
    assert "plugin's own" in rm.Manager().removable("mlx-audio", item["id"])
    uv = FakeUV()
    assert plugin_manager(uv, probe_for(AUDIO)).install("mlx-audio", "stable") == item["id"]
    assert not [c for c in uv.calls if "venv" in c]                     # used where it is, never rebuilt


def test_a_plugin_model_pin_is_validated_by_the_worker(ws):
    kokoro = speech(ws, "kokoro")
    calls = []

    def flaky(runtime, python, folder, stopped):
        calls.append(folder)
        raise ValueError("load failed")

    m = plugin_manager(FakeUV(latest_lock("0.31.0", package="mlx-audio")), probe_for("0.31.0"), [kokoro], validate=flaky)
    vid = m.install("mlx-audio", "latest", "0.31.0")
    with pytest.raises(ValueError, match="keeps the version it had"):
        m.pin(kokoro["folder"], "mlx-audio", vid)
    assert calls == [kokoro["folder"]] and rm.pinned(kokoro["folder"]) == {}
    good = plugin_manager(FakeUV(), probe_for("0.31.0"), [kokoro])
    good.pin(kokoro["folder"], "mlx-audio", vid)
    assert rm.binding("mlx-audio", kokoro["folder"])["version"] == vid


def test_a_version_a_worker_runs_from_is_not_removed(ws):
    busy = {"on": True}
    m = plugin_manager(FakeUV(latest_lock("0.31.0", package="mlx-audio")), probe_for("0.31.0"),
                       in_use=lambda env: busy["on"])
    vid = m.install("mlx-audio", "latest", "0.31.0")
    with pytest.raises(ValueError, match="running a model now"):
        m.remove("mlx-audio", vid)
    busy["on"] = False
    m.remove("mlx-audio", vid)
    assert vid not in rm.installs("mlx-audio")


def test_nothing_chat_applies_to_plugin_runtimes(ws):
    probe = probe_for(AUDIO)
    m = plugin_manager(FakeUV(), probe, [speech(ws, "kokoro")])
    m.activate("mlx-audio", m.install("mlx-audio", "stable"))
    assert all(not req.get("configs") for _, req in probe.seen)
    assert probe.seen[0][1]["requires"] == ["mlx_audio.tts", "mlx_audio.stt"]       # the worker's imports, verified


def test_a_candidate_without_the_workers_imports_is_refused(ws):
    def probe(python, request):
        return {"version": "5.27.0", "python": "3.13.0", "packages": [],
                "imports": {n: n != "transformers.pipelines" for n in request["requires"]}}

    with pytest.raises(ValueError, match="cannot import transformers.pipelines"):
        plugin_manager(FakeUV(), probe).install("transformers", "stable")
    assert rm.installs("transformers") == {}
    assert all(o["runtime"] in rm.chat_runtimes() for o in manager(FakeUV(), probe_for()).offers(NEW))
    assert rm.supported_by_active(QWEN).keys() <= set(rm.chat_runtimes())


def test_uninstall_active_runtime_clears_pins_and_preserves_shared_files_until_last_user(ws, monkeypatch):
    monkeypatch.setattr(rm, "app_version", lambda runtime: None)
    commit = rm.stable_versions("mlx-lm")[0]["entry"]["commit"]
    lm = manager(FakeUV(), probe_for("0.32.3", commit=commit))
    vlm = manager(FakeUV(), probe_for("0.8.5"))
    a = lm.install("mlx-lm", "stable")
    b = vlm.install("mlx-vlm", "stable")
    env = Path(rm.installs("mlx-lm")[a]["env"])
    assert str(env) == rm.installs("mlx-vlm")[b]["env"]
    lm.activate("mlx-lm", a)
    state = rm.load_state()
    state["pins"]["model"] = {"mlx-lm": a, "mlx-vlm": b}
    rm.save_state(state)
    with pytest.raises(ValueError, match="running"):
        lm.uninstall("mlx-lm", [a], loaded_env=env)
    with pytest.raises(ValueError, match="changed"):
        lm.uninstall("mlx-lm", ["old"])
    assert rm.active_version("mlx-lm") == a
    lm.uninstall("mlx-lm", [a])
    assert not rm.installs("mlx-lm") and rm.env_ready(env)
    assert rm.load_state()["pins"] == {"model": {"mlx-vlm": b}}
    with pytest.raises(chat_runtimes.NeedsSetup):
        chat_runtimes.worker_python("mlx-lm")
    vlm.uninstall("mlx-vlm", [b])
    assert not env.exists() and not rm.installs("mlx-vlm")
    chat_runtimes.prepare("mlx-lm", lambda: False, lm)
    assert chat_runtimes.worker_python("mlx-lm").exists()


def test_whole_uninstall_only_deletes_a_shared_legacy_environment_once(ws, monkeypatch):
    monkeypatch.setattr(rm, "app_version", lambda runtime: None)
    env = legacy(ws)
    m = manager(FakeUV(), probe_for())
    for runtime in ["mlx-lm", "mlx-vlm"]:
        assert env.is_dir()
        m.uninstall(runtime, list(rm.installs(runtime)))
        assert not rm.installs(runtime)
    assert not env.exists()


def test_program_releases_skip_special_builds_and_previews():
    source = runtime_sources.Sources(lambda url: [
        {"tag_name": "v0.9.8-mr3-acemusic"}, {"tag_name": "v1.0.0", "prerelease": True},
        {"tag_name": "v2.0.0", "draft": True}, {"tag_name": "v0.9.8"}, {"tag_name": "v0.10.0"}])
    assert source.latest_tag("org/project") == "0.10.0"
    with pytest.raises(runtime_sources.SourceError):
        source.latest_tag("../other/path")
