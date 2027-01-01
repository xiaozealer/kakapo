"""Weights published as plain files (source = "url", [[variant.weights.files]]): read from the manifest, fetched and
checked by runtime/files.py from a file server on this computer, set up and removed as Hugging Face weights are, kept
in the entry's own folder or in PyTorch's hub cache (store = "torch_hub"). Nothing leaves this computer."""
import hashlib
import io
import os
import shutil
import sys
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from kakapo import models
from kakapo.runtime import files as fl
from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg
from kakapo.runtime import setup as su
from tests.helpers import WorkspaceCase
from tests.test_plugin_setup import SDK, StandIns

HAVE_TOML = mf.tomllib is not None
CHECKPOINT = b"weights " * 5000
CODE = {"hubconf.py": b"dependencies = []\n", "pkg/model.py": b"X = 1\n"}
ZIP = io.BytesIO()
with zipfile.ZipFile(ZIP, "w") as z:  # as GitHub serves a tag: one top folder
    for name, body in CODE.items():
        z.writestr(f"someone-code-abc1234/{name}", body)
ZIP = ZIP.getvalue()


def sha(b):
    return hashlib.sha256(b).hexdigest()


def tree(content: dict) -> str:
    """The tree hash as docs/PLUGINS.md defines it, written out again here: per file in order of its relative POSIX
    path's UTF-8 bytes, the path, NUL, the size in decimal, NUL, the bytes, all into one sha256."""
    h = hashlib.sha256()
    for path in sorted(content, key=lambda x: x.encode("utf-8")):
        h.update(path.encode("utf-8") + b"\0" + str(len(content[path])).encode() + b"\0" + content[path])
    return h.hexdigest()


TREE = tree(CODE)  # what the code entry pins: its unpacked content, not the archive's bytes


