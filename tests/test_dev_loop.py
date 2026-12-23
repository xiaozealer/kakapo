"""A plugin author's edit-run-fix loop: `plugins add --link` (the folder used in place), a worker started again after an
edit, `plugins check --run` with --variant, --weights and the plugin's own environment (remembered for `plugins list`),
what `add` says of set-up, and `kakapo steps --set / --try`.

Everything runs on sdk/template copied into a temporary workspace, or on a small stand-in score_quality/1 plugin whose
worker reads the WAV it is sent; set-up uses the stand-in environment maker of test_plugin_setup (its "environment" is a
link to this interpreter). No model is loaded and nothing is downloaded."""
import io
import os
import re
import shutil
import sys
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf

from kakapo import cli, config
from kakapo.runtime import plugins_cli
from kakapo.runtime import registry as rg
from kakapo.runtime import setup as su
from kakapo.services import steps
from tests.helpers import WorkspaceCase
from tests.test_plugin_setup import SDK, SetupCase, StandIns, copy_plugin, tree
from tests.test_pool import install_plugins, make_pool, make_registry

SHIM = SDK / "kakapo_plugin" / "_vs_worker.py"


def touch(f, text="\n# edited\n"):
    """An edit: the file grows and its time moves on."""
    f = Path(f)
    f.write_text(f.read_text() + text)
    later = time.time() + 2
    os.utime(f, (later, later))


class FakeKit:
    """Stands in for the conformance kit: records how it was run; `ok` says what it reports."""

    def __init__(self, ok=True):
        self.ok, self.ran = ok, []

    def run(self, folder, python=None, variant=None, weights=None):
        self.ran.append({"folder": folder, "python": python, "variant": variant, "weights": weights})
        return mock.Mock(ok=self.ok, text=lambda: "conforms" if self.ok else "does not conform")


