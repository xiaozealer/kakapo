"""The editor on native Windows (docs/design/DESKTOP.md): what can be checked on every computer. The real thing, with
Windows' own files, processes and packages, is scripts/windows/native_editor.py."""
import errno
import json
import os
import re
import ssl
import subprocess
import sys
import threading
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import soundfile as sf
from kakapo_plugin import _vs_worker

from kakapo import cli, config, exports, models, portable
from kakapo.project.artifacts import ArtifactStore
from kakapo.runtime import manifest_rules, registry, share, weights
from tests.helpers import WorkspaceCase

ROOT = Path(__file__).resolve().parents[1]
LOCKS = ROOT / "requirements"


class WithoutUnixTest(WorkspaceCase):
    def test_the_editor_starts_and_keeps_a_project_and_offers_only_what_has_a_windows_build(self):
        # A process of its own: the change reaches the whole interpreter.
        env = {k: v for k, v in os.environ.items() if not k.startswith("KAKAPO_")}
        env.update(KAKAPO_WORKSPACE=str(self.ws), PYTHONUTF8="1", HF_HUB_OFFLINE="1",
                   PYTHONPATH=os.pathsep.join(map(str, (ROOT / "src", ROOT / "sdk", ROOT / "sdk/conformance", ROOT))))
        r = subprocess.run([sys.executable, str(ROOT / "tests/windows_like.py"), str(self.ws)], env=env, cwd=self.ws,
                           capture_output=True, text=True, encoding="utf-8", timeout=180)
        self.assertEqual(r.returncode, 0, r.stdout[-2000:] + r.stderr[-6000:])
        got = json.loads(re.search(r"^RESULT (.*)$", r.stdout, re.M)[1])
        self.assertEqual(got["platform"].split("-")[0], "windows")
        self.assertTrue(got["page"])
        self.assertEqual((got["clips"], got["reopened"].split()[0]), (1, "夜航"))
        # an NVIDIA card was reported: what a Linux computer with one is offered, and nothing else
        linux = {p.id: p for p in registry.Registry(backend="cuda", platform="linux-x86_64", installed=False).plugins() if p.variant}
        self.assertEqual({k for k, v in got["plugins"].items() if v != "remote"}, {
            k for k, p in linux.items() if p.variant.backend != "remote" and p.manifest.runtime is None})  # runtimes are listed apart
        self.assertLessEqual({"voxcpm2", "dots-edit", "asr", "recognition", "emotion", "music-removal", "diarize", "director-2b"}, set(got["entries"]))
        # what Windows cannot confine or publish safely is off, not weaker; the launch secret is consumed all the same
        self.assertFalse(got["sandbox"][0])
        self.assertFalse(got["files"])
        self.assertFalse(got["token"])
        self.assertGreater(got["skills"], 0)


class PlatformNameTest(unittest.TestCase):
    def test_windows_machine_names_become_the_ones_manifests_use(self):
        # what the Python is built for, not the chip: Windows on ARM runs the x86_64 app, and its builds
        for chip, built, want in (("AMD64", "win-amd64", "windows-x86_64"), ("ARM64", "win-amd64", "windows-x86_64"),
                                  ("ARM64", "win-arm64", "windows-aarch64")):
            with mock.patch.object(sys, "platform", "win32"), mock.patch("platform.machine", return_value=chip), \
                    mock.patch("sysconfig.get_platform", return_value=built):
                self.assertEqual(manifest_rules.current_platform(), want)
                self.assertEqual(_vs_worker.this_platform(), want)

    def test_the_name_can_be_locked_for(self):
        from kakapo.runtime.plugins_cli import TRIPLES
        self.assertIn("windows-x86_64", TRIPLES)