class Server:
    """A file server on 127.0.0.1 that honours Range and counts what it was asked."""

    def __init__(self, blobs):
        self.blobs, self.asked = blobs, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.asked.append((self.path, self.headers.get("Range")))
                body = outer.blobs.get(self.path)
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                start = int(self.headers["Range"].split("=")[1].split("-")[0]) if self.headers.get("Range") else 0
                if start >= len(body) and start:
                    self.send_response(416)
                    self.end_headers()
                    return
                self.send_response(206 if start else 200)
                self.send_header("Content-Length", str(len(body) - start))
                self.end_headers()
                self.wfile.write(body[start:])

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class FilesCase(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.srv = Server({"/ckpt.pt": CHECKPOINT, "/code.zip": ZIP})
        self.addCleanup(self.srv.close)
        self.files = (mf.File("code", f"{self.srv.url}/code.zip", TREE, 0.01, "zip"),
                      mf.File("checkpoints/ckpt.pt", f"{self.srv.url}/ckpt.pt", sha(CHECKPOINT), 0.04))


class Fetch(FilesCase):
    def test_files_are_fetched_checked_unpacked_and_noted(self):
        folder = Path(self.ws) / "hub"
        self.assertFalse(fl.ready(folder, self.files))
        self.assertEqual(fl.fetch(folder, self.files), {"code": "fetched", "checkpoints/ckpt.pt": "fetched"})
        self.assertTrue(fl.ready(folder, self.files))
        self.assertEqual((folder / "checkpoints/ckpt.pt").read_bytes(), CHECKPOINT)
        self.assertEqual((folder / "code/hubconf.py").read_text(), "dependencies = []\n")  # the archive's top folder is the path
        self.assertTrue((folder / "code/pkg/model.py").is_file())
        self.assertFalse(any(p.name.endswith(fl.PART) for p in folder.rglob("*")))
        asked = len(self.srv.asked)
        self.assertEqual(fl.fetch(folder, self.files), {"code": "ready", "checkpoints/ckpt.pt": "ready"})
        self.assertEqual(len(self.srv.asked), asked)  # ready is read from the notes: nothing asked, nothing hashed again
        self.assertEqual(fl.on_disk(folder, self.files), len(CHECKPOINT) + len("dependencies = []\n") + len("X = 1\n"))

    def test_a_file_that_is_not_the_one_asked_for_is_never_kept(self):
        folder = Path(self.ws) / "w"
        bad = mf.File("ckpt.pt", f"{self.srv.url}/ckpt.pt", "0" * 64, 0.04)
        with self.assertRaises(fl.FilesError) as e:
            fl.fetch(folder, [bad])
        self.assertIn("is not the file asked for", str(e.exception))
        self.assertEqual(sorted(p.name for p in folder.iterdir()), [])  # nor its part: the next try starts again
        with self.assertRaises(fl.FilesError):
            fl.fetch(folder, [mf.File("x.pt", f"{self.srv.url}/missing.pt", "0" * 64, 1)])

    def test_a_file_the_library_already_fetched_is_checked_and_kept(self):
        folder = Path(self.ws) / "hub"
        (folder / "checkpoints").mkdir(parents=True)
        (folder / "checkpoints/ckpt.pt").write_bytes(CHECKPOINT)
        self.assertEqual(fl.fetch_file(folder, self.files[1]), "found")
        self.assertEqual(self.srv.asked, [])
        self.assertTrue(fl.file_ready(folder, self.files[1]))
        (folder / "checkpoints/ckpt.pt").write_bytes(b"changed")  # another size than when it was checked: not ready
        self.assertFalse(fl.file_ready(folder, self.files[1]))

    def test_a_stopped_download_goes_on_from_where_it_stopped(self):
        folder = Path(self.ws) / "w"
        folder.mkdir()
        (folder / ("ckpt.pt" + fl.PART)).write_bytes(CHECKPOINT[:1000])
        f = mf.File("ckpt.pt", f"{self.srv.url}/ckpt.pt", sha(CHECKPOINT), 0.04)
        self.assertEqual(fl.fetch_file(folder, f), "fetched")
        self.assertEqual(self.srv.asked, [("/ckpt.pt", "bytes=1000-")])
        self.assertEqual((folder / "ckpt.pt").read_bytes(), CHECKPOINT)
        with self.assertRaises(fl.Stopped):
            fl.fetch_file(Path(self.ws) / "v", f, should_stop=lambda: True)

    def test_the_child_process_fetches_as_the_downloader_does(self):
        folder = Path(self.ws) / "hub"
        su.run_command(models.download_command({"weights": ("files", self.files, lambda: folder)}))
        self.assertTrue(fl.ready(folder, self.files))
        with self.assertRaises(RuntimeError) as e:
            su.run_command(fl.command(folder, [mf.File("y.pt", f"{self.srv.url}/ckpt.pt", "1" * 64, 1)]))
        self.assertIn("is not the file asked for", str(e.exception))

    def test_an_archive_cannot_write_outside_its_folder(self):
        evil = io.BytesIO()
        with zipfile.ZipFile(evil, "w") as z:
            z.writestr("../outside.txt", "no")
        self.srv.blobs["/evil.zip"] = evil.getvalue()
        with self.assertRaises(fl.FilesError):
            fl.fetch(Path(self.ws) / "w", [mf.File("code", f"{self.srv.url}/evil.zip", sha(evil.getvalue()), 0, "zip")])
        self.assertFalse((Path(self.ws) / "outside.txt").exists())

    def test_macos_attribute_files_beside_an_unpacked_folder_do_not_count(self):
        """On exFAT macOS writes a hidden `._<name>` beside each new file and folder; here the archive carries them."""
        import tarfile

        names = ["._top", "top/._pkg", *(f"top/{n}" for n in CODE), "top/._hubconf.py", "top/pkg/._model.py"]
        zipped, tarred = io.BytesIO(), io.BytesIO()
        with zipfile.ZipFile(zipped, "w") as z, tarfile.open(fileobj=tarred, mode="w:gz") as t:
            for name in names:
                body = CODE.get(name.removeprefix("top/"), b"attributes")
                z.writestr(name, body)
                info = tarfile.TarInfo(name)
                info.size = len(body)
                t.addfile(info, io.BytesIO(body))
        for kind, blob in (("zip", zipped), ("tar.gz", tarred)):
            self.srv.blobs[f"/mac.{kind}"] = blob.getvalue()
            folder = Path(self.ws) / kind
            fl.fetch(folder, [mf.File("code", f"{self.srv.url}/mac.{kind}", TREE, 0, kind)])
            self.assertTrue((folder / "code/hubconf.py").is_file())

    def test_a_tar_gz_keeps_a_program_runnable_and_holds_no_links(self):
        """A program's release (audio.cpp's): a tar.gz with one top folder; a file that ran still runs once unpacked."""
        import os
        import tarfile

        def tgz(entries):
            out = io.BytesIO()
            with tarfile.open(fileobj=out, mode="w:gz") as t:
                for name, body, mode, kind in entries:
                    info = tarfile.TarInfo(name)
                    info.mode, info.type = mode, kind
                    if kind == tarfile.SYMTYPE:
                        info.linkname = "/etc/passwd"
                    info.size = len(body) if kind == tarfile.REGTYPE else 0
                    t.addfile(info, io.BytesIO(body) if kind == tarfile.REGTYPE else None)
            return out.getvalue()

        files = {"prog": b"#!/bin/sh\necho hi\n", "LICENSE": b"Apache-2.0\n"}
        good = tgz([("audio-v1/", b"", 0o755, tarfile.DIRTYPE), ("audio-v1/prog", files["prog"], 0o755, tarfile.REGTYPE),
                    ("audio-v1/LICENSE", files["LICENSE"], 0o644, tarfile.REGTYPE)])
        self.srv.blobs["/a.tar.gz"] = good
        folder = Path(self.ws) / "w"
        self.assertEqual(fl.fetch(folder, [mf.File("audio.cpp", f"{self.srv.url}/a.tar.gz", tree(files), 45, "tar.gz")]),
                         {"audio.cpp": "fetched"})
        self.assertTrue(os.access(folder / "audio.cpp/prog", os.X_OK))
        self.assertFalse(os.access(folder / "audio.cpp/LICENSE", os.X_OK))
        for name, bad in (("link", tgz([("audio-v1/prog", b"", 0o755, tarfile.SYMTYPE)])),
                          ("up", tgz([("../outside.txt", b"no", 0o644, tarfile.REGTYPE)])),
                          ("plain", b"not an archive")):
            self.srv.blobs[f"/{name}.tar.gz"] = bad
            with self.assertRaises(fl.FilesError):
                fl.fetch(Path(self.ws) / name, [mf.File("x", f"{self.srv.url}/{name}.tar.gz", tree(files), 1, "tar.gz")])
            self.assertFalse((Path(self.ws) / "outside.txt").exists())

    def test_an_archive_whose_content_is_not_the_one_asked_for_is_never_kept(self):
        """The archive's bytes are not pinned (a forge may zip a tag again), what it unpacks to is."""
        other = io.BytesIO()
        with zipfile.ZipFile(other, "w") as z:
            z.writestr("someone-code-def5678/hubconf.py", "dependencies = ['changed']\n")
        self.srv.blobs["/other.zip"] = other.getvalue()
        folder = Path(self.ws) / "w"
        (folder / "code").mkdir(parents=True)
        (folder / "code/kept.py").write_text("mine\n")  # what was there stays when the new content does not match
        with self.assertRaises(fl.FilesError) as e:
            fl.fetch(folder, [mf.File("code", f"{self.srv.url}/other.zip", TREE, 0, "zip")])
        self.assertIn("tree hash", str(e.exception))
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["code"])  # no part, no note
        self.assertEqual([p.name for p in (folder / "code").iterdir()], ["kept.py"])
        again = io.BytesIO()  # the same content zipped again, with other times: other bytes, the same tree hash
        with zipfile.ZipFile(again, "w") as z:
            for name, body in reversed(CODE.items()):
                z.writestr(zipfile.ZipInfo(f"someone-code-abc1234/{name}", (2030, 1, 1, 0, 0, 0)), body)
        self.assertNotEqual(sha(again.getvalue()), sha(ZIP))
        self.srv.blobs["/again.zip"] = again.getvalue()
        self.assertEqual(fl.fetch(folder, [mf.File("code", f"{self.srv.url}/again.zip", TREE, 0, "zip")]), {"code": "fetched"})
        self.assertEqual((folder / "code/pkg/model.py").read_bytes(), CODE["pkg/model.py"])