class Link(SetupCase):
    def setUp(self):
        super().setUp()
        self.src = copy_plugin(SDK / "template", self.elsewhere)
        self.dest = Path(self.ws) / "work/plugins/example.tone"

    def test_a_linked_plugin_is_read_from_the_authors_folder(self):
        code, out, err = self.cli("add", str(self.src), "--link")
        self.assertEqual(code, 0, err)
        self.assertTrue(self.dest.is_symlink())
        self.assertEqual(Path(os.path.realpath(self.dest)), self.src.resolve())
        self.assertIn("Linked example.tone", out)
        self.assertIn("no second add", out)
        self.assertIn("plugins setup example.tone", out)  # not set up yet, and it says so
        p = self.plugin("example.tone")
        self.assertEqual((p.source, p.linked), ("installed", str(self.src.resolve())))
        code, out, _ = self.cli("list")
        line = next(x for x in out.splitlines() if x.startswith("example.tone"))
        self.assertIn("installed, linked", line)
        self.assertIn("kit not run", line)
        self.assertIn(f"example.tone is linked: its files are read from {self.src.resolve()}", out)
        # an edit is seen without a second add
        (self.src / "about.txt").write_text("new")
        self.assertTrue((Path(p.folder) / "about.txt").is_file())
        # linking the same folder again changes nothing; a copy or another folder needs --replace
        code, out, _ = self.cli("add", str(self.src), "--link")
        self.assertEqual(code, 0)
        self.assertIn("is linked to", out)
        self.assertIn("nothing was changed", out)
        code, _, err = self.cli("add", str(self.src))
        self.assertEqual(code, 1)
        self.assertIn("add --replace to install this copy over it", err)
        other = copy_plugin(SDK / "template", self.elsewhere, name="other")
        code, _, err = self.cli("add", str(other), "--link")
        self.assertEqual(code, 1)
        self.assertIn("add --replace to link this folder in its place", err)

    def test_removing_a_linked_plugin_never_deletes_the_authors_folder(self):
        before = tree(self.src)
        self.assertEqual(self.cli("add", str(self.src), "--link", "--setup")[0], 0)
        self.assertTrue(su.state(self.plugin("example.tone"), self.ws)["ready"])
        code, out, err = self.cli("remove", "example.tone")
        self.assertEqual(code, 0, err)
        self.assertIn("is left as it is", out)
        self.assertFalse(os.path.lexists(self.dest))
        self.assertEqual(tree(self.src), before)
        self.assertFalse(self.env("example.tone").exists())  # what set-up made goes, as for a copy
        # the studio's removal (plugins_api) uses the same helper
        self.assertEqual(self.cli("add", str(self.src), "--link")[0], 0)
        self.assertEqual(plugins_cli.remove_folder(self.dest), str(self.src.resolve()))
        self.assertEqual(tree(self.src), before)
        # a link whose folder has gone is a problem in the list, and remove takes it away
        self.assertEqual(self.cli("add", str(self.src), "--link")[0], 0)
        gone = self.elsewhere / "gone"
        self.src.rename(gone)
        reg = rg.load(workspace=self.ws)
        self.assertIsNone(reg.get("example.tone"))
        self.assertTrue(any("not there any more" in x.message for x in reg.problems))
        self.assertEqual(self.cli("remove", "example.tone")[0], 0)
        self.assertFalse(os.path.lexists(self.dest))

    def test_a_link_gets_the_checks_a_copy_gets_now_and_later(self):
        secret = Path(self.ws) / "secret.txt"
        secret.write_text("not the plugin's")
        (self.src / "notes.txt").symlink_to(secret)
        code, _, err = self.cli("add", str(self.src), "--link")
        self.assertEqual(code, 1)
        self.assertIn("link that leads out of the plugin folder", err)
        self.assertFalse(os.path.lexists(self.dest))
        (self.src / "notes.txt").unlink()
        self.assertEqual(self.cli("add", str(self.src), "--link")[0], 0)
        (self.src / "notes.txt").symlink_to(secret)  # made after it was added: the plugin is no longer loaded
        reg = rg.load(workspace=self.ws)
        self.assertIsNone(reg.get("example.tone"))
        self.assertTrue(any("link that leads out" in x.message for x in reg.problems))
        # a bundled plugin's id cannot be linked over
        bundled = copy_plugin(SDK / "template", self.elsewhere, name="b")
        toml = bundled / "plugin.toml"
        toml.write_text(toml.read_text().replace('id = "example.tone"', 'id = "sarulab.utmos22-strong"'))
        code, _, err = self.cli("add", str(bundled), "--link")
        self.assertEqual(code, 1)
        self.assertIn("bundled with the studio", err)
        # nor a folder inside the installed plugins' folder
        inside = Path(self.ws) / "work/plugins/x"
        shutil.copytree(self.src, inside, symlinks=False, ignore=shutil.ignore_patterns("notes.txt"))
        code, _, err = self.cli("add", str(inside), "--link", "--replace")
        self.assertEqual(code, 1)
        self.assertIn("already where installed plugins are kept", err)

    def test_a_copy_can_replace_a_link_and_a_link_a_copy(self):
        self.assertEqual(self.cli("add", str(self.src), "--link")[0], 0)
        self.assertEqual(self.cli("add", str(self.src), "--replace")[0], 0)
        self.assertTrue(self.dest.is_dir() and not self.dest.is_symlink())
        self.assertTrue((self.src / "worker.py").is_file())  # replacing the link left the folder
        self.assertEqual(self.cli("add", str(self.src), "--link", "--replace")[0], 0)
        self.assertTrue(self.dest.is_symlink())


