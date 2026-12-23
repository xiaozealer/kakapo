"""Add Plugin in the Models sheet (studio/plugins_api.py's /api/plugins/add routes and studio/plugin_upload.py): a plugin
folder or a .zip of one is staged and checked from its manifest alone, then copied in only on confirm, as `kakapo
plugins add` would. Nothing in the plugin is ever run, no environment is made and nothing is downloaded; every way out of
the staging folder, and every upload past the caps, is refused."""
import io
import os
import stat
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from tests.test_plugin_setup import HAVE_TOML, SDK, SetupCase, StandIns, copy_plugin

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover
    FastAPI = None

from kakapo.studio import plugin_upload as pu
from kakapo.studio import plugins_api


def folder_files(root, prefix=None):
    """Every file of `root` as the page sends a picked folder: [(path inside the picked folder, bytes)]."""
    root = Path(root)
    prefix = root.name if prefix is None else prefix
    out = []
    for dirpath, _, files in os.walk(root):
        for f in sorted(files):
            p = Path(dirpath, f)
            rel = p.relative_to(root).as_posix()
            out.append((f"{prefix}/{rel}" if prefix else rel, p.read_bytes()))
    return out


def zip_bytes(entries, links=()):
    """A .zip of [(name, bytes)], with `links` [(name, target)] as symlink entries."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            z.writestr(name, data)
        for name, target in links:
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            z.writestr(info, target)
    return buf.getvalue()


@unittest.skipUnless(HAVE_TOML and FastAPI is not None, "needs tomllib and fastapi")
class AddPlugin(SetupCase):
    def setUp(self):
        super().setUp()
        self.stand = StandIns()
        self.app = FastAPI()
        self.router = plugins_api.mount(self.app, self.ws, run=self.stand.run, fetch=self.stand.fetch, budget=64)
        self.client = TestClient(self.app)
        self.marker = Path(self.ws) / "worker-ran"
        self.src = copy_plugin(SDK / "template", self.elsewhere, name="tone")
        # a worker that leaves a mark if anything ever runs or imports it
        w = self.src / "worker.py"
        w.write_text(f"open({str(self.marker)!r}, 'w').write('ran')\n" + w.read_text(encoding="utf-8"), encoding="utf-8")
        self.installed = Path(self.ws) / "work/plugins"
        self.staged = Path(self.ws) / "work/tmp/plugin_uploads"

    def tearDown(self):
        self.assertFalse(self.marker.exists(), "the plugin's worker was run")
        self.assertEqual((self.stand.commands, self.stand.fetched), ([], []), "an environment was made or something downloaded")
        super().tearDown()

    # ---- sending
    def send_folder(self, files):
        return self.client.post("/api/plugins/add", files=[("files", (Path(p).name, b, "application/octet-stream")) for p, b in files],
                                data={"paths": [p for p, _ in files]})

    def send_zip(self, data):
        return self.client.post("/api/plugins/add", files={"zip": ("tone.zip", data, "application/zip")})

    def staged_now(self):
        return sorted(p.name for p in self.staged.iterdir()) if self.staged.is_dir() else []

    def listed(self):
        return {p["id"]: p for p in self.client.get("/api/plugins").json()["plugins"]}

    def refused(self, r, status, words):
        self.assertEqual(r.status_code, status, r.text)
        self.assertIn(words, r.json()["detail"])
        self.assertEqual(self.staged_now(), [], "a refused upload is not kept")
        self.assertFalse((self.installed / "example.tone").exists())

    # ---- the whole path
    def test_a_folder_is_previewed_then_added_on_confirm(self):
        r = self.send_folder(folder_files(self.src))
        self.assertEqual(r.status_code, 200, r.text)
        v = r.json()
        self.assertTrue(v["ok"])
        self.assertRegex(v["token"], r"^[0-9a-f]{32}$")
        self.assertEqual((v["id"], v["name"], v["version"], v["operations"]), ("example.tone", "Tone (template)", "1.0.0", ["speak/1"]))
        self.assertEqual(v["problems"], [])
        self.assertIn("test tone", v["about"]["en"])
        self.assertIn("测试音", v["about"]["zh"])
        self.assertEqual(v["licence"]["commercial_use"], "yes")
        self.assertFalse(v["licence"]["verified"])
        self.assertNotIn("acceptance", v["licence"])  # a licence is shown, never asked to be accepted
        self.assertTrue(v["runs_here"])
        self.assertEqual(v["variant"]["name"], "cpu")
        self.assertEqual(v["weights"], [{"name": "main", "size_mb": 1}])
        self.assertEqual(v["download_mb"], 1)
        self.assertIn("1 MB is downloaded", v["next"]["en"])
        self.assertIsNone(v["replaces"])
        # nothing installed before the confirm; the upload waits in the staging folder
        self.assertNotIn("example.tone", self.listed())
        self.assertFalse((self.installed / "example.tone").exists())
        self.assertEqual(self.staged_now(), [v["token"]])

        r = self.client.post(f"/api/plugins/add/{v['token']}/confirm", json={})
        self.assertEqual(r.status_code, 200, r.text)
        p = r.json()
        self.assertEqual((p["id"], p["source"]), ("example.tone", "installed"))
        self.assertFalse(p["state"]["ready"])
        self.assertFalse(p["state"]["environment"]["ready"])
        self.assertEqual(self.listed()["example.tone"]["source"], "installed")
        self.assertTrue((self.installed / "example.tone/plugin.toml").is_file())
        self.assertEqual(self.staged_now(), [], "the staged upload is removed on confirm")

        r = self.client.post(f"/api/plugins/add/{v['token']}/confirm", json={})
        self.assertEqual(r.status_code, 404, "a token is confirmed once")

    def test_a_zip_of_the_folder_or_of_its_files(self):
        for prefix in ("tone", ""):
            with self.subTest(prefix=prefix):
                r = self.send_zip(zip_bytes(folder_files(self.src, prefix) + [("__MACOSX/tone/._worker.py", b"\0")]))  # as the Finder zips
                self.assertEqual(r.status_code, 200, r.text)
                v = r.json()
                self.assertTrue(v["ok"], v)
                r = self.client.post(f"/api/plugins/add/{v['token']}/confirm", json={"replace": bool(prefix == "")})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(self.staged_now(), [])
                self.assertFalse((self.installed / "example.tone/__MACOSX").exists())
        self.assertIn("example.tone", self.listed())

    def test_what_add_never_copies_is_skipped(self):
        junk = [("tone/.git/config", b"[core]"), ("tone/__pycache__/worker.cpython-313.pyc", b"\0"), ("tone/node_modules/a/index.js", b"x"),
                ("tone/.DS_Store", b"\0"), ("tone/.venv/bin/python", b"#!"), ("tone/sub/.DS_Store", b"\0")]
        r = self.send_folder(folder_files(self.src) + junk)
        self.assertEqual(r.status_code, 200, r.text)
        v = r.json()
        self.assertEqual(v["files"], len(folder_files(self.src)))
        self.assertEqual(self.client.post(f"/api/plugins/add/{v['token']}/confirm").status_code, 200)
        dest = self.installed / "example.tone"
        for rel in (".git", "__pycache__", "node_modules", ".DS_Store", ".venv", "sub"):
            self.assertFalse((dest / rel).exists(), rel)

    # ---- paths that leave the staging folder
    def test_paths_that_leave_the_folder_are_refused(self):
        files = folder_files(self.src)
        for bad in ("../evil.py", "tone/../../evil.py", "/etc/evil", "~/evil", "tone\\..\\evil", "C:/evil", "tone//evil", "./tone/x"):
            with self.subTest(bad=bad):
                self.refused(self.send_folder(files + [(bad, b"x")]), 400, "leads out of the plugin folder")
                self.refused(self.send_zip(zip_bytes(folder_files(self.src, "tone") + [(bad, b"x")])), 400, "leads out of the plugin folder")
        self.assertFalse((Path(self.ws) / "work/tmp/evil.py").exists())
        self.assertFalse((Path(self.ws) / "work/evil.py").exists())

    def test_links_and_other_entries_in_a_zip_are_refused(self):
        z = zip_bytes(folder_files(self.src, "tone"), links=[("tone/weights", "/etc")])
        self.refused(self.send_zip(z), 400, "which is a link")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for name, data in folder_files(self.src, "tone"):
                zf.writestr(name, data)
            info = zipfile.ZipInfo("tone/fifo")
            info.external_attr = (stat.S_IFIFO | 0o644) << 16
            zf.writestr(info, b"")
        self.refused(self.send_zip(buf.getvalue()), 400, "not a file or a folder")
        self.refused(self.send_zip(b"not a zip at all"), 400, "not a .zip")

    # ---- caps
    def test_an_upload_over_the_caps_is_refused(self):
        big = [("tone/blob.bin", os.urandom(6000))]
        with mock.patch.object(pu, "MAX_BYTES", 5000):
            self.refused(self.send_folder(folder_files(self.src) + big), 413, "larger than")
            self.refused(self.send_zip(zip_bytes(folder_files(self.src, "tone") + big)), 413, "larger than")
        with mock.patch.object(pu, "MAX_FILES", 3):
            self.refused(self.send_folder(folder_files(self.src)), 413, "more than 3 files")
            self.refused(self.send_zip(zip_bytes(folder_files(self.src, "tone"))), 413, "more than 3 files")
        with mock.patch.object(pu, "MAX_BYTES", 10), mock.patch.object(pu, "MAX_FILES", 1):
            r = self.send_folder([("tone/plugin.toml", b"\0" * (3 << 20))])  # told by its length, before it is read
            self.refused(r, 413, "larger than")

    def test_a_zip_that_expands_past_the_cap_is_refused(self):
        bomb = zip_bytes(folder_files(self.src, "tone") + [("tone/zeros.bin", b"\0" * (pu.MAX_BYTES + 1))])
        self.assertLess(len(bomb), 1 << 20, "small as sent")
        self.refused(self.send_zip(bomb), 413, "larger than")

    def test_the_caps_are_named(self):
        self.assertEqual((pu.MAX_BYTES, pu.MAX_FILES, pu.STALE_SECONDS), (50_000_000, 2000, 3600))

    # ---- what is not a plugin that can be added
    def test_no_plugin_toml(self):
        files = [(p, b) for p, b in folder_files(self.src) if not p.endswith("plugin.toml")]
        self.refused(self.send_folder(files), 400, "There is no plugin.toml")
        self.refused(self.send_folder([("a/plugin.toml", b"x"), ("b/plugin.toml", b"x")]), 400, "There is no plugin.toml")
        self.refused(self.client.post("/api/plugins/add", data={"x": "1"}), 400, "Choose a plugin folder")

    def test_a_bad_manifest_answers_its_problems_and_is_not_staged(self):
        toml = self.src / "plugin.toml"
        toml.write_text(toml.read_text().replace('commercial_use = "yes"', 'commercial_use = "maybe"'))
        r = self.send_folder(folder_files(self.src))
        self.assertEqual(r.status_code, 200, r.text)
        v = r.json()
        self.assertFalse(v["ok"])
        self.assertIsNone(v["token"])
        self.assertEqual(len(v["problems"]), 1)
        self.assertIn("commercial_use", v["problems"][0])
        self.assertTrue(v["problems"][0].startswith("plugin.toml:"), "named inside the plugin, not by the staging folder")
        self.assertNotIn(self.ws, v["problems"][0])
        self.assertEqual(self.staged_now(), [])

    def test_a_bundled_plugin_cannot_be_replaced(self):
        toml = self.src / "plugin.toml"
        toml.write_text(toml.read_text().replace('id = "example.tone"', 'id = "openbmb.voxcpm2"'))
        r = self.send_folder(folder_files(self.src))
        self.assertEqual(r.status_code, 200, r.text)
        v = r.json()
        self.assertFalse(v["ok"])
        self.assertIsNone(v["token"])
        self.assertIn("openbmb.voxcpm2 is bundled with the studio; it cannot be installed over.", v["problems"])
        self.assertEqual(self.staged_now(), [])
        self.assertFalse((self.installed / "openbmb.voxcpm2").exists())

    def test_a_weights_folder_function_an_installed_plugin_may_not_name(self):
        toml = self.src / "plugin.toml"
        toml.write_text(toml.read_text().replace('size_mb = 1\n', 'size_mb = 1\nfolder = "workspace"\n', 1))
        v = self.send_folder(folder_files(self.src)).json()
        self.assertFalse(v["ok"])
        self.assertIn("folder", v["problems"][0])

    # ---- tokens
    def test_unknown_expired_and_cancelled_tokens(self):
        for tok in ("0" * 32, "nope", "..%2F..%2Fetc"):
            self.assertEqual(self.client.post(f"/api/plugins/add/{tok}/confirm").status_code, 404, tok)
        v = self.send_folder(folder_files(self.src)).json()
        self.router.staging.items[v["token"]]["time"] -= pu.STALE_SECONDS + 1
        r = self.client.post(f"/api/plugins/add/{v['token']}/confirm")
        self.assertEqual(r.status_code, 404)
        self.assertIn("choose it again", r.json()["detail"])
        self.assertEqual(self.staged_now(), [], "an expired upload is removed")
        self.assertFalse((self.installed / "example.tone").exists())

        v = self.send_folder(folder_files(self.src)).json()
        r = self.client.delete(f"/api/plugins/add/{v['token']}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.staged_now(), [], "removed on cancel")
        self.assertEqual(self.client.delete(f"/api/plugins/add/{v['token']}").status_code, 404)
        self.assertEqual(self.client.post(f"/api/plugins/add/{v['token']}/confirm").status_code, 404)
        self.assertFalse((self.installed / "example.tone").exists())

    def test_stale_uploads_are_swept_when_a_new_one_arrives(self):
        old = self.send_folder(folder_files(self.src)).json()["token"]
        self.router.staging.items[old]["time"] -= pu.STALE_SECONDS + 1
        orphan = self.staged / ("f" * 32)  # left by a studio that stopped
        (orphan / "tone").mkdir(parents=True)
        then = time.time() - pu.STALE_SECONDS - 10
        os.utime(orphan, (then, then))
        fresh = self.staged / ("e" * 32)
        fresh.mkdir()
        new = self.send_folder(folder_files(self.src)).json()["token"]
        self.assertEqual(self.staged_now(), sorted([new, fresh.name]))
        self.assertNotIn(old, self.router.staging.items)

    # ---- replacing
    def test_replacing_an_installed_plugin_needs_the_flag(self):
        self.assertEqual(self.cli("add", str(self.src))[0], 0)
        (self.installed / "example.tone/kept-from-before").write_text("x")
        toml = self.src / "plugin.toml"
        toml.write_text(toml.read_text().replace('version = "1.0.0"', 'version = "1.1.0"'))
        v = self.send_folder(folder_files(self.src)).json()
        self.assertTrue(v["ok"])
        self.assertEqual(v["replaces"], {"id": "example.tone", "name": "Tone (template)", "version": "1.0.0"})
        r = self.client.post(f"/api/plugins/add/{v['token']}/confirm", json={"replace": False})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertIn("already installed", r.json()["detail"])
        self.assertTrue((self.installed / "example.tone/kept-from-before").exists(), "nothing replaced")
        self.assertEqual(self.staged_now(), [v["token"]], "it still waits, for a confirm that replaces")
        r = self.client.post(f"/api/plugins/add/{v['token']}/confirm", json={"replace": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["version"], "1.1.0")
        self.assertFalse((self.installed / "example.tone/kept-from-before").exists())

    def test_the_cli_and_the_sheet_share_their_refusals(self):
        from kakapo.runtime import plugins_cli

        self.assertIn("plugins_cli.install(", Path(plugins_api.__file__).read_text())
        self.assertIn("install(args.folder", Path(plugins_cli.__file__).read_text())
        self.assertIn("SKIP_DIRS", Path(pu.__file__).read_text())


if __name__ == "__main__":
    unittest.main()