class Adopt(FilesCase):
    """Files a library put at their paths before the studio could (torch.hub's own cache): ready with no set-up."""

    def lay_out(self, folder):
        (folder / "checkpoints").mkdir(parents=True)
        (folder / "checkpoints/ckpt.pt").write_bytes(CHECKPOINT)
        for name, body in CODE.items():
            (folder / "code" / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / "code" / name).write_bytes(body)

    def test_files_there_with_no_notes_are_ready_after_one_check_and_noted(self):
        folder = Path(self.ws) / "hub"
        self.lay_out(folder)
        (folder / "code/pkg/__pycache__").mkdir()
        (folder / "code/pkg/__pycache__/model.cpython-313.pyc").write_bytes(b"\0compiled")  # left by an import: not counted
        hashed = []
        real_sha, real_tree = fl.sha256_of, fl.tree_hash
        with mock.patch.object(fl, "sha256_of", lambda *a, **k: hashed.append(a[0]) or real_sha(*a, **k)), \
                mock.patch.object(fl, "tree_hash", lambda *a, **k: hashed.append(a[0]) or real_tree(*a, **k)):
            self.assertTrue(fl.ready(folder, self.files))
            self.assertEqual(len(hashed), 2)  # each hashed once
            for _ in range(3):
                self.assertTrue(fl.ready(folder, self.files))
            self.assertEqual(len(hashed), 2)  # then read from the notes
        self.assertEqual(fl._read_note(folder / "code")["sha256"], TREE)
        self.assertEqual(fl._read_note(folder / "checkpoints/ckpt.pt")["bytes"], len(CHECKPOINT))
        self.assertEqual(fl.problem(folder, self.files), "")
        self.assertEqual(fl.fetch(folder, self.files), {"code": "ready", "checkpoints/ckpt.pt": "ready"})
        self.assertEqual(self.srv.asked, [])  # nothing fetched

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "needs a folder this user cannot write")
    def test_a_folder_the_studio_cannot_write_is_ready_and_remembered(self):
        folder = Path(self.ws) / "hub"
        self.lay_out(folder)
        dirs = [folder, folder / "checkpoints"]
        for d in dirs:
            d.chmod(0o555)
        hashed = []
        real_sha, real_tree = fl.sha256_of, fl.tree_hash
        try:
            with mock.patch.object(fl, "sha256_of", lambda *a, **k: hashed.append(a[0]) or real_sha(*a, **k)), \
                    mock.patch.object(fl, "tree_hash", lambda *a, **k: hashed.append(a[0]) or real_tree(*a, **k)):
                self.assertTrue(fl.ready(folder, self.files))
                self.assertTrue(fl.ready(folder, self.files))
                self.assertEqual(len(hashed), 2)  # remembered for this process, not hashed again
            self.assertFalse(fl._note(folder / "code").exists() or fl._note(folder / "checkpoints/ckpt.pt").exists())
        finally:
            for d in dirs:
                d.chmod(0o755)

    def test_a_wrong_file_is_not_ready_and_says_why_in_one_sentence(self):
        folder = Path(self.ws) / "hub"
        self.lay_out(folder)
        (folder / "checkpoints/ckpt.pt").write_bytes(b"another model")
        said = fl.problem(folder, self.files)
        self.assertFalse(fl.ready(folder, self.files))
        self.assertTrue(said.endswith(f"the manifest says {sha(CHECKPOINT)}.") and said.count(". ") == 0, said)
        self.assertIn("is not the file the manifest names: its sha256 is " + sha(b"another model"), said)
        self.assertFalse(fl._note(folder / "checkpoints/ckpt.pt").exists())
        other = Path(self.ws) / "other"
        self.lay_out(other)
        (other / "code/pkg/model.py").write_bytes(b"X = 2\n")
        self.assertIn("is not the folder's content the manifest names", fl.problem(other, self.files))
        self.assertFalse(fl._note(other / "code").exists())
        self.assertEqual(fl.file_problem(Path(self.ws) / "none", self.files[1]), "checkpoints/ckpt.pt is not there yet.")

    def test_an_unpacked_folder_is_adopted_by_its_tree_hash(self):
        folder = Path(self.ws) / "hub"
        self.lay_out(folder)
        (folder / "code/.DS_Store").write_bytes(b"finder")
        self.assertEqual(fl.fetch_file(folder, self.files[0]), "found")
        self.assertEqual(self.srv.asked, [])
        self.assertTrue(fl.file_ready(folder, self.files[0]))

    def test_the_tree_hash_leaves_out_caches_and_does_not_depend_on_the_order_files_were_written(self):
        a, b = Path(self.ws) / "a", Path(self.ws) / "b"
        for root, order in ((a, list(CODE)), (b, list(reversed(CODE)))):
            for name in order:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes(CODE[name])
        (b / "pkg/__pycache__").mkdir()
        (b / "pkg/__pycache__/model.cpython-313.pyc").write_bytes(b"x")
        (b / "stray.pyc").write_bytes(b"x")
        (b / ".DS_Store").write_bytes(b"x")
        (b / "._hubconf.py").write_bytes(b"x")
        (b / "pkg/._model.py").write_bytes(b"x")
        (b / ".code.sha256").write_text("{}")
        (b / "empty").mkdir()
        self.assertEqual(fl.tree_hash(a), TREE)
        self.assertEqual(fl.tree_hash(b), TREE)
        (b / "pkg/extra.py").write_bytes(b"")
        self.assertNotEqual(fl.tree_hash(b), TREE)  # an empty file counts
        self.assertNotEqual(tree({"ab": b"c"}), tree({"a": b"bc"}))  # a path and its bytes cannot run together

    def test_the_hash_commands(self):
        folder = Path(self.ws) / "hub"
        self.lay_out(folder)
        import contextlib
        for args, want in ((["--tree-hash", str(folder / "code")], TREE), (["--file-hash", str(folder / "checkpoints/ckpt.pt")], sha(CHECKPOINT))):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                fl.main(args)
            self.assertEqual(out.getvalue().strip(), want)
        with self.assertRaises(SystemExit):
            fl.main(["--tree-hash", str(folder / "checkpoints/ckpt.pt")])