class SetUpSaysWhatIsTrue(SetupCase):
    def test_replace_says_still_set_up_until_the_lock_changes(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        self.assertEqual(self.cli("add", str(src), "--setup")[0], 0)
        code, out, _ = self.cli("add", str(src), "--replace")
        self.assertEqual(code, 0)
        self.assertIn("It is still set up: its lock and weights did not change", out)
        self.assertNotIn("plugins setup", out)
        code, out, _ = self.cli("add", str(src), "--link", "--replace")
        self.assertIn("still set up", out)
        self.assertIn("still set up", self.cli("add", str(src), "--link")[1])  # re-adding a linked plugin
        # the lock is edited: the environment is not the one it names any more, and add says so
        (src / "locks" / "cpu-py313.txt").write_text("numpy==2.0.0 \\\n    --hash=sha256:" + "0" * 64 + "\n")
        p = self.plugin("example.tone")
        self.assertTrue(su.env_stale(p, self.ws))
        self.assertFalse(su.state(p, self.ws)["ready"])
        code, out, _ = self.cli("add", str(src), "--link")
        self.assertIn("nothing was changed", out)
        self.assertIn("run `kakapo plugins setup example.tone`", out)
        self.assertNotIn("still set up", out)
        code, out, _ = self.cli("list")
        self.assertIn("needs environment", next(x for x in out.splitlines() if x.startswith("example.tone")))
        # set up again: a new environment from the new lock, and ready
        stand = StandIns()
        self.assertEqual(self.cli("setup", "example.tone", stand=stand)[0], 0)
        self.assertEqual(stand.commands[0][1], "venv")
        self.assertTrue(su.state(self.plugin("example.tone"), self.ws)["ready"])

    def test_a_copy_with_another_lock_says_set_up_again(self):
        src = copy_plugin(SDK / "template", self.elsewhere)
        self.assertEqual(self.cli("add", str(src), "--setup")[0], 0)
        (src / "locks" / "cpu-py313.txt").write_text("numpy==2.0.0 \\\n    --hash=sha256:" + "0" * 64 + "\n")
        code, out, _ = self.cli("add", str(src), "--replace")
        self.assertEqual(code, 0)
        self.assertIn("Its lock or weights changed, so it must be set up again: run `kakapo plugins setup example.tone`", out)

    def test_an_own_environment_names_the_lock_it_was_made_from(self):
        src = copy_plugin(SDK / "template", self.elsewhere, lock="-e ./local-package\n")  # never shared: made in place
        self.assertEqual(self.cli("add", str(src), "--link")[0], 0)
        p = self.plugin("example.tone")
        self.assertIsNone(su.lock_key(p))
        self.assertEqual(self.cli("setup", "example.tone")[0], 0)
        self.assertFalse(self.env("example.tone").is_symlink())
        self.assertEqual((self.env("example.tone") / su.DONE).read_text(), su.lock_stamp(p))
        self.assertTrue(su.env_ready(p, self.ws))
        (src / "locks" / "cpu-py313.txt").write_text("-e ./another-package\n")
        self.assertFalse(su.env_ready(p, self.ws))
        (self.env("example.tone") / su.DONE).write_text("")  # made before marks named their lock: taken as it is
        self.assertTrue(su.env_ready(p, self.ws))


class CheckRun(SetupCase):
    def setUp(self):
        super().setUp()
        self.src = copy_plugin(SDK / "template", self.elsewhere)
        self.kit = FakeKit()
        self.patch = mock.patch.object(plugins_cli, "_conformance", return_value=self.kit)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        super().tearDown()

    def test_a_folder_not_installed_says_it_runs_with_the_studios_python(self):
        main = Path(self.ws) / "w"
        main.mkdir()
        code, out, err = self.cli("check", str(self.src), "--run", "--variant", "cpu", "--weights", f"main={main}")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.kit.ran[-1], {"folder": str(self.src.resolve()), "python": sys.executable, "variant": "cpu",
                                            "weights": {"main": str(main.resolve())}})
        self.assertIn(f"The kit starts the worker with {sys.executable} (this Python, the studio's own", out)
        self.assertEqual(self.cli("check", str(self.src), "--run", "--variant", "gpu")[0], 1)
        code, _, err = self.cli("check", str(self.src), "--run", "--weights", "main")
        self.assertEqual(code, 1)
        self.assertIn("--weights takes NAME=FOLDER", err)
        self.assertEqual(self.cli("check", str(self.src), "--run", "--weights", "main=/no/such/folder")[0], 1)
        # not installed: remembered for the folder only (for `add`), never for a plugin id
        kept = plugins_cli._checks(self.ws)
        self.assertEqual(list(kept), [plugins_cli.FOLDERS])
        self.assertEqual(list(kept[plugins_cli.FOLDERS]), [str(self.src.resolve())])
        self.assertTrue(kept[plugins_cli.FOLDERS][str(self.src.resolve())]["ok"])

    def test_a_folder_whose_id_is_installed_uses_its_environment_and_weights(self):
        self.assertEqual(self.cli("add", str(self.src), "--setup")[0], 0)
        p = self.plugin("example.tone")
        code, out, err = self.cli("check", str(self.src), "--run")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.kit.ran[-1]["python"], su.env_python(p, self.ws))
        self.assertEqual(self.kit.ran[-1]["weights"], {"main": str(self.weights("example.tone"))})
        self.assertEqual(self.kit.ran[-1]["folder"], str(self.src.resolve()))  # this folder, not the installed copy
        self.assertIn("example.tone's environment, variant cpu", out)
        self.assertIn("the kit runs this folder with that plugin's environment and weights", out)
        self.assertNotIn("lock differs", out)
        (self.src / "locks" / "cpu-py313.txt").write_text("numpy==2.0.0\n")
        self.assertIn("Its lock differs from the installed copy's", self.cli("check", str(self.src), "--run")[1])
        mine = Path(self.ws) / "mine"
        mine.mkdir()
        self.cli("check", str(self.src), "--run", "--weights", f"main={mine}")
        self.assertEqual(self.kit.ran[-1]["weights"], {"main": str(mine.resolve())})  # given ones win

    def test_list_shows_the_kits_last_run_until_an_edit(self):
        self.assertEqual(self.cli("add", str(self.src), "--link", "--setup")[0], 0)

        def state():
            out = self.cli("list")[1]
            return next(x for x in out.splitlines() if x.startswith("example.tone"))

        self.assertIn("ready (environment and weights here); kit not run", state())
        self.assertEqual(self.cli("check", "example.tone", "--run")[0], 0)
        self.assertIn("kit passed", state())
        self.assertNotIn("not in its environment", state())
        touch(self.src / "worker.py")
        self.assertIn("kit not run since an edit", state())
        self.kit.ok = False
        self.cli("check", "example.tone", "--run")
        self.assertIn("kit failed", state())
        self.cli("check", "example.tone", "--run", "--python", sys.executable)
        self.assertIn("kit failed (not in its environment)", state())
        self.assertEqual(self.cli("remove", "example.tone")[0], 0)
        self.assertNotIn("example.tone", plugins_cli._checks(self.ws))

    def test_the_kits_problems_fail_the_command(self):
        self.kit.ok = False
        code, out, _ = self.cli("check", str(self.src), "--run")
        self.assertEqual(code, 1)
        self.assertIn("The conformance kit found problems", out)
        self.assertEqual(self.cli("check", str(self.src), "--run", "--strict")[0], 1)  # still accepted
        self.kit.ok = True
        self.assertEqual(self.cli("check", str(self.src), "--run", "--strict")[0], 0)

    def line(self, pid="example.tone"):
        return next(x for x in self.cli("list")[1].splitlines() if x.startswith(pid))

    def test_add_keeps_the_kits_run_on_the_very_files_added(self):
        self.assertEqual(self.cli("check", str(self.src), "--run")[0], 0)  # not installed: the studio's Python
        code, out, err = self.cli("add", str(self.src))  # a copy: the same files, their times kept
        self.assertEqual(code, 0, err)
        self.assertIn("The conformance kit ran on these very files", out)
        self.assertIn("kit passed (not in its environment)", self.line())
        touch(Path(self.ws) / "work/plugins/example.tone/worker.py")  # the copy edited: not what the kit ran on
        self.assertIn("kit not run since an edit", self.line())
        # a link, likewise; and the kit's run in its own environment then says so
        self.assertEqual(self.cli("add", str(self.src), "--link", "--replace", "--setup")[0], 0)
        self.assertIn("kit passed (not in its environment)", self.line())
        self.assertEqual(self.cli("check", "example.tone", "--run")[0], 0)
        self.assertRegex(self.line(), r"kit passed\s")

    def test_add_never_claims_a_run_on_files_that_changed(self):
        self.assertEqual(self.cli("check", str(self.src), "--run")[0], 0)
        touch(self.src / "worker.py")  # edited after the kit ran
        code, out, _ = self.cli("add", str(self.src), "--link")
        self.assertEqual(code, 0)
        self.assertNotIn("ran on these very files", out)
        self.assertIn("kit not run", self.line())
        self.assertNotIn("kit passed", self.line())
        # a failed run is kept as failed; a later passing run on another folder of that id is not this one's
        self.kit.ok = False
        self.assertEqual(self.cli("check", str(self.src), "--run")[0], 1)
        other = copy_plugin(SDK / "template", self.elsewhere, name="other")
        self.kit.ok = True
        self.assertEqual(self.cli("check", str(other), "--run")[0], 0)
        self.assertEqual(self.cli("add", str(self.src), "--link")[0], 0)
        self.assertIn("kit failed", self.line())
        # replaced by a folder the kit never ran on: the old record, about other files, is dropped
        touch(other / "worker.py")
        self.assertEqual(self.cli("add", str(other), "--replace")[0], 0)
        self.assertIn("kit not run", self.line())
        self.assertNotIn("kit failed", self.line())


