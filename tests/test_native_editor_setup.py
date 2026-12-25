"""scripts/windows/native_editor.py: a setup that fails, or is stopped anywhere, leaves the editor in use working, and
no folder it did not make is ever touched. No download: uv is stood in for."""
import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("native_editor", ROOT / "scripts/windows/native_editor.py")
ne = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ne)


class BundleTargetTest(unittest.TestCase):
    def test_windows_uses_python_abi_on_arm_host(self):
        spec = importlib.util.spec_from_file_location("bundle_editor", ROOT / "scripts/windows/bundle_editor.py")
        bundle = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, native_editor=ne):
            spec.loader.exec_module(bundle)
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(bundle.platform, "machine", return_value="ARM64"):
            with mock.patch.object(bundle.sysconfig, "get_platform", return_value="win-amd64"):
                self.assertEqual(bundle.build_target(), ("windows", f"cpython-{ne.PYTHON}-windows-x86_64-none"))
            with mock.patch.object(bundle.sysconfig, "get_platform", return_value="win-arm64"):
                with self.assertRaisesRegex(RuntimeError, "x64 Python"):
                    bundle.build_target()


class Uv:
    """Answers as uv and the new interpreter do. fail: the word in a command that then fails (or, raised, stops it)."""

    def __init__(self, version, fail=None, stop=False):
        self.version, self.fail, self.stop, self.seen, self.probes = version, fail, stop, [], 0

    def __call__(self, argv, env, cwd, **kw):
        self.seen.append((argv, env))
        word = "probe" if "-c" in argv else argv[2] if argv[1] == "pip" else argv[1]
        if word == "probe":
            self.probes += 1
            word += str(self.probes)
        if word == self.fail:
            if self.stop:
                raise KeyboardInterrupt
            return SimpleNamespace(returncode=1)
        if word == "venv":
            python = ne.env_python(argv[-1])
            python.parent.mkdir(parents=True)
            python.write_text(self.version)
        elif word == "install" and str(argv[-1]).endswith(".whl"):
            site = Path(argv[argv.index("--python") + 1]).parents[1]
            site /= "Lib/site-packages" if os.name == "nt" else "lib/python3.13/site-packages"
            for name in ("kakapo", "kakapo_plugin", "vs_conformance", "numpy"):
                (site / name).mkdir(parents=True)
        elif word == "build":
            Path(argv[argv.index("--out-dir") + 1], "kakapo-1-py3-none-any.whl").write_bytes(b"wheel")
        return SimpleNamespace(returncode=0, stdout=str(Path(argv[0]).parent / "server.py") + "\n" if "-c" in argv else "")


class SetApartTest(unittest.TestCase):
    def test_a_worker_is_given_kakapo_without_the_editors_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            site, app = Path(tmp).resolve() / "lib/site-packages", Path(tmp).resolve() / "app"
            for name in ("kakapo", "kakapo_plugin", "vs_conformance", "numpy"):
                (site / name).mkdir(parents=True)
                (site / name / "__init__.py").write_text("")
            ne.set_apart(site, app)
            self.assertEqual(sorted(p.name for p in app.iterdir()), ["kakapo", "kakapo_plugin", "vs_conformance"])
            code = "import site, sys; site.addsitedir(sys.argv[1]); import kakapo, numpy; print(kakapo.__file__); print(numpy.__file__)"
            said = subprocess.check_output([sys.executable, "-I", "-S", "-c", code, str(site)], text=True).splitlines()
            self.assertEqual([Path(p).parents[1] for p in said], [app, site])


class SetupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.into = Path(tmp.name).resolve() / "Kakapo 安装"
        self.now, self.staged, self.old = (self.into / n for n in (".venv", ".venv-new", ".venv-old"))

    def setup_(self, uv):
        with contextlib.redirect_stdout(io.StringIO()):
            return ne.setup(self.into, "uv", ROOT, run=uv)

    def assert_works(self, version):
        self.assertEqual(ne.env_python(self.now).read_text(), version)
        self.assertEqual(ne.state(self.now), "ready")
        self.assertFalse([p.name for p in self.into.iterdir() if p.name in (".venv-new", ".venv-old") or p.name.startswith(".build-")])

    def test_first_setup_and_update(self):
        uv = Uv("1")
        self.assertEqual(self.setup_(uv), self.into / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
        self.assert_works("1")
        install = next(a for a, _ in uv.seen if a[1:3] == ["pip", "install"])
        self.assertIn(str(ROOT / "requirements" / ne.LOCK), install)
        self.assertTrue(all("PYTHONPATH" not in env and env["UV_NO_CONFIG"] == "1" for _, env in uv.seen))
        self.setup_(Uv("2"))
        self.assert_works("2")

    def test_hashes_are_required_exactly_where_the_list_has_them(self):
        for windows, lock in ((True, "windows-editor-py313.txt"), (False, "macos-editor-py313.txt")):
            text = (ROOT / "requirements" / lock).read_text(encoding="utf-8")
            self.assertEqual("--hash=sha256:" in text, windows, lock)
            uv = Uv("1")
            with mock.patch.object(ne, "LOCK", lock), mock.patch.object(ne, "HASHED", windows):
                self.setup_(uv)
            install = next(a for a, _ in uv.seen if a[1:3] == ["pip", "install"])
            self.assertEqual("--require-hashes" in install, windows)
        self.assertEqual(ne.HASHED, os.name == "nt")

    def test_any_failure_or_stop_keeps_the_editor_in_use(self):
        for step in ("venv", "install", "build", "check", "probe1", "probe2"):
            for stop in (False, True):
                with self.subTest(step=step, stop=stop):
                    self.setup_(Uv("1"))
                    with self.assertRaises(KeyboardInterrupt if stop else ne.SetupError):
                        self.setup_(Uv("2", step, stop))
                    self.assertEqual(ne.env_python(self.now).read_text(), "1")
                    self.assertEqual(ne.state(self.now), "ready")
                    self.setup_(Uv("3"))
                    self.assert_works("3")

    def test_a_setup_killed_between_any_two_steps_is_recovered(self):
        def make(env, version, ready):
            env.mkdir(parents=True)
            ne.write_mark(env, ready=ready)
            (env / "v").write_text(version)
        for now, staged, old in ((None, False, True), (False, None, True), (True, False, None), (True, None, True), (False, None, None)):
            with self.subTest(now=now, staged=staged, old=old), tempfile.TemporaryDirectory() as d:
                a, b, c = (Path(d) / n for n in ("now", "staged", "old"))
                for env, name, ready in ((a, "now", now), (b, "staged", staged), (c, "old", old)):
                    if ready is not None:
                        make(env, name, ready)
                ne.recover(a, b, c)
                self.assertEqual((a / "v").read_text() if a.exists() else None, "now" if now else "old" if old else None)
                self.assertFalse(b.exists() or c.exists())

    def test_a_folder_made_by_something_else_is_never_touched(self):
        for name in (".venv", ".venv-new", ".venv-old"):
            for note in (None, "", "{}", "[]", '{"ready": true}', '{"made_by": "uv", "ready": false}'):
                with self.subTest(name=name, note=note), tempfile.TemporaryDirectory() as d:
                    into, uv = Path(d).resolve(), Uv("1")
                    for other in (".venv", ".venv-new", ".venv-old"):  # beside it, ones that would be cleaned up
                        (into / other).mkdir()
                        (into / other / "sentinel").write_text(other)
                        ne.write_mark(into / other, ready=False)
                    (into / name / ne.MARK).unlink()
                    if note is not None:
                        (into / name / ne.MARK).write_text(note)
                    with self.assertRaisesRegex(ne.SetupError, "not made by this script. Nothing was changed"), \
                            contextlib.redirect_stdout(io.StringIO()):
                        ne.setup(into, "uv", ROOT, run=uv)
                    self.assertEqual(uv.seen, [])
                    for other in (".venv", ".venv-new", ".venv-old"):
                        self.assertEqual((into / other / "sentinel").read_text(), other)

    def test_a_link_is_never_followed(self):
        outside = self.into.parent / "outside"
        outside.mkdir()
        ne.write_mark(outside, ready=True)
        (outside / "sentinel").write_text("x")
        self.into.mkdir()
        for env in (self.now, self.staged, self.old):
            try:
                env.symlink_to(outside, target_is_directory=True)
            except OSError:
                self.skipTest("this account cannot make links")
            with self.assertRaises(ne.SetupError):
                self.setup_(Uv("1"))
            self.assertTrue(env.is_symlink())
            env.unlink()
        self.setup_(Uv("1"))
        (self.now / "inner").symlink_to(outside, target_is_directory=True)
        self.setup_(Uv("2"))
        self.assertEqual((outside / "sentinel").read_text(), "x")

    def test_an_interrupted_deletion_can_be_finished(self):
        self.setup_(Uv("1"))
        real = ne.shutil.rmtree

        def in_use(path, *args, **kw):
            if ".venv-old" in str(path):
                raise PermissionError("in use")
            real(path, *args, **kw)
        with mock.patch.object(ne.shutil, "rmtree", in_use):
            self.setup_(Uv("2"))  # the earlier one cannot be deleted yet: that is not a failure
        self.assertEqual(ne.env_python(self.now).read_text(), "2")
        self.assertNotEqual(ne.state(self.old), "foreign")
        self.setup_(Uv("3"))
        self.assert_works("3")

    def test_an_editor_that_is_running_is_kept(self):
        self.setup_(Uv("1"))
        with mock.patch.object(ne.os, "rename", side_effect=PermissionError), self.assertRaisesRegex(ne.SetupError, "Close Kakapo"):
            self.setup_(Uv("2"))
        self.assertEqual(ne.env_python(self.now).read_text(), "1")

    def test_one_setup_at_a_time(self):
        self.into.mkdir()
        with ne.one_at_a_time(self.into), self.assertRaisesRegex(ne.SetupError, "already running"):
            self.setup_(Uv("1"))

    def test_the_help_shows_its_paths_whole(self):
        r = subprocess.run([ne.sys.executable, "-W", "error", str(ROOT / "scripts/windows/native_editor.py"), "--help"],
                           capture_output=True, text=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("<into>/.venv/Scripts/python.exe -X utf8", r.stdout)
        self.assertNotIn("\\", r.stdout)


if __name__ == "__main__":
    unittest.main()