ENTRY = '''[[variant.weights]]
name = "main"
source = "url"
{store}
[[variant.weights.files]]
path = "code"
url = "{url}/code.zip"
sha256 = "{zip}"
size_mb = 0.01
unpack = "zip"
[[variant.weights.files]]
path = "checkpoints/ckpt.pt"
url = "{url}/ckpt.pt"
sha256 = "{ckpt}"
size_mb = 0.04
'''


@unittest.skipUnless(HAVE_TOML, "needs tomllib (Python 3.11+) or tomli")
class Manifest(WorkspaceCase):
    def load(self, entry):
        folder = Path(self.ws) / "example.tone"
        shutil.rmtree(folder, ignore_errors=True)
        shutil.copytree(SDK / "template", folder, ignore=shutil.ignore_patterns("__pycache__"))
        toml = folder / "plugin.toml"
        toml.write_text(toml.read_text(encoding="utf-8").replace("\n[[op]]", "\n" + entry + "\n[[op]]", 1), encoding="utf-8")
        return mf.load(toml, trusted=False)

    def entry(self, **kw):
        return ENTRY.format(**{"store": "", "url": "https://example.test", "zip": TREE, "ckpt": sha(CHECKPOINT), **kw})

    def test_files_are_read_with_their_size(self):
        w = self.load(self.entry()).variants[0].weights[0]
        self.assertEqual((w.source, w.store, w.size_mb), ("url", "", 0.05))  # the files' sizes when the entry gives none
        self.assertEqual([(f.path, f.unpack) for f in w.files], [("code", "zip"), ("checkpoints/ckpt.pt", "")])

    def test_what_a_files_entry_may_not_say(self):
        for bad, said in [(self.entry(zip="abc"), "sha256"), (self.entry(url="ftp://example.test"), "url"),
                          (self.entry(url="http://example.test"), "url"), (self.entry(store='store = "cache"'), "store"),
                          (self.entry().replace('path = "code"', 'path = "../code"'), "path"),
                          (self.entry().replace('path = "code"', 'path = "checkpoints"'), "files"),
                          (self.entry().replace('unpack = "zip"', 'unpack = "tar"'), "unpack"),
                          ('[[variant.weights]]\nname = "main"\nsource = "url"\nsize_mb = 1\n', "files"),
                          ('[[variant.weights]]\nname = "main"\nsource = "huggingface"\nrepo = "a/b"\nstore = "torch_hub"\nsize_mb = 1\n', "store")]:
            with self.subTest(said=said), self.assertRaises(mf.ManifestError) as e:
                self.load(bad)
            self.assertIn(said, str(e.exception))

    def test_the_kit_reads_the_same_rules(self):
        sys.path.insert(0, str(SDK / "conformance"))
        self.addCleanup(sys.path.remove, str(SDK / "conformance"))
        from vs_conformance import kit

        for entry, ok in [(self.entry(), True), (self.entry(zip="abc"), False), (self.entry(url="http://example.test"), False)]:
            folder = Path(self.ws) / "k"
            shutil.rmtree(folder, ignore_errors=True)
            shutil.copytree(SDK / "template", folder, ignore=shutil.ignore_patterns("__pycache__"))
            toml = folder / "plugin.toml"
            toml.write_text(toml.read_text(encoding="utf-8").replace("\n[[op]]", "\n" + entry + "\n[[op]]", 1), encoding="utf-8")
            _, errs = kit.read_manifest(folder)
            self.assertEqual(not errs, ok, errs)