class FillIn(SetupCase):
    """What `plugins new` marks "fill in" is named by check (exit 1) and refused by add; the kit still runs on it."""

    def setUp(self):
        super().setUp()
        from kakapo.runtime import scaffold as sc

        self.src = Path(sc.make("me.snr", ["score_quality/1"], ["cpu"], self.elsewhere / "me.snr"))
        self.kit = FakeKit()
        self.patch = mock.patch.object(plugins_cli, "_conformance", return_value=self.kit)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        super().tearDown()

    def fill(self):
        toml = self.src / "plugin.toml"
        text = toml.read_text().replace('code_licence = "fill in"', 'code_licence = "MIT"').replace('weights = "fill in"', 'weights = "none"')
        text = re.sub(r'(en|zh) = "fill in[^"]*"', r'\1 = "A stand-in scorer."', text)
        toml.write_text(text)

    def test_check_names_every_fill_in_and_add_refuses_until_they_are_written(self):
        code, out, err = self.cli("check", str(self.src))
        self.assertEqual(code, 1, out + err)
        said = [x for x in out.splitlines() if "fill in" in x and "still says" in x]
        self.assertEqual(said, ['plugin.toml still says "fill in" for [plugin] code_licence, [about] en, [about] zh, '
                                '[licence] weights: write what only you know there (docs/PLUGINS.md, section 1); check '
                                'exits with 1 until then.'])
        self.assertNotIn("The manifest is valid.", out)
        code, out, _ = self.cli("check", str(self.src), "--run")  # the kit runs on it all the same
        self.assertEqual(code, 1)
        self.assertEqual(len(self.kit.ran), 1)
        self.assertIn("The conformance kit passed.", out)
        for how in ([], ["--link"]):
            code, out, err = self.cli("add", str(self.src), *how)
            self.assertEqual(code, 1)
            self.assertIn("[licence] weights", err)
            self.assertIn("add refuses until then", err)
            self.assertFalse(os.path.lexists(Path(self.ws) / "work/plugins/me.snr"))
        self.fill()
        code, out, _ = self.cli("check", str(self.src))
        self.assertEqual(code, 0)
        self.assertIn("The manifest is valid.", out)
        self.assertNotIn("still says", out)
        self.assertEqual(self.cli("add", str(self.src), "--link")[0], 0)

    def test_fill_ins_are_found_in_any_table(self):
        toml = self.src / "plugin.toml"
        self.fill()
        toml.write_text(toml.read_text() + '[op.x.voice]\ntype = "string"\nlabel = "fill in: what it chooses"\n')
        self.assertEqual(plugins_cli.fill_ins(self.src), ["[[op]] x.voice.label"])
        self.assertEqual(plugins_cli.fill_ins(Path(self.ws) / "nowhere"), [])


