"""Adding a model is adding a folder, all the way to running it: `kakapo plugins add | setup | list | remove | check`
and runtime/setup.py, on sdk/template and sdk/examples/split-stub copied into a temporary workspace.

Nothing is installed or downloaded: the environment maker is a stand-in (its "environment" is a bin/python linked to this
interpreter) and so is the downloader (it writes a small file)."""
import io
import os
import re
import shutil
import sys
import threading
import tomllib
import unittest
import wave
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest import mock

from kakapo import config, models
from kakapo.runtime import lockfiles, plugins_cli
from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg
from kakapo.runtime import setup as su
from tests.helpers import WorkspaceCase

REPO = Path(__file__).resolve().parents[1]
SDK = REPO / "sdk"
HAVE_TOML = mf.tomllib is not None

# The core's manifest reader asks every non-remote variant for at least one [[variant.weights]]; the template lists none
# (its comment shows one). The copies get one, which the stand-in downloader then "fetches".
WEIGHTS = '''[[variant.weights]]
name = "main"
source = "huggingface"
repo = "example/tone-weights"
size_mb = 1
'''


def copy_plugin(src, dest_root, name=None, lock=None, licence=""):
    """A copy of an SDK plugin folder outside the source tree, with one weights entry added. licence: lines added to its
    [licence] table."""
    dest = Path(dest_root) / (name or Path(src).name)
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns("__pycache__"))
    toml = dest / "plugin.toml"
    text = toml.read_text(encoding="utf-8")
    if "[[variant.weights]]\n" not in text.replace("# [[variant.weights]]", ""):
        text = text.replace("\n[[op]]", "\n" + WEIGHTS + "\n[[op]]", 1)
    if licence:
        text = text.replace("\n[licence]", "\n[licence]\n" + licence.strip("\n"), 1)
    toml.write_text(text, encoding="utf-8")
    if lock is not None:
        (dest / "locks" / "cpu-py313.txt").write_text(lock, encoding="utf-8")
    return dest


class StandIns:
    """The environment maker and the downloader the tests use, with a record of what they were asked."""

    def __init__(self, stop_after_venv=None):
        self.commands, self.fetched = [], []
        self.stop_after_venv = stop_after_venv  # a threading.Event set once the venv is made: a stop half-way

    def run(self, cmd, should_stop=None):
        self.commands.append(list(cmd))
        if cmd[1] == "venv":
            venv = Path(cmd[-1])
            (venv / "bin").mkdir(parents=True, exist_ok=True)
            os.symlink(sys.executable, venv / "bin" / "python")
            if self.stop_after_venv is not None:
                self.stop_after_venv.set()
        elif cmd[1] == "pip" and "--no-deps" in cmd:
            if any("no-such-package" in x for x in cmd):
                raise RuntimeError("Resolved nothing\n  Because no-such-package was not found in the package registry, the requirements are unsatisfiable.")
        elif cmd[1] == "pip":
            lock = Path(cmd[cmd.index("-r") + 1]).read_text()
            if "no-such-package" in lock:
                raise RuntimeError("Resolved nothing\n  Because no-such-package was not found in the package registry, the requirements are unsatisfiable.")

    def fetch(self, w, folder, should_stop=None):
        self.fetched.append((w.name, w.repo, str(folder)))
        Path(folder, "weights.bin").write_bytes(b"\0" * 2048)


def tree(root):
    """Every file under root with its size and time, to show nothing changed."""
    out = {}
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in files:
            if f.endswith(".pyc"):
                continue
            p = os.path.join(dirpath, f)
            st = os.stat(p)
            out[p] = (st.st_size, st.st_mtime_ns)
    return out