@unittest.skipUnless(HAVE_TOML, "needs tomllib (Python 3.11+) or tomli")
class SetUp(FilesCase):
    """A plugin's own files (the entry's folder), and the studio's own model with store = "torch_hub"."""

    def run_(self, stand):
        """The environment maker is a stand-in; the downloader of files is the real one, in its child process."""
        return lambda cmd, should_stop=None: su.run_command(cmd, should_stop) if "kakapo.runtime.files" in cmd else stand.run(cmd, should_stop)

    def setUp(self):
        super().setUp()
        self.torch = Path(self.ws) / "torch"
        env = mock.patch.dict(os.environ, {"TORCH_HOME": str(self.torch)})
        env.start()
        self.addCleanup(env.stop)

    def folder(self, root, pid, store="", catalogue=False):
        folder = Path(root) / pid
        shutil.copytree(SDK / "template", folder, ignore=shutil.ignore_patterns("__pycache__"))
        toml = folder / "plugin.toml"
        text = toml.read_text(encoding="utf-8").replace('id = "example.tone"', f'id = "{pid}"')
        text = text.replace("\n[[op]]", "\n" + ENTRY.format(store=store, url=self.srv.url, zip=TREE, ckpt=sha(CHECKPOINT)) + "\n[[op]]", 1)
        if catalogue:
            text = text.replace("\n[[variant]]", '\n[catalogue]\nid = "tone"\ntask = "listening"\n\n[[variant]]', 1)
        toml.write_text(text, encoding="utf-8")
        return folder

    def test_an_added_plugins_files_are_set_up_and_removed_like_any_weights(self):
        installed = Path(self.ws) / "work/plugins"
        self.folder(installed, "someone.files")
        p = rg.load(workspace=self.ws, bundled=False).get("someone.files")
        st = su.state(p, self.ws)
        self.assertEqual((st["ready"], st["missing_mb"], st["weights"][0]["present"]), (False, 0.1, False))  # said to 0.1 MB
        stand = StandIns()
        result = su.set_up(p, self.ws, run=self.run_(stand), verify=False, adopt=False)  # the real downloader, in a child process
        own = Path(self.ws) / "work/models/plugins/someone.files/main"
        self.assertTrue(result["state"]["ready"])
        self.assertEqual(su.weights_paths(p, self.ws), {"main": str(own)})
        self.assertEqual((own / "checkpoints/ckpt.pt").read_bytes(), CHECKPOINT)
        self.assertTrue((own / "code/hubconf.py").is_file())
        (own / "checkpoints/ckpt.pt").write_bytes(b"short")  # changed since it was checked: no longer set up
        st = su.state(p, self.ws)
        self.assertFalse(st["ready"])
        self.assertIn("is not the file the manifest names", st["weights"][0]["problem"])
        self.assertIn(str(own), su.remove(p, self.ws))
        self.assertFalse(own.exists())

    def test_the_studios_own_model_keeps_its_files_in_pytorchs_hub_and_only_those_go(self):
        bundled = Path(self.ws) / "bundled"
        self.folder(bundled, "studio.tone", store='store = "torch_hub"', catalogue=True)
        reg = rg.Registry(backend="cpu", workspace=self.ws, bundled=bundled, installed=False)
        p = reg.get("studio.tone")
        e = reg.catalogue_entries("cpu")[0]
        hub = self.torch / "hub"
        self.assertEqual((e["id"], e["mb"], e["weights"][0], e["weights"][2]()), ("tone", 0.05, "files", hub))
        self.assertEqual(su.weights_paths(p, self.ws), {"main": str(hub)})
        self.assertFalse(models.weights_ready(e))
        (hub / "someone_else_v1").mkdir(parents=True)  # what torch.hub keeps for other code: never touched
        (hub / "checkpoints").mkdir()
        (hub / "checkpoints/ckpt.pt").write_bytes(CHECKPOINT)  # fetched by the library before: checked, not fetched again
        stand = StandIns()
        told = []
        result = su.set_up(p, self.ws, run=self.run_(stand), verify=False, progress=lambda f, s: told.append(s))
        self.assertTrue(result["state"]["ready"])
        self.assertEqual(result["state"]["catalogue"], "tone")
        self.assertTrue(models.weights_ready(e))
        self.assertIn("downloading", told)
        self.assertEqual([path for path, _ in self.srv.asked], ["/code.zip"])
        self.assertEqual(models._source(e), f"127.0.0.1:{self.srv.httpd.server_address[1]}")
        gone = su.remove(p, self.ws)
        self.assertIn(str(hub / "checkpoints/ckpt.pt"), gone)
        self.assertFalse((hub / "checkpoints/ckpt.pt").exists() or (hub / "code").exists())
        self.assertTrue((hub / "someone_else_v1").is_dir())

    def test_what_torch_hub_already_put_in_its_cache_is_ready_with_no_set_up(self):
        """Code and checkpoint torch.hub fetched months ago, no notes: the weights are there, nothing to download."""
        bundled = Path(self.ws) / "bundled"
        self.folder(bundled, "studio.tone", store='store = "torch_hub"', catalogue=True)
        reg = rg.Registry(backend="cpu", workspace=self.ws, bundled=bundled, installed=False)
        p, e = reg.get("studio.tone"), reg.catalogue_entries("cpu")[0]
        hub = self.torch / "hub"
        (hub / "checkpoints").mkdir(parents=True)
        (hub / "checkpoints/ckpt.pt").write_bytes(CHECKPOINT)
        for name, body in CODE.items():
            (hub / "code" / name).parent.mkdir(parents=True, exist_ok=True)
            (hub / "code" / name).write_bytes(body)
        (hub / "code/__pycache__").mkdir()
        (hub / "code/__pycache__/hubconf.cpython-313.pyc").write_bytes(b"x")
        st = su.state(p, self.ws)
        self.assertEqual((st["weights"][0]["present"], st["missing_mb"]), (True, 0))
        self.assertTrue(models.weights_ready(e))
        self.assertEqual(self.srv.asked, [])


@unittest.skipUnless(HAVE_TOML, "needs tomllib (Python 3.11+) or tomli")
class Quality(WorkspaceCase):
    def test_quality_is_a_row_of_the_catalogue_with_its_size_on_both_backends(self):
        for b in ("mlx", "cuda"):
            e = next(m for m in models.entries(b) if m["id"] == "quality")
            self.assertEqual((e["plugin"], e["mb"], e["weights"][0]), ("sarulab.utmos22-strong", 411.1, "files"))
            self.assertEqual([f.path for f in e["weights"][1]], ["tarepan_SpeechMOS_v1.2.0", "checkpoints/utmos22_strong_step7459_v1.pt"])

    def test_models_install_quality_is_a_command(self):
        with mock.patch("kakapo.runtime.setup.set_up", side_effect=su.SetupError("stand-in: nothing is fetched")), \
                mock.patch("kakapo.config.enter_workspace"), self.assertRaises(SystemExit) as e:
            models.main(["install", "quality"])
        self.assertIn("quality failed", str(e.exception))