class EditedWorker(WorkspaceCase):
    """runtime/pool.py: a worker is started again on the next use after its plugin's files changed."""

    def setUp(self):
        super().setUp()
        self.plugins = install_plugins(self.ws)
        self.pool = make_pool(self.ws)

    def tearDown(self):
        self.pool.stop_all()
        super().tearDown()

    def test_an_edit_gets_a_new_worker_and_nothing_else_does(self):
        tone = make_registry(self.ws).get("test.tone")
        a = self.pool.client(tone)
        self.assertIs(self.pool.client(tone), a)
        (self.plugins / "test.tone" / "notes.md").write_text("not code")  # not a file the worker runs
        (self.plugins / "test.tone" / "__pycache__").mkdir(exist_ok=True)
        (self.plugins / "test.tone" / "__pycache__" / "x.pyc").write_bytes(b"0")
        self.assertIs(self.pool.client(tone), a)
        touch(self.plugins / "test.tone" / "worker.py")
        b = self.pool.client(tone)
        self.assertIsNot(b, a)
        self.assertIs(self.pool.client(tone), b)
        (self.plugins / "test.tone" / "helper.py").write_text("X = 1\n")  # a new module it could import
        self.assertIsNot(self.pool.client(tone), b)

    def test_an_edited_worker_runs_its_new_code(self):
        from tests.test_pool import speak_item

        tone = make_registry(self.ws).get("test.tone")
        r = self.pool.run(tone, "speak/1", [speak_item(self.ws, "hello")])
        self.assertTrue(r["items"][0]["ok"])
        self.assertEqual(self.pool.stats(tone)["runs"], 1)
        touch(self.plugins / "test.tone" / "plugin.toml", "\n# a comment\n")
        self.pool.run(tone, "speak/1", [speak_item(self.ws, "again")])
        self.assertEqual(self.pool.stats(tone)["runs"], 1)  # a new worker made this run

    def test_files_stamp(self):
        folder = self.plugins / "test.tone"
        s = rg.files_stamp(folder)
        self.assertEqual(len(s), 16)
        self.assertEqual(rg.files_stamp(folder), s)
        self.assertEqual(rg.files_stamp(Path(self.ws) / "nowhere"), "")
        (folder / ".venv").mkdir()
        (folder / ".venv" / "x.py").write_text("")
        self.assertEqual(rg.files_stamp(folder), s)
        (folder / "sub").mkdir()
        (folder / "sub" / "m.py").write_text("")
        self.assertNotEqual(rg.files_stamp(folder), s)