class CommandLineTest(unittest.TestCase):
    def run_cli(self, utf8):
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(sys, "flags", SimpleNamespace(utf8_mode=utf8)), \
                mock.patch.dict(os.environ, {"PYTHONUTF8": ""}), mock.patch("sys.stderr"), mock.patch("builtins.print"), \
                mock.patch.object(portable, "windows_certificates") as certificates:
            got = cli.main(["--version"]), os.environ["PYTHONUTF8"]
        self.assertEqual(certificates.called, got[0] == 0)
        return got

    def test_text_is_never_read_in_a_code_page(self):
        self.assertEqual(self.run_cli(0)[0], 2)
        self.assertEqual(self.run_cli(1), (0, "1"))

    def test_a_library_loads_while_the_worker_waits_for_a_request(self):
        # On Windows numpy looks at stdin as it is loaded, and waits for as long as another thread reads that pipe.
        code = """if True:
            import os, sys, threading
            sys.path.insert(0, sys.argv[1])
            from _vs_worker import Worker
            real, os.name = os.name, "nt"
            requests = Worker()._take_stdin()
            os.name = real
            got = []
            reader = threading.Thread(target=lambda: got.append(requests.readline()), daemon=True)
            reader.start()
            import numpy
            print("loaded", os.read(0, 1), flush=True)
            reader.join(20)
            print(got, flush=True)
        """
        folder = Path(cli.__file__).parent / "plugins" / "kakapo.transformers"
        p = subprocess.Popen([sys.executable, "-c", code, str(folder)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        killer = threading.Timer(60, p.kill)
        killer.start()
        try:
            self.assertEqual(p.stdout.readline().strip(), "loaded b''")
            self.assertEqual(p.communicate("request\n")[0].strip().replace("\\r", ""), "[b'request\\n']")
        finally:
            killer.cancel()
            p.kill()
            p.wait()

    def test_windows_checks_the_certificates_of_outgoing_requests(self):
        context = ssl.create_default_context()
        fake = SimpleNamespace(SSLContext=mock.Mock(return_value=context))
        self.addCleanup(setattr, urllib.request, "_opener", urllib.request._opener)
        with mock.patch.dict(sys.modules, {"truststore": fake}):
            portable.windows_certificates()
        fake.SSLContext.assert_called_once_with(ssl.PROTOCOL_TLS_CLIENT)
        self.assertIn(context, [getattr(h, "_context", None) for h in urllib.request._opener.handlers])
        self.assertIsNot(ssl.SSLContext, fake.SSLContext)  # the Studio's own server keeps Python's
        with mock.patch.dict(sys.modules, {"truststore": None}):
            portable.windows_certificates()  # no package: nothing changes

    def test_tools_never_use_workspace_relative_search_folders(self):
        folders = r'C:\Windows\System32;;.;.\bin;C:tools;bin;\tools;"D:\Audio Tools";'
        with mock.patch.dict(os.environ, {"PATH": folders}):
            portable.windows_tool_path()
            self.assertEqual(os.environ["NoDefaultCurrentDirectoryInExePath"], "1")
            self.assertEqual(os.environ["PATH"], r'C:\Windows\System32;"D:\Audio Tools"')


class FilesTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.dir = Path(self.ws)

    def test_a_link_is_never_opened(self):
        target, link = self.dir / "real.wav", self.dir / "link.wav"
        target.write_bytes(b"a\r\nb\x1ac")  # bytes a text-mode descriptor would change
        with portable.open_regular(target) as f:
            self.assertEqual(f.read(), b"a\r\nb\x1ac")
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("this account cannot make links")
        with self.assertRaises(OSError):
            portable.open_regular(link)
        with mock.patch.object(portable, "os", _without(os, "O_NOFOLLOW")), self.assertRaises(OSError) as refused:
            portable.open_regular(link)
        self.assertEqual(refused.exception.errno, errno.ELOOP)
        with self.assertRaises(OSError):
            portable.open_regular(self.dir)

    def junction(self, link, target):
        """A real junction on Windows; elsewhere a link that only os.path.isjunction reports, as Windows answers."""
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
            return
        link.symlink_to(target, target_is_directory=True)
        real, seen = os.path.islink, str(link)
        for owner, name, new in ((os.path, "islink", lambda p: str(p) != seen and real(p)),
                                 (os.path, "isjunction", lambda p: str(p) == seen),
                                 (Path, "is_symlink", lambda p: str(p) != seen and real(p))):
            patch = mock.patch.object(owner, name, new)
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_junction_out_of_a_plugin_is_found(self):
        outside, plugin = self.dir / "outside", self.dir / "plugin"
        outside.mkdir()
        plugin.mkdir()
        (outside / "secret").write_text("x")
        self.junction(plugin / "data", outside)
        self.assertFalse((plugin / "data").is_symlink())
        self.assertTrue(portable.is_link(plugin / "data"))
        self.assertEqual(manifest_rules.links_leaving(plugin), ["data"])
        self.assertIsNone(manifest_rules.within(plugin, "data/secret"))

    @unittest.skipUnless(os.name == "nt", "Windows' own junctions")
    def test_deleting_a_folder_leaves_what_its_junction_leads_to(self):
        outside, folder = self.dir / "outside", self.dir / "folder"
        outside.mkdir()
        folder.mkdir()
        (outside / "keep").write_text("x")
        self.junction(folder / "j", outside)
        self.junction(self.dir / "top", outside)
        models.remove_folder(folder)
        self.assertFalse(folder.exists())
        with self.assertRaises(OSError):
            models.remove_folder(self.dir / "top")
        self.assertEqual((outside / "keep").read_text(), "x")

    def test_a_name_that_changes_while_it_is_opened_is_refused_without_o_nofollow(self):
        a, b = self.dir / "a", self.dir / "b"
        a.write_bytes(b"a")
        b.write_bytes(b"b")
        fake = _without(os, "O_NOFOLLOW")
        fake.lstat = lambda _path: os.lstat(b)
        with mock.patch.object(portable, "os", fake), self.assertRaises(OSError) as refused:
            portable.open_regular(a)
        self.assertEqual(refused.exception.errno, errno.ELOOP)

    def test_a_file_in_use_is_waited_for_and_never_half_replaced(self):
        src, dst = self.dir / "new", self.dir / "old"
        src.write_text("new")
        dst.write_text("old")
        real, calls = os.replace, []

        def busy_twice(a, b):
            calls.append(a)
            if len(calls) < 3:
                raise PermissionError(errno.EACCES, "in use")
            real(a, b)
        with mock.patch.object(portable, "WINDOWS", True), mock.patch.object(portable.os, "replace", busy_twice):
            portable.replace(src, dst)
        self.assertEqual((len(calls), dst.read_text()), (3, "new"))
        src.write_text("newer")
        with mock.patch.object(portable, "WINDOWS", True), mock.patch.object(portable, "PATIENCE_S", 0.1), \
                mock.patch.object(portable.os, "replace", side_effect=PermissionError(errno.EACCES, "in use")), \
                self.assertRaises(PermissionError):
            portable.replace(src, dst)
        self.assertEqual((dst.read_text(), src.read_text()), ("new", "newer"))

    def test_a_recording_that_cannot_be_deleted_stays_whole(self):
        store = ArtifactStore(self.ws)
        wav = self.dir / "take.wav"
        sf.write(wav, np.zeros(4800, "float32"), 48000)
        key = store.put(wav)
        with mock.patch.object(portable, "remove", side_effect=PermissionError(errno.EACCES, "in use")), self.assertRaises(PermissionError):
            store.collect()
        self.assertTrue(store.path(key).is_file())
        self.assertEqual(store.collect(), [key])

    def test_sharing_is_optional(self):
        folder = self.dir / "envs" / "a"
        folder.mkdir(parents=True)
        (folder / "x.bin").write_bytes(os.urandom(share.MIN_BYTES * 2))
        real = os.lstat

        def lstat(p):  # as Windows answers: no st_blocks
            st = real(p)
            return SimpleNamespace(**{k: getattr(st, k) for k in ("st_mode", "st_size", "st_dev", "st_ino", "st_atime_ns", "st_mtime_ns", "st_ctime_ns")})
        with mock.patch.object(share, "fcntl", None), mock.patch.object(share.sys, "platform", "win32"), mock.patch.object(share.os, "lstat", lstat):
            self.assertEqual(share.share([folder]), {"supported": False, "files": 0, "bytes": 0})
            seen = share.survey([folder])
            self.assertFalse(seen["exact"])
            self.assertEqual(seen["shown"], share.MIN_BYTES * 2)
            copied = weights.seed(folder, self.dir / "copy")
        self.assertEqual((copied["files"], copied["cloned"]), (1, 0))
        self.assertEqual((self.dir / "copy/x.bin").read_bytes(), (folder / "x.bin").read_bytes())

    def test_windows_runs_only_the_ffmpeg_of_the_package(self):
        exe, private = self.dir / "ffmpeg-win-x86_64-v7.1.exe", self.dir / "AppData"
        exe.write_bytes(b"tool")
        planted = Path(self.ws) / "work/bin/ffmpeg.exe"  # came with a workspace, and has the same size
        planted.parent.mkdir(parents=True)
        planted.write_bytes(b"evil")
        with mock.patch.object(portable, "WINDOWS", True), mock.patch("shutil.which", return_value=None) as which, \
                mock.patch("imageio_ffmpeg.get_ffmpeg_exe", return_value=str(exe)), \
                mock.patch.dict(os.environ, {"LOCALAPPDATA": str(private), "PATH": "before"}):
            def tool():
                os.environ["PATH"] = "before"
                config.ensure_ffmpeg()
                self.assertEqual(os.environ["NoDefaultCurrentDirectoryInExePath"], "1")
                return Path(os.environ["PATH"].split(os.pathsep)[0]) / "ffmpeg.exe"
            which.return_value = "ffmpeg.EXE"  # a relative match in the workspace cannot replace the bundled binary
            made = tool()
            which.return_value = None
            self.assertTrue(made.is_relative_to(private))
            self.assertEqual(made.read_bytes(), b"tool")
            self.assertEqual([p.name for p in made.parent.iterdir()], ["ffmpeg.exe"])
            made.write_bytes(b"evil")  # changed later, the size is the same
            self.assertEqual(tool().read_bytes(), b"tool")
            exe.write_bytes(b"newer tool")  # an update of the package
            self.assertEqual(tool().read_bytes(), b"newer tool")
            exe.write_bytes(b"third")  # one that cannot be put in place is not used at all
            with mock.patch.object(portable, "replace", side_effect=PermissionError(errno.EACCES, "in use")):
                os.environ["PATH"] = "before"
                config.ensure_ffmpeg()
                self.assertEqual(os.environ["PATH"], "before")
        self.assertEqual(planted.read_bytes(), b"evil")  # never touched, never on the PATH

    def test_a_shared_cache_that_cannot_be_linked_does_not_stop_the_studio(self):
        shared = self.dir / "shared"
        repo = next(r for b in models.ENV_HOMES for m in models.entries(b) if m["weights"][0] == "cache" for r in m["weights"][1])
        (shared / ("models--" + repo.replace("/", "--")) / "snapshots").mkdir(parents=True)
        said = []
        with mock.patch.object(models, "shared_hf_cache", return_value=shared), \
                mock.patch.object(models, "_take_over", side_effect=OSError(errno.EPERM, "A required privilege is not held")):
            self.assertEqual(models.centralize(log=said.append), [])
        self.assertIn(repo, said[0])


class NamesTest(unittest.TestCase):
    def test_a_title_is_never_a_windows_device(self):
        for title in ("con", "NUL", "com1", "Lpt9", "aux.take", "CON .x"):
            self.assertTrue(exports.safe_title(title).startswith("_"), title)
        for title in ("Concert", "com10", "Console", "夜航"):
            self.assertEqual(exports.safe_title(title), title)

    def test_explorer_shows_an_export(self):
        with mock.patch("os.path.isdir", return_value=False):
            self.assertEqual(exports.reveal_command(r"C:\a b\x.mp3", "win32", lambda n: n), ["explorer.exe", "/select,", r"C:\a b\x.mp3"])
            self.assertIsNone(exports.reveal_command(r"C:\x.mp3", "win32", lambda n: None))

    def test_environments_have_windows_paths(self):
        with mock.patch.object(portable, "WINDOWS", True):
            self.assertEqual(portable.env_python("env"), Path("env/Scripts/python.exe"))
            self.assertEqual(portable.site_packages("env", "3.13"), Path("env/Lib/site-packages"))


class LockTest(unittest.TestCase):
    def pins(self, name):
        return dict(re.findall(r"^([a-z0-9][a-z0-9._-]*)==([^\s;\\]+)", (LOCKS / name).read_text(encoding="utf-8"), re.M))

    def test_the_windows_editor_is_the_mac_editor_plus_what_windows_needs(self):
        mac, windows = self.pins("macos-editor-py313.txt"), self.pins("windows-editor-py313.txt")
        self.assertEqual({k: windows.get(k) for k in mac}, mac)
        self.assertEqual(set(windows) - set(mac), {"colorama", "win32-setctime", "cryptography"})
        self.assertGreaterEqual(int(windows["cryptography"].split(".")[0]), 42)

    def test_every_package_is_hashed_and_none_is_a_model_runtime(self):
        text = (LOCKS / "windows-editor-py313.txt").read_text(encoding="utf-8")
        entries = re.split(r"^(?=[a-z0-9])", text, flags=re.M)[1:]
        self.assertTrue(all("--hash=sha256:" in e for e in entries))
        self.assertFalse(re.search(r"^(torch|triton|nvidia|onnxruntime|ctranslate2|mlx)", text, re.M))


def _without(module, *names):
    return SimpleNamespace(**{k: getattr(module, k) for k in dir(module) if k not in names})


if __name__ == "__main__":
    unittest.main()