@unittest.skipUnless(HAVE_TOML, "needs tomllib (Python 3.11+) or tomli")
class SetupCase(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.elsewhere = Path(self.ws) / "elsewhere"
        self.elsewhere.mkdir()

    def cli(self, *argv, stand=None):
        stand = stand or StandIns()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = plugins_cli.main(list(argv), run=stand.run, fetch=stand.fetch)
        return code, out.getvalue(), err.getvalue()

    def plugin(self, pid):
        return rg.load(workspace=self.ws).get(pid)

    def env(self, pid):
        return Path(self.ws) / "work/envs" / f"{pid}-cpu"

    def weights(self, pid, name="main"):
        return Path(self.ws) / "work/models/plugins" / pid / name


class Setup(SetupCase):
    def test_the_whole_path_on_the_template(self):
        # an older manifest that still says `acceptance = true` is read as before: the studio asks nothing of it
        src = copy_plugin(SDK / "template", self.elsewhere, licence="acceptance = true")
        code, out, _ = self.cli("add", str(src))
        self.assertEqual(code, 0, out)
        self.assertIn("plugins setup example.tone", out)
        p = self.plugin("example.tone")
        self.assertEqual(p.source, "installed")

        st = su.state(p, self.ws)
        self.assertFalse(st["ready"])
        self.assertFalse(st["environment"]["ready"])
        self.assertEqual(st["environment"]["path"], str(self.env("example.tone")))
        self.assertEqual([(w["name"], w["present"]) for w in st["weights"]], [("main", False)])
        self.assertEqual(st["missing_mb"], 1)
        self.assertNotIn("licence", st)  # nothing to accept: the licence is shown, never agreed to here
        self.assertIn("its environment is made and 1 MB is downloaded", st["next"]["en"])
        self.assertNotIn("accept", st["next"]["en"])

        stand = StandIns()
        seen = []
        r = su.set_up(p, self.ws, progress=lambda f, s: seen.append((f, s)), run=stand.run, fetch=stand.fetch)
        venv = self.env("example.tone")
        made = su.shared_env_dir(p, self.ws)  # the environment of its lock; the plugin's own path is a link to it
        self.assertEqual(made.name, "lock-" + su.lock_key(p))
        self.assertEqual(stand.commands[0][1:], ["venv", "--allow-existing", "--python", "3.13", str(made)])
        self.assertTrue(venv.is_symlink())
        self.assertEqual(venv.resolve(), made.resolve())
        self.assertEqual(len(stand.commands), 1)  # the template's lock pins nothing: no install step
        self.assertEqual(stand.fetched, [("main", "example/tone-weights", str(self.weights("example.tone")))])
        fracs = [f for f, _ in seen]
        self.assertEqual(fracs, sorted(fracs))
        self.assertEqual(seen[-1], (1.0, "ready"))
        self.assertIn("making its environment", [s for _, s in seen])
        self.assertIn("downloading main", [s for _, s in seen])
        self.assertIn("starting the worker", [s for _, s in seen])

        # the check: the worker started and answered describe
        self.assertEqual(r["describe"]["plugin"], "example.tone@1.0.0")
        self.assertEqual(r["describe"]["variant"], "cpu")
        self.assertEqual(r["describe"]["ops"], ["speak/1"])
        self.assertFalse(r["describe"]["loaded"])
        self.assertIn("answered as example.tone@1.0.0, variant cpu, serving speak/1", r["said"]["en"])

        st = r["state"]
        self.assertTrue(st["ready"], st)
        self.assertEqual(st["missing_mb"], 0)
        self.assertEqual(st["next"]["en"], "Tone (template) is ready to use.")
        self.assertTrue((venv / models.DONE_MARK).exists())
        self.assertEqual(su.weights_paths(p, self.ws), {"main": str(self.weights("example.tone"))})

        code, out, _ = self.cli("list")
        line = next(x for x in out.splitlines() if x.startswith("example.tone"))
        self.assertIn("ready", line)
        self.assertIn("installed", line)

        code, out, _ = self.cli("remove", "example.tone")
        self.assertEqual(code, 0)
        self.assertIn("also deleted", out)
        self.assertFalse(venv.exists())
        self.assertFalse((Path(self.ws) / "work/models/plugins/example.tone").exists())
        self.assertFalse((Path(self.ws) / "work/plugins/example.tone").exists())
        self.assertTrue((Path(self.ws) / "work/models").is_dir())  # nothing else went
        self.assertFalse((Path(self.ws) / "work/plugin_licences.json").exists())  # no record of an acceptance is kept

    def test_split_stub_sets_up_too(self):
        src = copy_plugin(SDK / "examples/split-stub", self.elsewhere)
        self.assertEqual(self.cli("add", str(src))[0], 0)
        p = self.plugin("example.split-stub")
        stand = StandIns()
        r = su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch)
        self.assertEqual(r["describe"]["ops"], ["separate/1"])
        self.assertTrue(r["state"]["ready"])
        from kakapo.runtime import discovery

        task = discovery.task(discovery.inspect(p, self.ws), "separate/1")
        self.assertEqual(task["checks"]["worker"], "checked")
        self.assertEqual(task["state"], "expected")

    def test_a_stop_half_way_leaves_nothing(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        self.cli("add", str(src))
        p = self.plugin("example.tone")
        stop = threading.Event()
        stand = StandIns(stop_after_venv=stop)
        with self.assertRaises(su.Stopped):
            su.set_up(p, self.ws, should_stop=stop.is_set, run=stand.run, fetch=stand.fetch)
        self.assertEqual(stand.commands[0][1], "venv")  # it was being made
        self.assertFalse(self.env("example.tone").exists())
        self.assertEqual(stand.fetched, [])
        self.assertFalse(su.state(p, self.ws)["environment"]["ready"])

    def test_a_stop_during_the_download_keeps_the_environment_and_resumes(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        self.cli("add", str(src))
        p = self.plugin("example.tone")
        stop = threading.Event()
        stand = StandIns()

        def fetch(w, folder, should_stop):
            Path(folder, "half.bin").write_bytes(b"\0" * 10)
            stop.set()

        with self.assertRaises(su.Stopped):
            su.set_up(p, self.ws, should_stop=stop.is_set, run=stand.run, fetch=fetch)
        st = su.state(p, self.ws)
        self.assertTrue(st["environment"]["ready"])  # complete, so kept
        self.assertFalse(st["weights"][0]["present"])  # not marked complete
        r = su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch)
        self.assertEqual(len([c for c in stand.commands if c[1] == "venv"]), 1)  # not made again
        self.assertTrue(r["state"]["ready"])

    def test_a_failing_lock_leaves_nothing(self):
        src = copy_plugin(SDK / "template", self.elsewhere, lock="no-such-package==0.0.0\n")
        self.cli("add", str(src))
        p = self.plugin("example.tone")
        stand = StandIns()
        with self.assertRaises(su.SetupError) as e:
            su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch)
        msg = str(e.exception)
        self.assertTrue(msg.startswith("Making the environment of Tone (template) failed:"), msg)
        self.assertNotIn("\n", msg)
        self.assertEqual([c[1] for c in stand.commands], ["venv", "pip"])
        self.assertFalse(self.env("example.tone").exists())
        self.assertFalse(su.state(p, self.ws)["environment"]["ready"])

    def test_no_deps_packages_are_added_after_the_lock_without_their_dependencies(self):
        src = copy_plugin(SDK / "template", self.elsewhere, lock="numpy==2.2.1\n")
        toml = src / "plugin.toml"
        toml.write_text(toml.read_text(encoding="utf-8").replace('lock = "locks/cpu-py313.txt"', 'lock = "locks/cpu-py313.txt"\nno_deps = ["some-runtime==0.1.8", "other==2.0"]', 1), encoding="utf-8")
        self.assertEqual(self.cli("add", str(src))[0], 0)
        p = self.plugin("example.tone")
        self.assertEqual(p.variant.no_deps, ("some-runtime==0.1.8", "other==2.0"))
        stand = StandIns()
        r = su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch)
        self.assertTrue(r["state"]["ready"])
        py = str(su.shared_env_dir(p, self.ws) / "bin" / "python")  # the environment of this lock with these packages
        self.assertEqual(self.env("example.tone").resolve(), su.shared_env_dir(p, self.ws).resolve())
        lock = str(Path(p.folder) / "locks" / "cpu-py313.txt")
        self.assertEqual([c[1:] for c in stand.commands[1:]], [["pip", "install", "--python", py, "-r", lock],
                                                               ["pip", "install", "--python", py, "--no-deps", "some-runtime==0.1.8", "other==2.0"]])

    def test_a_no_deps_package_that_cannot_be_installed_leaves_nothing(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        toml = src / "plugin.toml"
        toml.write_text(toml.read_text(encoding="utf-8").replace('lock = "locks/cpu-py313.txt"', 'lock = "locks/cpu-py313.txt"\nno_deps = ["no-such-package==0.0.0"]', 1), encoding="utf-8")
        self.cli("add", str(src))
        p = self.plugin("example.tone")
        stand = StandIns()
        with self.assertRaises(su.SetupError) as e:
            su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch)
        self.assertTrue(str(e.exception).startswith("Making the environment of Tone (template) failed:"), str(e.exception))
        self.assertEqual([c[1] for c in stand.commands], ["venv", "pip"])  # the template's lock pins nothing: only the no-deps install
        self.assertFalse(self.env("example.tone").exists())
        self.assertFalse(su.shared_env_dir(p, self.ws).exists(), "nor the folder another plugin of the same lock would be handed")

    def test_a_half_made_environment_is_not_ready_and_is_made_again(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        self.cli("add", str(src))
        p = self.plugin("example.tone")
        venv = self.env("example.tone")
        (venv / "bin").mkdir(parents=True)
        os.symlink(sys.executable, venv / "bin/python")  # as a crash would leave it: no completion mark
        self.assertFalse(su.state(p, self.ws)["environment"]["ready"])
        stand = StandIns()
        su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch, verify=False)
        self.assertTrue(su.state(p, self.ws)["ready"])

    def test_a_worker_that_does_not_start_fails_the_set_up_and_its_environment_goes(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        (src / "worker.py").write_text("import sys\nsys.exit(3)\n")
        self.cli("add", str(src))
        p = self.plugin("example.tone")
        stand = StandIns()
        with self.assertRaises(su.SetupError) as e:
            su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch)
        self.assertIn("did not start", str(e.exception))
        self.assertFalse(self.env("example.tone").exists())
        self.assertTrue((self.weights("example.tone") / models.DONE_MARK).exists())  # a finished download is kept

    def test_the_default_runner_says_uv_is_needed(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        self.cli("add", str(src))
        p = self.plugin("example.tone")
        with mock.patch.object(models, "uv", return_value=""):
            with self.assertRaises(su.SetupError) as e:
                su.set_up(p, self.ws)
        self.assertIn("uv is needed", str(e.exception))
        self.assertFalse(self.env("example.tone").exists())

    def test_the_default_downloader_is_models_download_command(self):
        w = mf.Weights(name="main", source="huggingface", size_mb=1, repo="example/tone-weights")
        seen = []
        with mock.patch.object(models, "env_python", lambda env: f"/envs/{env}/python"):
            su.fetch_weights(w, "/models/plugins/x/main", run=lambda cmd, stop: seen.append(cmd))
        cmd = seen[0]
        self.assertEqual(cmd[0], "/envs/main/python")
        self.assertEqual(cmd[-2:], ["example/tone-weights", "/models/plugins/x/main"])
        self.assertIn("snapshot_download", cmd[2])
        with self.assertRaises(su.SetupError):
            su.fetch_weights(mf.Weights(name="main", source="url", size_mb=1), "/x", run=lambda cmd, stop: None)

    def test_remove_never_touches_anything_else(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        self.cli("add", str(src))
        p = self.plugin("example.tone")
        su.set_up(p, self.ws, run=StandIns().run, fetch=StandIns().fetch, verify=False)
        other_env = Path(self.ws) / "work/envs/example.tone-other"  # another plugin's, by its name
        other_env.mkdir(parents=True)
        neighbour = Path(self.ws) / "work/models/plugins/example.tone/notes.txt"
        neighbour.write_text("mine")
        made = su.shared_env_dir(p, self.ws)
        gone = su.remove(p, self.ws)
        self.assertEqual(sorted(gone), sorted([str(self.env("example.tone")), str(made), str(self.weights("example.tone"))]))
        self.assertFalse(made.exists(), "the environment of its lock goes with the last plugin that used it")
        self.assertTrue(other_env.is_dir())
        self.assertTrue(neighbour.exists())
        self.assertTrue((Path(self.ws) / "work/plugins/example.tone/plugin.toml").exists())  # the folder is the caller's

    def two(self, lock_a, lock_b):
        """Two installed plugins from the template, each with its own lock text."""
        out = []
        for pid, lock in (("example.tone", lock_a), ("example.chime", lock_b)):
            src = copy_plugin(SDK / "template", self.elsewhere, name=pid, lock=lock)
            if pid != "example.tone":
                toml = src / "plugin.toml"
                toml.write_text(toml.read_text().replace('id = "example.tone"', f'id = "{pid}"', 1))
            self.assertEqual(self.cli("add", str(src))[0], 0)
            out.append(self.plugin(pid))
        return out

    def test_plugins_with_the_same_lock_use_one_environment(self):
        a, b = self.two("# for the tone\nnumpy==2.4.6 \\\n    --hash=sha256:aa\nscipy==1.17.1\n", "scipy==1.17.1\n\nnumpy==2.4.6   \\\n  --hash=sha256:aa\n")
        self.assertEqual(su.lock_key(a), su.lock_key(b), "the same pins for the same Python, whatever the order and the comments")
        stand = StandIns()
        su.set_up(a, self.ws, run=stand.run, fetch=stand.fetch, verify=False)
        made = su.shared_env_dir(a, self.ws)
        self.assertEqual([c[1] for c in stand.commands], ["venv", "pip"])
        self.assertEqual(stand.commands[1][stand.commands[1].index("--python") + 1], str(made / "bin" / "python"))
        su.set_up(b, self.ws, run=stand.run, fetch=stand.fetch, verify=False)
        self.assertEqual(len(stand.commands), 2, "nothing is made or installed for the second: its environment is there")
        self.assertEqual(self.env("example.chime").resolve(), self.env("example.tone").resolve())
        self.assertTrue(su.env_ready(a, self.ws) and su.env_ready(b, self.ws))
        self.assertEqual(su.env_users(made, self.ws), ["example.chime-cpu", "example.tone-cpu"])
        self.assertEqual(su.env_root(b, self.ws), made.resolve())

        gone = su.remove(a, self.ws)
        self.assertNotIn(str(made), gone)
        self.assertTrue((made / models.DONE_MARK).exists(), "the other plugin still runs in it")
        self.assertTrue(su.env_ready(b, self.ws))
        self.assertIn(str(made), su.remove(b, self.ws))
        self.assertFalse(made.exists())

    def test_different_pins_or_python_are_different_environments(self):
        a, b = self.two("numpy==2.4.6\n", "numpy==2.5.5\n")
        self.assertNotEqual(su.lock_key(a), su.lock_key(b))
        other = replace(a, variant=replace(a.variant, python="3.12"))
        self.assertNotEqual(su.lock_key(a), su.lock_key(other))
        self.assertTrue(su.lock_key(a).startswith("py313-") and su.lock_key(other).startswith("py312-"))

    def test_packages_added_without_dependencies_are_part_of_what_is_shared(self):
        """The same lock with other `no_deps` packages is another environment: the second plugin's own are installed."""
        a, b = self.two("numpy==2.4.6\n", "numpy==2.4.6\n")
        plain = su.lock_key(a)
        with_runtime = replace(b, variant=replace(b.variant, no_deps=("some-runtime==0.1.8", "other==2.0")))
        self.assertNotEqual(su.lock_key(with_runtime), plain)
        self.assertEqual(su.lock_key(replace(a, variant=replace(a.variant, no_deps=("other==2.0", "some-runtime==0.1.8")))), su.lock_key(with_runtime),
                         "the same packages in another order: the same environment")
        self.assertNotEqual(su.lock_key(replace(b, variant=replace(b.variant, no_deps=("some-runtime==0.1.9", "other==2.0")))), su.lock_key(with_runtime))
        self.assertEqual(su.lock_key(replace(a, variant=replace(a.variant, no_deps=()))), plain, "a key without them is as it was")
        stand = StandIns()
        su.set_up(a, self.ws, run=stand.run, fetch=stand.fetch, verify=False)
        su.set_up(with_runtime, self.ws, run=stand.run, fetch=stand.fetch, verify=False)
        self.assertEqual([c[1:3] + c[5:6] for c in stand.commands if c[1] == "pip"], [["pip", "install", "-r"], ["pip", "install", "-r"], ["pip", "install", "--no-deps"]],
                         "the second is made with its own packages, not handed the first's")
        self.assertNotEqual(self.env("example.chime").resolve(), self.env("example.tone").resolve())

    def test_a_lock_that_names_files_of_its_own_is_never_shared(self):
        for line in ("-r more.txt", "-e ./vendored", "./wheels/thing-1.0-py3-none-any.whl", "thing @ file:///somewhere/thing", "numpy>=2"):
            with self.subTest(line=line):
                shutil.rmtree(self.elsewhere / "template", ignore_errors=True)
                src = copy_plugin(SDK / "template", self.elsewhere, lock=f"numpy==2.4.6\n{line}\n")
                self.cli("add", str(src), "--replace")
                p = self.plugin("example.tone")
                self.assertIsNone(su.lock_key(p))
                self.assertIsNone(su.shared_env_dir(p, self.ws))
        stand = StandIns()
        su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch, verify=False)
        venv = self.env("example.tone")
        self.assertEqual(stand.commands[0][-1], str(venv), "made at its own path, as before")
        self.assertTrue(venv.is_dir() and not venv.is_symlink())

    def test_a_new_environments_files_are_shared_once_the_worker_answered(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        self.cli("add", str(src))
        p = self.plugin("example.tone")
        asked, stand = [], StandIns()
        r = su.set_up(p, self.ws, progress=lambda f, s: asked.append(s), run=stand.run, fetch=stand.fetch, share=lambda folder, ws: asked.append((folder, ws)))
        made = su.shared_env_dir(p, self.ws)
        self.assertIn((made, Path(self.ws).resolve()), asked)
        self.assertLess(asked.index("starting the worker"), asked.index((made, Path(self.ws).resolve())))
        self.assertIn("sharing its files with the other environments", asked)
        self.assertTrue(r["state"]["ready"])
        su.remove(p, self.ws)

        def broken(folder, ws):
            raise OSError("the disk said no")

        self.assertTrue(su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch, share=broken)["state"]["ready"], "sharing saves disk and nothing else")
        su.remove(p, self.ws)
        seen = []
        su.set_up(p, self.ws, progress=lambda f, s: seen.append(s), run=stand.run, fetch=stand.fetch, share=False)
        self.assertNotIn("sharing its files with the other environments", seen)

    def test_bundled_plugins_cannot_be_removed_and_keep_their_folder(self):
        code, _, err = self.cli("remove", "openbmb.voxcpm2")
        self.assertEqual(code, 1)
        self.assertIn("cannot be removed", err)
        p = self.plugin("openbmb.voxcpm2")
        self.assertEqual(su.remove(p, self.ws), [])
        self.assertTrue((rg.BUNDLED / "openbmb.voxcpm2/plugin.toml").exists())


CATALOGUED = """
[plugin]
id = "acme.listed"
name = "Acme Listed"
version = "1.0.0"
protocol = 1
code_licence = "Apache-2.0"

[about]
en = "Speaks."
zh = "说话。"

[licence]
weights = "Apache-2.0"
commercial_use = "yes"
outputs = "unrestricted"
acceptance = false

[catalogue]
id = "acme-listed"
task = "speech"

[[variant]]
name = "mlx-bf16"
backend = "mlx"
env = "voxcpm"
entry = "worker.py"
memory_gb = 8
[[variant.weights]]
name = "main"
source = "huggingface"
repo = "acme/listed-mlx"
size_mb = 4960
store = "{store}"
{folder}

[[op]]
contract = "speak/1"
languages = ["en"]
"""


@unittest.skipUnless(HAVE_TOML, "needs tomllib (Python 3.11+) or tomli")
class CataloguedWeights(SetupCase):
    """A bundled plugin with a [catalogue] table (a model of the Models sheet) keeps its weights where the studio's own
    code reads them; set_up downloads them there and remove deletes them."""

    def listed(self, store, folder=""):
        root = Path(self.ws) / "bundled"
        d = root / "acme.listed"
        d.mkdir(parents=True)
        (d / "plugin.toml").write_text(CATALOGUED.format(store=store, folder=folder), encoding="utf-8")
        (d / "worker.py").write_text("")
        return rg.Registry(backend="mlx", bundled=root, installed=False).get("acme.listed")

    def test_a_folder_of_a_config_function(self):
        kept = Path(self.ws) / "kept/acme-listed"
        with mock.patch.object(config, "acme_listed_dir", lambda: kept, create=True):
            p = self.listed("dir", 'folder = "acme_listed_dir"')
            self.assertEqual(su.weights_paths(p, self.ws), {"main": str(kept)})
            st = su.state(p, self.ws)
            self.assertEqual(st["weights"][0]["path"], str(kept))
            self.assertEqual(st["weights"][0]["kept_by"], "models")
            self.assertFalse(st["weights"][0]["present"])
            # Named environments can be made by any bundled consumer using the runtime's lock.
            self.assertTrue(st["environment"]["makes"])
            self.assertFalse(st["environment"]["ready"])
            stand = StandIns()
            py = Path(su.env_python(p, self.ws))
            py.parent.mkdir(parents=True)
            py.touch()
            self.assertEqual(su.state(p, self.ws)["next"]["en"], "Set Acme Listed up: 5.0 GB is downloaded.")
            self.assertEqual(plugins_cli.state_words(p, self.ws), "needs 5.0 GB to download")

            def run(cmd, should_stop=None):  # the one download of the whole model, to the studio's folder
                stand.run(cmd, should_stop)
                kept.mkdir(parents=True, exist_ok=True)
                (kept / models.DONE_MARK).write_text("")

            su.set_up(p, self.ws, run=run, fetch=stand.fetch, verify=False, adopt=False)
            self.assertEqual([c[-2:] for c in stand.commands], [["acme/listed-mlx", str(kept)]])
            self.assertEqual(stand.fetched, [])
            st = su.state(p, self.ws)
            self.assertTrue(st["weights"][0]["present"] and st["ready"])
            self.assertEqual(su.remove(p, self.ws), [str(kept)])
            self.assertFalse(kept.exists())
            self.assertTrue(py.exists())  # the studio's environment stays

    def test_a_repo_in_the_hugging_face_cache(self):
        p = self.listed("cache")
        cache = Path(self.ws) / "work/models/hub/models--acme--listed-mlx"
        self.assertEqual(su.weights_paths(p, self.ws), {"main": str(cache)})  # before it is downloaded
        (cache / "snapshots/abc123").mkdir(parents=True)
        (cache / "refs").mkdir()
        (cache / "refs/main").write_text("abc123")
        self.assertEqual(su.weights_paths(p, self.ws), {"main": str(cache / "snapshots/abc123")})


@unittest.skipUnless(HAVE_TOML, "needs tomllib (Python 3.11+) or tomli")
class Command(SetupCase):
    def test_setup_names_the_licence_and_asks_nothing(self):
        src = copy_plugin(SDK / "template", self.elsewhere, licence="acceptance = true")  # an older manifest's key
        toml = src / "plugin.toml"
        toml.write_text(toml.read_text().replace('weights = "none"', 'weights = "Tone Licence"\nurl = "https://example.org/tone"', 1))
        self.assertEqual(self.cli("add", str(src))[0], 0)
        code, out, err = self.cli("setup", "example.tone", "--accept-licence")  # older scripts pass it: still taken, and unused
        self.assertEqual(code, 0, err)
        self.assertIn("Tone (template) is under the Tone Licence (https://example.org/tone).", out)
        self.assertNotIn("ccept", out)
        self.assertIn("example.tone: making its environment", out)
        self.assertIn("example.tone: downloading main", out)
        self.assertIn("is set up: its worker started and answered as example.tone@1.0.0", out)

    def test_add_setup_in_one_go(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        code, out, err = self.cli("add", "--setup", str(src))
        self.assertEqual(code, 0, err)
        self.assertIn("is set up", out)

    def test_setup_refusals(self):
        code, _, err = self.cli("setup", "nobody.here")
        self.assertEqual(code, 1)
        self.assertIn("No plugin is called 'nobody.here'", err)
        src = copy_plugin(SDK / "template", self.elsewhere, lock="no-such-package==0.0.0\n")
        self.cli("add", str(src))
        code, _, err = self.cli("setup", "example.tone")
        self.assertEqual(code, 1)
        self.assertIn("Making the environment of Tone (template) failed", err)

    def test_list_shows_each_state_in_one_line(self):
        src = copy_plugin(SDK / "template", self.elsewhere, licence="acceptance = true")
        self.cli("add", str(src))
        code, out, _ = self.cli("list")
        self.assertEqual(code, 0)
        self.assertIn("state", out.splitlines()[0])
        line = next(x for x in out.splitlines() if x.startswith("example.tone"))
        self.assertIn("needs environment and 1 MB to download", line)  # nothing to accept first
        self.assertNotIn("accept", line)

    def test_check_runs_the_kit_when_it_is_importable(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        with mock.patch.object(plugins_cli, "_conformance", return_value=None):
            code, out, _ = self.cli("check", "--run", str(src))
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[0], "This runs the plugin's worker on this computer; run only a plugin you trust.")
        self.assertIn("PYTHONPATH=sdk/conformance python -m vs_conformance", out)
        sys.path.insert(0, str(SDK / "conformance"))
        try:
            import vs_conformance
            kit = vs_conformance
        finally:
            sys.path.remove(str(SDK / "conformance"))
        try:
            with mock.patch.object(plugins_cli, "_conformance", return_value=kit):
                code, out, err = self.cli("check", "--run", str(src))
                self.assertEqual(code, 0, out + err)
                self.assertIn("The manifest is valid.", out)
                self.assertIn("The conformance kit passed.", out)
                noisy = copy_plugin(SDK / "template", self.elsewhere, name="noisy")
                worker = noisy / "worker.py"
                worker.write_text('print("hello on stdout")\n' + worker.read_text())  # before serve(): on the protocol stream
                code, out, _ = self.cli("check", "--run", str(noisy))
                self.assertIn("The manifest is valid.", out)
                self.assertIn("stdout_clean", out)
                self.assertIn("The conformance kit found problems", out)
                self.assertEqual(code, 1)  # the kit's problems fail the command; --strict is still accepted
                self.assertEqual(self.cli("check", "--run", "--strict", str(noisy))[0], 1)
        finally:
            for k in [k for k in sys.modules if k == "vs_conformance" or k.startswith("vs_conformance.")]:
                del sys.modules[k]

    def test_check_runs_nothing_without_run(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        kit = mock.Mock()
        with mock.patch.object(plugins_cli, "_conformance", return_value=kit):
            code, out, _ = self.cli("check", str(src))
        self.assertEqual(code, 0)
        kit.run.assert_not_called()
        self.assertIn("The manifest is valid.", out)
        self.assertIn("add --run", out)
        self.assertNotIn("This runs the plugin's worker", out)

    def test_a_link_out_of_the_folder_is_refused(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        secret = Path(self.ws) / "secret.txt"
        secret.write_text("not the plugin's")
        (src / "notes.txt").symlink_to(secret)
        for cmd in ("check", "add"):
            code, _, err = self.cli(cmd, str(src))
            self.assertEqual(code, 1)
            self.assertIn("link that leads out of the plugin folder", err)
        self.assertFalse((Path(self.ws) / "work/plugins/example.tone").exists())
        (src / "notes.txt").unlink()
        (src / "inner.txt").symlink_to(src / "worker.py")  # a link inside stays a link, not a copy of what it names
        self.assertEqual(self.cli("add", str(src))[0], 0)
        self.assertTrue((Path(self.ws) / "work/plugins/example.tone/inner.txt").is_symlink())

    def test_an_installed_plugin_names_only_the_known_weights_folders(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        toml = src / "plugin.toml"
        toml.write_text(toml.read_text().replace('size_mb = 1', 'size_mb = 1\nstore = "dir"\nfolder = "enter_workspace"', 1))
        code, _, err = self.cli("add", str(src))
        self.assertEqual(code, 1)
        self.assertIn("'enter_workspace'; an installed plugin may name only", err)
        # one copied in by hand is not loaded, so the function is never called
        dest = Path(self.ws) / "work/plugins/example.tone"
        shutil.copytree(src, dest)
        with mock.patch.object(config, "enter_workspace") as called:
            reg = rg.load(workspace=self.ws)
            self.assertIsNone(reg.get("example.tone"))
            self.assertTrue(any("enter_workspace" in x.message for x in reg.problems))
            for p in reg.plugins():
                su.state(p, self.ws)
        called.assert_not_called()

    def test_the_licence_text_stays_inside_the_folder(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        toml = src / "plugin.toml"
        base = toml.read_text()
        for bad in ("/etc/passwd", "../outside.txt"):
            toml.write_text(base.replace("\n[licence]", f'\n[licence]\ntext = "{bad}"', 1))
            code, _, err = self.cli("check", str(src))
            self.assertEqual(code, 1, bad)
            self.assertIn("[licence] text must be a file inside the plugin folder", err)
        outside = Path(self.ws) / "outside.txt"
        outside.write_text("someone else's file")
        (src / "LINKED").symlink_to(outside)
        toml.write_text(base.replace("\n[licence]", '\n[licence]\ntext = "LINKED"', 1))
        dest = Path(self.ws) / "work/plugins/example.tone"
        shutil.copytree(src, dest, symlinks=True)  # copied in by hand, past add's refusal
        p = self.plugin("example.tone")
        self.assertEqual(su.licence_text(p), "")  # the link leaves the folder: not read


class Commands(SetupCase):
    def test_lock_compiles_each_variants_lock_against_the_studios_baseline(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        toml = src / "plugin.toml"
        toml.write_text(toml.read_text().replace('backend = "cpu"', 'backend = "mlx"', 1))
        asked = []
        named = []

        def run(cmd, should_stop=None, env=None):
            asked.append(cmd)
            project = Path(cmd[cmd.index("--project") + 1]) / "pyproject.toml"
            named.append(tomllib.loads(project.read_text())["tool"]["uv"]["environments"])

        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            self.assertEqual(plugins_cli.main(["lock", str(src)], run=run), 1)
        self.assertIn("There is nothing to lock for cpu", err.getvalue())
        (src / "locks" / "cpu-py313.in").write_text("numpy\n")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(plugins_cli.main(["lock", str(src)], run=run), 0)
            self.assertEqual(plugins_cli.main(["lock", str(src), "--no-baseline"], run=run), 0)
        cmd, src = asked[0], src.resolve()  # the paths uv is given are whole ones
        self.assertEqual(cmd[1:4], ["pip", "compile", str(src / "locks" / "cpu-py313.in")])
        self.assertIn("--generate-hashes", cmd)
        self.assertEqual(cmd[cmd.index("-o") + 1], str(src / "locks" / "cpu-py313.txt"))
        self.assertEqual(cmd[cmd.index("--python-version") + 1], "3.13")
        self.assertIn("--universal", cmd)  # one lock for every platform it names
        self.assertEqual([x.partition(" and ")[2] for x in named[0]], [lockfiles.ENVIRONMENTS[p] for p in mf.load(src).variants[0].platforms])
        self.assertTrue(cmd[cmd.index("-c") + 1].endswith("baseline/mlx-py313.txt"))
        self.assertNotIn("-c", asked[1])

    def test_lock_of_a_darwin_variant_resolves_for_macos_14(self):
        """uv takes aarch64-apple-darwin to mean macOS 13, and torch 2.15's Mac wheels are macosx_14_0_arm64: the lock
        runs with MACOSX_DEPLOYMENT_TARGET=14.0, unless it is set already. A variant for another platform gets nothing."""
        src = copy_plugin(SDK / "template", self.elsewhere)
        (src / "requirements.in").write_text("numpy\n")
        toml = src / "plugin.toml"
        toml.write_text(re.sub(r"(?m)^platforms = .*$", 'platforms = ["darwin-arm64"]', toml.read_text()))
        asked = []
        run = lambda cmd, should_stop=None, env=None: asked.append((cmd, env))  # noqa: E731
        with redirect_stdout(io.StringIO()), mock.patch.dict(os.environ):
            os.environ.pop("MACOSX_DEPLOYMENT_TARGET", None)
            self.assertEqual(plugins_cli.main(["lock", str(src), "--no-baseline"], run=run), 0)
            os.environ["MACOSX_DEPLOYMENT_TARGET"] = "15.0"
            self.assertEqual(plugins_cli.main(["lock", str(src), "--no-baseline"], run=run), 0)
        cmd, env = asked[0]
        self.assertEqual(cmd[cmd.index("--python-platform") + 1], "aarch64-apple-darwin")
        self.assertEqual(env, {"MACOSX_DEPLOYMENT_TARGET": "14.0"})
        self.assertEqual(asked[1][1], {})  # the one set already is what uv sees (run_command passes os.environ on)
        toml.write_text(toml.read_text().replace("darwin-arm64", "darwin-x86_64", 1))
        with redirect_stdout(io.StringIO()), mock.patch.dict(os.environ):
            os.environ.pop("MACOSX_DEPLOYMENT_TARGET", None)
            self.assertEqual(plugins_cli.main(["lock", str(src), "--no-baseline"], run=run), 0)
        self.assertEqual(asked[2][1], {"MACOSX_DEPLOYMENT_TARGET": "14.0"})
        toml.write_text(toml.read_text().replace("darwin-x86_64", "linux-x86_64", 1))
        with redirect_stdout(io.StringIO()), mock.patch.dict(os.environ):
            os.environ.pop("MACOSX_DEPLOYMENT_TARGET", None)
            self.assertEqual(plugins_cli.main(["lock", str(src), "--no-baseline"], run=run), 0)
        cmd, env = asked[3]
        self.assertEqual(cmd[cmd.index("--python-platform") + 1], "x86_64-unknown-linux-gnu")
        self.assertEqual(env, {})
        said = []  # and run_command puts the variables on top of the studio's own
        su.run_command([sys.executable, "-c", "import os; print(os.environ['MACOSX_DEPLOYMENT_TARGET'])"],
                       log=said.append, env={"MACOSX_DEPLOYMENT_TARGET": "14.0"})
        self.assertEqual(said, ["14.0"])

    def test_lock_of_a_folder_named_from_where_you_are_gives_uv_whole_paths(self):
        """uv runs in the workspace, not where the command was typed: `plugins lock me.x` from beside the folder works."""
        src = copy_plugin(SDK / "template", self.elsewhere)
        (src / "requirements.in").write_text("numpy\n")
        asked = []
        here = os.getcwd()
        try:
            os.chdir(src.parent)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(plugins_cli.main(["lock", src.name], run=lambda cmd, should_stop=None, env=None: asked.append(cmd)), 0)
        finally:
            os.chdir(here)
        cmd = asked[0]
        self.assertEqual(cmd[3], str(src.resolve() / "requirements.in"))
        self.assertTrue(Path(cmd[cmd.index("-o") + 1]).is_absolute())
        self.assertIn(f"kakapo plugins lock {src.name}", cmd)  # the lock file's header names it as typed

    def test_check_run_on_an_installed_id_uses_its_environment_and_weights(self):
        self.assertEqual(self.cli("add", str(copy_plugin(SDK / "template", self.elsewhere)))[0], 0)
        ran = []

        class Kit:
            @staticmethod
            def run(folder, python=None, variant=None, weights=None):
                ran.append((folder, python, variant, weights))
                return mock.Mock(ok=True, text=lambda: "conforms")

        with mock.patch.object(plugins_cli, "_conformance", return_value=Kit):
            code, out, _ = self.cli("check", "example.tone", "--run")
            self.assertEqual(code, 0, out)
            self.assertIn("environment is not made yet", out)
            self.assertIn("Not downloaded yet: main", out)
            self.assertEqual(ran[-1][1:], (sys.executable, "cpu", None))
            self.assertEqual(self.cli("setup", "example.tone")[0], 0)
            code, out, _ = self.cli("check", "example.tone", "--run")
        self.assertEqual(code, 0, out)
        p = self.plugin("example.tone")
        self.assertEqual(ran[-1], (str(Path(p.folder).resolve()), su.env_python(p, self.ws), "cpu",
                                   {"main": str(self.weights("example.tone"))}))
        self.assertNotIn("not made yet", out)
        self.assertEqual(self.cli("check", "no.such-plugin")[0], 1)

    def test_the_kit_is_found_beside_the_source(self):
        self.assertTrue((plugins_cli.KIT_DIR / "vs_conformance" / "__init__.py").is_file())
        self.assertIsNotNone(plugins_cli._conformance())


def gated_plugin(dest_root, repo_licence=False):
    """The template with gated weights; repo_licence: its licence is the weights repo's LICENSE.md (no copy in the folder)."""
    src = copy_plugin(SDK / "template", dest_root, licence='files = ["LICENSE.md", "NOTICE"]' if repo_licence else "")
    toml = src / "plugin.toml"
    text = toml.read_text().replace('repo = "example/tone-weights"\n', 'repo = "example/tone-weights"\ngated = true\n', 1)
    if repo_licence:
        (src / "MODEL_LICENSE").unlink()
    toml.write_text(text)
    return src


class RepoTerms:
    """Stand-ins for Hugging Face: what it says of a repo, and a licence read from it."""

    def __init__(self, said="yes"):
        self.said, self.asked, self.read = said, [], 0

    def access(self, repo):
        self.asked.append(repo)
        return self.said

    def fetch(self, plugin, ws):
        self.read += 1
        path = su._repo_licence_path(plugin, ws)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("THE REPO'S TERMS")
        return "THE REPO'S TERMS"


class GatedWeights(SetupCase):
    def test_the_manifest_says_which_weights_are_gated_and_which_repo_files_are_the_licence(self):
        src = gated_plugin(self.elsewhere, repo_licence=True)
        self.assertEqual(self.cli("check", str(src))[0], 0)
        m = mf.load(src / "plugin.toml")
        self.assertTrue(m.variants[0].weights[0].gated)
        self.assertEqual(m.licence.files, ("LICENSE.md", "NOTICE"))
        toml = src / "plugin.toml"
        toml.write_text(toml.read_text().replace('"NOTICE"', '"../NOTICE"'))
        code, _, err = self.cli("check", str(src))
        self.assertEqual(code, 1)
        self.assertIn("must be files of the weights' repo", err)

    def test_set_up_says_what_to_do_on_hugging_face_before_downloading(self):
        self.assertEqual(self.cli("add", str(gated_plugin(self.elsewhere)))[0], 0)
        p, stand = self.plugin("example.tone"), StandIns()
        self.assertEqual(su.gated_repos(p, self.ws), ["example/tone-weights"])
        self.assertTrue(su.state(p, self.ws)["weights"][0]["gated"])
        for said, words in (("agree", "agree to their terms first: open https://huggingface.co/example/tone-weights"),
                            ("login", "sign in to Hugging Face on this computer")):
            with self.assertRaises(su.SetupError) as cm:
                su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch, access=RepoTerms(said).access)
            self.assertIn(words, str(cm.exception))
        self.assertEqual(stand.fetched, [])  # nothing downloaded while Hugging Face would refuse
        terms = RepoTerms("yes")
        su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch, access=terms.access)
        self.assertEqual(terms.asked, ["example/tone-weights"])
        self.assertEqual(len(stand.fetched), 1)
        self.assertEqual(su.gated_repos(p, self.ws), [])  # here now: not asked again
        view = su.licence_view(p, self.ws, access=terms.access, fetch=terms.fetch)
        self.assertIsNone(view["hf"])
        self.assertEqual(terms.asked, ["example/tone-weights"])

    def test_a_licence_read_from_the_repo_is_one_step_with_the_agreement_there(self):
        self.assertEqual(self.cli("add", str(gated_plugin(self.elsewhere, repo_licence=True)))[0], 0)
        p = self.plugin("example.tone")
        self.assertEqual(su.licence_text(p, self.ws), "")

        terms = RepoTerms("agree")
        view = su.licence_view(p, self.ws, access=terms.access, fetch=terms.fetch)
        self.assertEqual((view["text"], terms.read), ("", 0))  # not read until the terms are agreed to there
        self.assertEqual(view["hf"]["url"], "https://huggingface.co/example/tone-weights")
        self.assertIn("同意", view["hf"]["zh"])
        self.assertEqual(view["repo_url"], "https://huggingface.co/example/tone-weights")

        terms.said = "yes"
        view = su.licence_view(p, self.ws, access=terms.access, fetch=terms.fetch)
        self.assertEqual((view["text"], view["hf"], terms.read), ("THE REPO'S TERMS", None, 1))
        self.assertEqual(su.licence_text(p, self.ws), "THE REPO'S TERMS")  # kept: read once
        su.licence_view(p, self.ws, access=terms.access, fetch=terms.fetch)
        self.assertEqual(terms.read, 1)


@unittest.skipUnless(HAVE_TOML, "needs tomllib (Python 3.11+) or tomli")
class ProofOne(SetupCase):
    """The framework's first proof: a new model is added with nothing changed in the core. From a workspace with no plugins
    installed, the template is added and set up (with the stand-ins), and one speak/1 item runs through Pool and
    WorkerClient to an audio file; no file under src/ is touched."""

    def test_a_new_model_runs_with_no_change_to_the_core(self):
        from kakapo.runtime.pool import Pool

        before = tree(REPO / "src")
        self.assertFalse((Path(self.ws) / "work/plugins").exists())
        src = copy_plugin(SDK / "template", self.elsewhere, name="my-new-model")
        code, out, err = self.cli("add", "--setup", str(src))
        self.assertEqual(code, 0, out + err)

        p = rg.load(workspace=self.ws).get("example.tone")
        self.assertTrue(su.state(p, self.ws)["ready"])
        ref = Path(self.ws) / "ref.wav"
        with wave.open(str(ref), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\0\0" * 1600)
        out_wav = Path(self.ws) / "line.wav"
        pool = Pool(workspace=self.ws, make_room=False)
        try:
            r = pool.run(p, "speak/1", [{"key": "k1", "text": "Hello from a new model.", "lang": "en", "seed": 7,
                                         "voice": {"refs": [{"audio": str(ref), "text": ""}]},
                                         "direction": {"strength": 0.5}, "out": str(out_wav)}])
        finally:
            pool.stop_all()
        item = r["items"][0]
        self.assertTrue(item["ok"], item)
        self.assertEqual(item["audio"]["sample_rate"], 16000)
        with wave.open(str(out_wav), "rb") as w:
            self.assertGreater(w.getnframes(), 16000)
        self.assertEqual(tree(REPO / "src"), before)


if __name__ == "__main__":
    unittest.main()