# ---------------- kakapo steps

SCORE_TOML = '''[plugin]
id = "trial.score"
name = "Score stand-in"
version = "0.1.0"
protocol = 1
code_licence = "MIT"
[about]
en = "A stand-in score: one plus the seconds it hears."
zh = "测试评分。"
[licence]
weights = "none"
commercial_use = "yes"
outputs = "unrestricted"
[[variant]]
name = "cpu"
backend = "cpu"
python = "3.13"
lock = "locks/cpu.txt"
entry = "worker.py"
memory_gb = 0.1
[[op]]
contract = "score_quality/1"
measure = "MEASURE"
scale = {lowest = 1, highest = 5, better = "higher"}
'''

SCORE_WORKER = '''import soundfile as sf
from _vs_worker import Worker


class Score(Worker):
    plugin = "trial.score@0.1.0"
    variant = "cpu"
    ops = ["score_quality/1"]

    def load(self, weights, cache, tmp, options, progress):
        return {}

    def run_item(self, op, item, options, progress):
        info = sf.info(self.path(item["audio"]))
        y, sr = sf.read(self.path(item["audio"]), dtype="float32")
        return {"score": round(1.0 + len(y) / sr, 3), "flags": [info.subtype, str(sr)]}


if __name__ == "__main__":
    Score().serve()
'''


class Steps(WorkspaceCase):
    """`kakapo steps --set` and `--try` on a stand-in score_quality/1 plugin installed in the workspace with a
    stand-in environment (a link to this interpreter); the registry has no bundled plugins, so no real model is
    ever picked."""

    def setUp(self):
        super().setUp()
        self.env_patch = mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "mlx", "KAKAPO_DEVICE": "cpu"})
        self.env_patch.start()
        steps.refresh()
        steps._state.update(pool=None, own_pool=False)

    def tearDown(self):
        steps.stop()
        steps._state.update(registry=None, pool=None, own_pool=False, unavailable={})
        self.env_patch.stop()
        super().tearDown()

    def add(self, measure="utmos22-strong", set_up=True):
        folder = Path(self.ws) / "work/plugins/trial.score"
        (folder / "locks").mkdir(parents=True)
        (folder / "locks/cpu.txt").write_text("")
        (folder / "plugin.toml").write_text(SCORE_TOML.replace("MEASURE", measure))
        (folder / "worker.py").write_text(SCORE_WORKER)
        shutil.copy(SHIM, folder / "_vs_worker.py")
        reg = rg.Registry(backend="mlx", bundled=None, installed=Path(self.ws) / "work/plugins")
        self.assertEqual(reg.problems, [])
        if set_up:
            env = Path(self.ws) / "work/envs/trial.score-cpu"
            (env / "bin").mkdir(parents=True)
            py = env / "bin" / "python"  # this interpreter with its packages (a bare link would lose its venv's soundfile)
            py.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
            py.chmod(0o755)
            (env / su.DONE).write_text("")
        steps.use(registry=reg)
        return reg.get("trial.score")

    def steps_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch.object(config, "enter_workspace"):
            code = steps.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def wav(self, name, secs, sr=22050):
        f = Path(self.ws) / name
        sf.write(str(f), (0.3 * np.sin(np.arange(int(secs * sr)) / 7)).astype(np.float32), sr, subtype="PCM_16")
        return str(f)

    def test_set_says_saved_but_not_used_and_fails(self):
        self.add(measure="trial.snr-1to5")
        code, out, err = self.steps_cli("--set", "quality=trial.score")
        self.assertEqual(code, 1)
        self.assertIn("step quality: saved, but not used: Score stand-in's score_quality/1 gives measure 'trial.snr-1to5'", err)
        self.assertEqual(steps.chosen("quality"), "trial.score")  # it is kept: it may answer once it is changed
        code, _, err = self.steps_cli("--set", "quality=nobody.here")
        self.assertEqual(code, 1)
        self.assertIn("saved, but not used: no plugin 'nobody.here' is installed here", err)
        code, _, err = self.steps_cli("--set", "nostep=trial.score")
        self.assertEqual(code, 2)
        self.assertIn("There is no step 'nostep'", err)
        self.assertEqual(self.steps_cli("--set", "quality=")[0], 0)  # the default again
        self.assertIsNone(steps.chosen("quality"))

    def test_the_listing_says_a_refusal_only_for_a_plugin_named_for_the_step(self):
        self.add(measure="trial.snr-1to5")

        def listing():
            steps.refresh()
            steps.use(registry=rg.Registry(backend="mlx", bundled=None, installed=Path(self.ws) / "work/plugins"))
            return self.steps_cli()

        code, out, _ = listing()
        self.assertEqual(code, 0)
        self.assertNotIn("trial.snr-1to5", out)  # nothing names it: no refusal line
        self.assertEqual(self.steps_cli("--set", "quality=trial.score")[0], 1)
        out = listing()[1]
        self.assertEqual(out.count("step quality: Score stand-in's score_quality/1 gives measure 'trial.snr-1to5'"), 1, out)
        self.assertEqual(self.steps_cli("--set", "quality=")[0], 0)  # the default again: nothing names it any more
        out = listing()[1]
        self.assertNotIn("trial.snr-1to5", out)
        self.assertNotIn("it is not used for this step", out)

    def test_set_of_a_plugin_that_answers_is_quiet(self):
        self.add()
        code, out, err = self.steps_cli("--set", "quality=trial.score")
        self.assertEqual(code, 0, err)
        self.assertNotIn("saved, but not used", err)
        line = next(x for x in out.splitlines() if x.startswith("quality"))
        self.assertIn("trial.score (named: trial.score)", line)

    def test_set_of_a_plugin_not_set_up_says_so(self):
        self.add(set_up=False)
        code, _, err = self.steps_cli("--set", "quality=trial.score")
        self.assertEqual(code, 1)
        self.assertIn("saved, but not used: Score stand-in is not set up here (`kakapo plugins setup trial.score`)", err)

    def test_try_runs_the_step_as_the_studio_asks_it(self):
        self.add()
        a, b = self.wav("a.wav", 0.5), self.wav("b.wav", 1.25, sr=44100)
        code, out, err = self.steps_cli("--try", "quality", a, b)
        self.assertEqual(code, 0, out + err)
        lines = out.splitlines()
        self.assertIn("step quality: Score stand-in (trial.score, installed", lines[0])
        self.assertIn("32-bit float WAV", lines[0])
        self.assertIn("Its worker starts now", lines[0])
        self.assertEqual([x for x in lines if " answered: " in x],
                         [f"{a}: trial.score answered: score 1.500", f"{b}: trial.score answered: score 2.250"])
        # the worker got what the studio sends: 16 kHz, 32-bit float (speech_models.PluginUTMOS)
        r = steps.run("quality", [{"key": "x", "audio": a}])[0]
        self.assertTrue(r["ok"])
        from kakapo import speech_models

        with mock.patch.object(steps, "run", wraps=steps.run) as ran:
            speech_models.Scorer(asr=False).mos(a)
        sent = ran.call_args[0][1][0]
        self.assertEqual(sorted(sent), ["audio", "key"])

    def test_the_worker_sees_a_float_wav_at_16_khz(self):
        self.add()
        worker = Path(self.ws) / "work/plugins/trial.score/worker.py"
        worker.write_text(SCORE_WORKER.replace('round(1.0 + len(y) / sr, 3)', '{"FLOAT": 4.0}.get(info.subtype, 2.0) + (sr == 16000) * 0.5'))
        code, out, _ = self.steps_cli("--try", "quality", self.wav("a.wav", 0.5))
        self.assertEqual(code, 0, out)
        self.assertIn("score 4.500", out)

    def test_try_when_no_plugin_answers(self):
        self.add(measure="trial.snr-1to5")
        code, out, err = self.steps_cli("--try", "quality", self.wav("a.wav", 0.5))
        self.assertEqual(code, 1)
        self.assertIn("Scoring recording quality needs a model that is set up here", err)
        self.assertEqual(self.steps_cli("--try", "chat", self.wav("b.wav", 0.5))[0], 2)  # one file is not enough for it
        self.assertEqual(self.steps_cli("--try", "quality", "/no/such.wav")[0], 2)

    def test_a_failed_item_fails_the_command(self):
        self.add()
        worker = Path(self.ws) / "work/plugins/trial.score/worker.py"
        worker.write_text(SCORE_WORKER.replace("        info = sf.info", "        raise WorkerError('invalid', 'This clip is too short.')\n        info = sf.info")
                          .replace("from _vs_worker import Worker", "from _vs_worker import Worker, WorkerError"))
        code, out, _ = self.steps_cli("--try", "quality", self.wav("a.wav", 0.5))
        self.assertEqual(code, 1)
        self.assertIn("trial.score answered: failed: This clip is too short.", out)

    def test_the_listing_is_kakapo_steps(self):
        self.assertEqual(cli.COMMANDS["steps"][0], "kakapo.services.steps")
        self.add()
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(config, "enter_workspace"), mock.patch.object(config, "use_models_dir"):
            self.assertEqual(cli.main(["steps"]), 0)
        self.assertIn("quality", out.getvalue())
