"""Weights a plugin asks for that are already on this computer are used, not downloaded again (runtime/weights.py, and
runtime/setup.set_up, which asks it before the downloader).

Nothing is downloaded: the Hugging Face caches are folders made here in the layout the hub keeps (blobs, snapshots
that link to them, refs), the environment maker and the downloader are the stand-ins of tests/test_plugin_setup.py."""
import hashlib
import json
import os
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from kakapo import config, models
from kakapo.runtime import setup as su
from kakapo.runtime import share
from kakapo.runtime import weights as wt
from tests.test_plugin_setup import HAVE_TOML, SDK, SetupCase, StandIns, copy_plugin, tree

REPO = "example/tone-weights"  # the repo the copies of the template name (tests/test_plugin_setup.WEIGHTS)
FILES = {"config.json": b'{"sample_rate": 24000}', "model.safetensors": b"\x01" * 300_000, "tokenizer/vocab.txt": b"a\nb\n"}


def make_cache(cache, repo=REPO, rev="0123abc", files=FILES, main=True, dangling=()):
    """A repo in a Hugging Face cache as the hub keeps it; returns its snapshot folder."""
    root = Path(cache) / ("models--" + repo.replace("/", "--"))
    snap = root / "snapshots" / rev
    (root / "blobs").mkdir(parents=True, exist_ok=True)
    for i, (rel, data) in enumerate(files.items()):
        blob = root / "blobs" / f"{rev}-{i:02d}"
        if rel not in dangling:
            blob.write_bytes(data)
        (snap / rel).parent.mkdir(parents=True, exist_ok=True)
        os.symlink(os.path.relpath(blob, (snap / rel).parent), snap / rel)
    if main:
        (root / "refs").mkdir(exist_ok=True)
        (root / "refs" / "main").write_text(rev)
    return snap


def files_of(folder):
    out = {}
    for root, _, names in os.walk(folder):
        for n in names:
            p = Path(root, n)
            out[str(p.relative_to(folder))] = p.read_bytes()
    return out


class Caches(SetupCase):
    """A shared Hugging Face cache of this test's own (HF_HOME), and the studio's cache in the workspace."""

    def setUp(self):
        super().setUp()
        self.home = Path(self.ws) / "hf-home"
        env = {k: v for k, v in os.environ.items() if k not in ("HF_HUB_CACHE", "XDG_CACHE_HOME", "KAKAPO_MODELS")}
        env["HF_HOME"] = str(self.home)
        patch = mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.shared = models.shared_hf_cache()
        self.assertEqual(self.shared, self.home / "hub")
        self.assertTrue(str(models.hf_cache()).startswith(self.ws), "the studio's own cache is in the workspace")

    def studio_done(self, *repos):
        self.write_json("studio/custom/models.json", {"done": list(repos)})

    def added(self, pid="example.tone", weights=None):
        src = copy_plugin(SDK / "template", self.elsewhere, name=pid)
        toml = src / "plugin.toml"
        text = toml.read_text(encoding="utf-8")
        if pid != "example.tone":
            text = text.replace('id = "example.tone"', f'id = "{pid}"', 1)
        if weights:
            text = text.replace(f'repo = "{REPO}"', weights, 1)
        toml.write_text(text, encoding="utf-8")
        self.assertEqual(self.cli("add", str(src))[0], 0)
        return self.plugin(pid)


class LegacyCopy(Caches):
    def setUp(self):
        super().setUp()
        self.plugin_copy = self.added(weights=f'repo = "{REPO}"\ngated = true')
        self.w = self.plugin_copy.variant.weights[0]
        self.folder = self.weights(self.plugin_copy.id)
        self.marker = self.folder / models.DONE_MARK
        self.info = SimpleNamespace(id=REPO, sha="b" * 40, siblings=[])
        for name, data in FILES.items():
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            lfs = SimpleNamespace(sha256=hashlib.sha256(data).hexdigest()) if name.endswith(".safetensors") else None
            blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()
            self.info.siblings.append(SimpleNamespace(rfilename=name, size=len(data), blob_id=blob, lfs=lfs))
        self.marker.write_text(json.dumps({"repo": REPO, "revision": "", "from": "original"}))
        api = mock.patch.object(wt, "_repo_info", return_value=self.info)
        self.hub = api.start()
        self.addCleanup(api.stop)

    def setup_copy(self, status="yes"):
        return su.set_up(self.plugin_copy, self.ws, run=StandIns().run, access=lambda repo: status, verify=False)

    def test_only_setup_after_authorization_checks_the_old_copy_and_keeps_the_bytes(self):
        (self.folder / ".cache/huggingface").mkdir(parents=True)
        (self.folder / ".cache/huggingface/note").write_text("not a receipt")
        original = tree(self.folder)
        del original[str(self.marker)]
        self.assertFalse(su.state(self.plugin_copy, self.ws)["ready"])
        for status in ("login", "agree"):
            with self.assertRaises(su.SetupError):
                self.setup_copy(status)
        self.hub.assert_not_called()
        with mock.patch.object(su, "fetch_weights") as download:
            result = self.setup_copy()
            self.assertTrue(result["state"]["ready"])
            self.assertTrue(self.setup_copy()["state"]["ready"])
            download.assert_not_called()
        self.hub.assert_called_once_with(REPO, "")
        self.assertEqual(result["weights"]["main"]["files"], len(FILES))
        self.assertEqual(result["weights"]["main"]["bytes"], sum(map(len, FILES.values())))
        self.assertEqual(wt.marked(self.folder), {**wt.identity(REPO), "from": "original", "verified_revision": self.info.sha})
        self.assertEqual({k: v for k, v in tree(self.folder).items() if k != str(self.marker)}, original)

    def test_an_unverified_copy_does_not_prime_the_default_download_or_replace_the_original_on_failure(self):
        self.hub.side_effect = OSError("offline")
        before = tree(self.folder)

        def offline(w, dest, stop, run):
            self.assertEqual(files_of(dest), {})
            raise OSError("offline")

        with mock.patch.object(su, "fetch_weights", side_effect=offline):
            for status in ("unknown", "yes"):
                with self.assertRaisesRegex(su.SetupError, "offline"):
                    self.setup_copy(status)
                self.assertEqual(tree(self.folder), before)
        self.hub.assert_called_once_with(REPO, "")

    def test_no_implicit_trust_in_a_marker_size_or_origin(self):
        for name, data in FILES.items():
            path = self.folder / name
            path.write_bytes(b"X" * len(data))
            self.assertIsNone(wt.verified_legacy_copy(self.folder, self.w), name)
            path.unlink()
            self.assertIsNone(wt.verified_legacy_copy(self.folder, self.w), name)
            other = self.elsewhere / "other"
            other.write_bytes(data)
            path.symlink_to(other)
            self.assertIsNone(wt.verified_legacy_copy(self.folder, self.w), name)
            path.unlink()
            path.write_bytes(data)
        (self.folder / "extra").touch()
        self.assertIsNone(wt.verified_legacy_copy(self.folder, self.w))
        (self.folder / "extra").unlink()
        for bad in ({"only": []}, {"skip": []}, {"converted": "other"}, {"repo": "other"}, {"revision": "abc"}):
            self.marker.write_text(json.dumps({"repo": REPO, "revision": "", **bad}))
            self.assertIsNone(wt.verified_legacy_copy(self.folder, self.w))
        self.marker.write_bytes(b"\xff")
        self.assertIsNone(wt.verified_legacy_copy(self.folder, self.w))

    def test_pinned_literal_and_whole_repos_need_the_exact_requested_inventory(self):
        self.marker.write_text(json.dumps({"repo": REPO, "revision": self.info.sha}))
        pinned = replace(self.w, revision=self.info.sha, only=("config.json",))
        self.assertIsNone(wt.verified_legacy_copy(self.folder, pinned))
        for name in FILES:
            if name != "config.json":
                (self.folder / name).unlink()
        self.assertEqual(wt.verified_legacy_copy(self.folder, pinned)["files"], 1)
        for bad in (replace(pinned, only=("*.json",)), replace(pinned, skip=("*.txt",)), replace(pinned, only=("unknown",))):
            self.assertIsNone(wt.verified_legacy_copy(self.folder, bad))
        with mock.patch.object(self.info, "sha", "d" * 40):
            self.assertIsNone(wt.verified_legacy_copy(self.folder, pinned))
        with mock.patch.object(self.info, "id", "other/repo"):
            self.assertIsNone(wt.verified_legacy_copy(self.folder, pinned))
        with mock.patch.object(self.info, "siblings", self.info.siblings * 2):
            self.assertIsNone(wt.verified_legacy_copy(self.folder, pinned))

    def test_stop_and_concurrent_file_changes_abandon_verification(self):
        self.assertIsNone(wt.verified_legacy_copy(self.folder, self.w, mock.Mock(side_effect=[False, True])))
        touched = []

        def during_hash():
            if touched:
                (self.folder / "config.json").write_bytes(FILES["config.json"])
            touched.append(True)
            return False

        self.assertIsNone(wt.verified_legacy_copy(self.folder, self.w, during_hash))
        self.assertNotIn("only", wt.marked(self.folder))


class Places(Caches):
    def test_a_snapshot_is_the_revision_asked_for_else_main_else_the_newest(self):
        old = make_cache(self.shared, rev="aaa111", main=False)
        new = make_cache(self.shared, rev="bbb222", main=False)
        os.utime(old, (1_000_000, 1_000_000))
        self.assertEqual(wt.snapshot(self.shared, REPO), new, "no ref: the newest")
        (new.parents[1] / "refs").mkdir()
        (new.parents[1] / "refs" / "main").write_text("aaa111")
        self.assertEqual(wt.snapshot(self.shared, REPO), old, "what main was when it was fetched")
        self.assertEqual(wt.snapshot(self.shared, REPO, "bbb222"), new)
        (new.parents[1] / "refs" / "v2").write_text("bbb222")
        self.assertEqual(wt.snapshot(self.shared, REPO, "v2"), new, "a tag the cache has a ref for")
        self.assertIsNone(wt.snapshot(self.shared, REPO, "ccc333"), "another revision is not this one")
        self.assertIsNone(wt.snapshot(self.shared, "example/other"))

    def test_the_places_of_a_repo_complete_ones_first(self):
        self.assertEqual(wt.places(REPO), [])
        shared = make_cache(self.shared)
        own = make_cache(models.hf_cache(), rev="ffff000")
        self.assertEqual([(p["where"], p["complete"]) for p in wt.places(REPO)], [("cache", False), ("shared", False)],
                         "a cache a library filled itself is not known to be whole")
        self.studio_done(REPO)
        kept = Path(self.ws) / "work/models/speech_mlx/tone"
        kept.mkdir(parents=True)
        (kept / "model.safetensors").write_bytes(b"\x01")
        entry = {"id": "tone", "weights": ("dir", REPO, lambda: kept)}
        broken = {"id": "broken", "weights": ("dir", REPO, lambda: 1 / 0)}
        with mock.patch.object(models, "CATALOGUE", [entry, broken, {"id": "cached", "weights": ("cache", [REPO])}]):
            self.assertEqual([p["where"] for p in wt.places(REPO)], ["cache", "shared"], "a folder still downloading is not offered")
            (kept / models.DONE_MARK).write_text("")
            other = Path(config.models_dir()) / "plugins" / "demo.other" / "main"
            other.mkdir(parents=True)
            wt.mark(other, mock.Mock(repo=REPO, revision="", only=(), skip=()))
            unmarked = Path(config.models_dir()) / "plugins" / "demo.old" / "main"
            unmarked.mkdir(parents=True)
            (unmarked / models.DONE_MARK).write_text("")  # finished before folders said what they hold: not offered
            found = wt.places(REPO)
            self.assertEqual([(p["where"], p["complete"], p["path"]) for p in found],
                             [("plugin", True, str(other)), ("models", True, str(kept)), ("cache", True, str(own)), ("shared", False, str(shared))])
            self.assertEqual([p["where"] for p in wt.places(REPO, skip=other)], ["models", "cache", "shared"], "never the folder being filled")
            self.assertEqual([p["where"] for p in wt.places(REPO, "0123abc")], ["shared"],
                             "a revision: only a place that says it holds that one")
            self.assertEqual(wt.places("example/elsewhere"), [])

    def test_a_cache_with_a_download_half_written_is_not_offered_as_whole(self):
        snap = make_cache(models.hf_cache())
        make_cache(self.shared)
        self.studio_done(REPO)
        self.assertTrue(wt.places(REPO)[0]["complete"])
        (snap.parents[1] / "blobs" / "deadbeef.incomplete").write_bytes(b"\0")
        self.assertEqual([(p["where"], p["complete"]) for p in wt.places(REPO)], [("cache", False), ("shared", False)])
        (self.shared / ("models--" + REPO.replace("/", "--")) / "blobs" / "deadbeef.incomplete").write_bytes(b"\0")
        self.assertEqual([p["where"] for p in wt.places(REPO)], ["cache"], "the shared cache mid-download is left alone")


class Seed(Caches):
    def test_the_files_come_over_and_the_place_they_came_from_is_untouched(self):
        snap = make_cache(self.shared)
        (snap / ".cache" / "huggingface").mkdir(parents=True)
        (snap / ".cache" / "huggingface" / "note.metadata").write_text("x")
        (snap / models.DONE_MARK).write_text("")
        before = tree(self.shared)
        dst = Path(self.ws) / "filled"
        got = wt.seed(snap, dst)
        self.assertEqual(files_of(dst), FILES, "the weights, not the downloader's notes or another folder's mark")
        self.assertEqual((got["files"], got["bytes"], got["kept"], got["differ"], got["missing"]), (3, sum(map(len, FILES.values())), 0, 0, 0))
        self.assertFalse(any(p.is_symlink() for p in dst.rglob("*")), "files of its own: the folder outlives the cache")
        self.assertEqual(tree(self.shared), before)
        self.assertEqual([p.name for p in dst.rglob("*" + wt.TMP)], [])
        if share.can_share(dst):
            self.assertEqual(got["cloned"], 3)
            src = os.path.realpath(snap / "model.safetensors")
            self.assertEqual(share.where(src), share.where(str(dst / "model.safetensors")), "the same blocks: no more disk")
        (dst / "config.json").write_bytes(b"{}")  # the plugin's folder is written to: the cache is not
        self.assertEqual((snap / "config.json").read_bytes(), FILES["config.json"])

    def test_what_the_folder_already_has_is_kept(self):
        snap = make_cache(self.shared)
        dst = Path(self.ws) / "filled"
        (dst / "tokenizer").mkdir(parents=True)
        (dst / "tokenizer" / "vocab.txt").write_bytes(FILES["tokenizer/vocab.txt"])
        (dst / "config.json").write_bytes(b"{}")
        got = wt.seed(snap, dst)
        self.assertEqual((got["files"], got["kept"], got["differ"]), (1, 2, 1), "one of the two it had is another size")
        self.assertEqual((dst / "config.json").read_bytes(), b"{}", "left for the downloader to judge")
        again = wt.seed(snap, dst)
        self.assertEqual((again["files"], again["kept"]), (0, 3))

    def test_a_file_the_place_names_without_having_is_counted(self):
        snap = make_cache(self.shared, dangling=("model.safetensors",))
        dst = Path(self.ws) / "filled"
        got = wt.seed(snap, dst)
        self.assertEqual((got["files"], got["missing"]), (2, 1))
        self.assertFalse((dst / "model.safetensors").exists())

    def test_a_copy_when_the_disk_has_no_clones(self):
        snap = make_cache(self.shared)
        dst = Path(self.ws) / "filled"
        with mock.patch.object(share, "_clone", side_effect=share.Unsupported(45, "no clones")) as clone:
            got = wt.seed(snap, dst)
        self.assertEqual(clone.call_count, 1, "asked once, then plain copies")
        self.assertEqual((got["files"], got["cloned"]), (3, 0))
        self.assertEqual(files_of(dst), FILES)

    def test_stopping_leaves_whole_files_only(self):
        snap = make_cache(self.shared)
        dst = Path(self.ws) / "filled"
        asked = []
        got = wt.seed(snap, dst, should_stop=lambda: asked.append(1) or len(asked) > 1)
        self.assertEqual(got["files"], 1)
        self.assertEqual(files_of(dst), {"config.json": FILES["config.json"]})


@unittest.skipUnless(HAVE_TOML, "needs tomllib (Python 3.11+) or tomli")
class SetUp(Caches):
    def test_a_finished_download_on_this_computer_is_used_and_nothing_is_fetched(self):
        make_cache(models.hf_cache())
        self.studio_done(REPO)
        p = self.added()
        st = su.state(p, self.ws)
        self.assertEqual([(w["present"], w["on_computer"]) for w in st["weights"]], [(False, "whole")])
        self.assertEqual((st["missing_mb"], st["download_mb"]), (1, 0))
        self.assertEqual(st["next"]["en"], "Set Tone (template) up: its environment is made; its weights are already on this computer (nothing to download).")
        self.assertEqual(st["next"]["zh"], "安装 Tone (template)：创建它的环境；它的权重已在这台电脑上（无需下载）。")
        stand, stages = StandIns(), []
        r = su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch, progress=lambda f, s: stages.append(s))
        self.assertEqual(stand.fetched, [], "nothing is downloaded")
        self.assertTrue(r["state"]["ready"])
        folder = self.weights("example.tone")
        self.assertEqual({k: v for k, v in files_of(folder).items() if k != models.DONE_MARK}, FILES)
        self.assertEqual(wt.marked(folder), {"repo": REPO, "revision": "", "only": [], "skip": [], "from": r["weights"]["main"]["from"]})
        self.assertEqual((r["weights"]["main"]["where"], r["weights"]["main"]["complete"], r["weights"]["main"]["files"]), ("cache", True, 3))
        self.assertIn("looking for main on this computer", stages)
        self.assertFalse(any(s.startswith(("downloading", "checking")) for s in stages), stages)
        self.assertEqual(su.state(p, self.ws)["weights"][0]["on_computer"], None, "here now: nothing to look for")

    def test_a_copy_not_known_to_be_whole_is_used_and_the_downloader_completes_it(self):
        make_cache(self.shared)
        p = self.added()
        st = su.state(p, self.ws)
        self.assertEqual(st["weights"][0]["on_computer"], "found")
        self.assertEqual(st["download_mb"], 1)
        self.assertEqual(st["next"]["en"], "Set Tone (template) up: its environment is made and at most 1 MB is downloaded (a copy found on this computer is checked first).")
        self.assertEqual(st["next"]["zh"], "安装 Tone (template)：创建它的环境，并最多下载 1 MB（会先检查这台电脑上已有的副本）。")
        seen, stages = [], []

        class Fetch(StandIns):
            def fetch(self, w, folder, should_stop=None):
                seen.append({k: v for k, v in files_of(folder).items()})  # what the downloader finds in the folder
                super().fetch(w, folder, should_stop)

        stand = Fetch()
        r = su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch, progress=lambda f, s: stages.append(s))
        self.assertEqual(seen, [FILES], "the downloader runs on a folder that already holds the files")
        self.assertEqual((r["weights"]["main"]["where"], r["weights"]["main"]["complete"]), ("shared", False))
        self.assertIn("checking main and downloading what is missing", stages)
        self.assertTrue(r["state"]["ready"])
        code, out, _ = self.cli("setup", "example.tone")
        self.assertEqual(code, 0)
        self.assertNotIn("came from the copy", out, "set up already: nothing is looked for")

    def test_the_command_says_where_the_weights_came_from(self):
        snap = make_cache(models.hf_cache())
        self.studio_done(REPO)
        self.added()
        code, out, _ = self.cli("setup", "example.tone")
        self.assertEqual(code, 0, out)
        self.assertIn(f"example.tone: main came from the copy in {snap}; nothing was downloaded.", out)

    def test_a_second_plugin_of_the_same_repo_takes_the_first_ones_folder(self):
        a, b = self.added(), self.added("example.chime")
        stand = StandIns()
        su.set_up(a, self.ws, run=stand.run, fetch=stand.fetch, verify=False)
        self.assertEqual(len(stand.fetched), 1)
        self.assertEqual(su.state(b, self.ws)["weights"][0]["on_computer"], "whole")
        r = su.set_up(b, self.ws, run=stand.run, fetch=stand.fetch, verify=False)
        self.assertEqual(len(stand.fetched), 1, "downloaded once for the two")
        self.assertEqual(r["weights"]["main"]["where"], "plugin")
        self.assertEqual(files_of(self.weights("example.chime"))["weights.bin"], files_of(self.weights("example.tone"))["weights.bin"])
        su.remove(a, self.ws)
        self.assertTrue((self.weights("example.chime") / "weights.bin").exists(), "its folder is its own")
        self.assertTrue(su.state(b, self.ws)["weights"][0]["present"])

    def test_filtered_downloads_of_one_repo_are_not_interchangeable(self):
        a = self.added(weights=f'repo = "{REPO}"\nonly = ["a/model.gguf"]')
        b = self.added("example.chime", weights=f'repo = "{REPO}"\nonly = ["b/model.gguf"]')
        c = self.added("example.same", weights=f'repo = "{REPO}"\nonly = ["a/model.gguf"]')
        fetched = []

        def fetch(w, folder, stop):
            fetched.append(w.only[0])
            path = folder / w.only[0]
            path.parent.mkdir()
            path.write_bytes(b"weights")

        for p in (a, b, c):
            self.assertTrue(su.set_up(p, self.ws, run=StandIns().run, fetch=fetch, verify=False)["state"]["ready"])
        self.assertEqual(fetched, ["a/model.gguf", "b/model.gguf"])
        self.assertFalse((self.weights(b.id) / "a/model.gguf").exists())
        self.assertTrue((self.weights(b.id) / "b/model.gguf").is_file())
        from kakapo.runtime.pool import weights_identity

        self.assertNotEqual(weights_identity(a.variant), weights_identity(b.variant))
        (self.weights(b.id) / "b/model.gguf").unlink()
        self.assertFalse(su.state(b, self.ws)["ready"])
        with self.assertRaisesRegex(su.SetupError, "missing b/model.gguf"):
            su.set_up(b, self.ws, run=StandIns().run, fetch=StandIns().fetch, verify=False)

    def test_a_changed_revision_replaces_the_old_snapshot_only_on_success(self):
        p = self.added()
        stand = StandIns()
        su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch, verify=False)
        w = p.variant.weights[0]
        for change in (dict(repo="other/repo"), dict(only=("a",)), dict(skip=("*.pt",)), dict(revision="new")):
            self.assertFalse(su._present(p, replace(w, **change), Path(self.ws)))
        updated = replace(p, variant=replace(p.variant, weights=(replace(w, revision="new"),)))
        self.assertFalse(su.state(updated, self.ws)["ready"])
        old = self.weights(p.id) / "old.bin"
        old.write_bytes(b"old")
        with self.assertRaises(su.SetupError):
            su.set_up(updated, self.ws, run=stand.run, fetch=mock.Mock(side_effect=RuntimeError("offline")), verify=False)
        self.assertTrue(old.is_file())
        self.assertTrue(su.set_up(updated, self.ws, run=stand.run, fetch=stand.fetch, verify=False)["state"]["ready"])
        self.assertFalse(old.exists())
        self.assertFalse(su.state(p, self.ws)["ready"])

    def test_old_mark_rechecks_the_selected_bytes_and_preserves_the_original_on_failure(self):
        p = self.added(weights=f'repo = "{REPO}"\nonly = ["a.gguf"]')
        folder = self.weights(p.id)
        folder.mkdir(parents=True)
        (folder / models.DONE_MARK).write_text(json.dumps({"repo": REPO, "revision": ""}))
        (folder / "a.gguf").write_bytes(b"selected")
        (folder / "b.gguf").write_bytes(b"other")
        self.assertFalse(su.state(p, self.ws)["ready"])
        seen = []

        def fetch(w, dest, stop):
            seen.append(files_of(dest))
            raise RuntimeError("offline")

        with self.assertRaises(su.SetupError):
            su.set_up(p, self.ws, run=StandIns().run, fetch=fetch, verify=False)
        self.assertEqual(seen, [{"a.gguf": b"selected"}])
        self.assertTrue((folder / "b.gguf").is_file())

    def test_download_passes_revision_and_patterns_to_the_hub(self):
        root = Path(self.ws)
        (root / "huggingface_hub.py").write_text("import json, pathlib\ndef snapshot_download(repo, local_dir, **kw):\n"
                                                "    pathlib.Path(local_dir, 'asked.json').write_text(json.dumps(kw))\n")
        p = self.added(weights=f'repo = "{REPO}"\nrevision = "abc123"\nonly = ["x/*"]\nskip = ["*.pt"]')
        w = p.variant.weights[0]

        def run(cmd, stop):
            subprocess.run([sys.executable, *cmd[1:]], cwd=root, check=True, env={**os.environ, "PYTHONPATH": str(root)})

        su.fetch_weights(w, root, run=run)
        self.assertEqual(json.loads((root / "asked.json").read_text()), {"revision": "abc123", "allow_patterns": ["x/*"], "ignore_patterns": ["*.pt"]})

    def test_a_revision_is_matched(self):
        make_cache(self.shared, rev="0123abc")
        p = self.added(weights=f'repo = "{REPO}"\nrevision = "feedface"')
        self.assertEqual(p.variant.weights[0].revision, "feedface")
        self.assertIsNone(su.state(p, self.ws)["weights"][0]["on_computer"], "the cache holds another revision")
        stand = StandIns()
        r = su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch, verify=False)
        self.assertEqual(len(stand.fetched), 1)
        self.assertIsNone(r["weights"]["main"])
        self.assertEqual(wt.marked(self.weights("example.tone")), {"repo": REPO, "revision": "feedface", "only": [], "skip": []})

    def test_it_can_be_turned_off_and_a_failure_to_fill_falls_back_to_the_download(self):
        make_cache(models.hf_cache())
        self.studio_done(REPO)
        p = self.added()
        stand = StandIns()
        su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch, verify=False, adopt=False)
        self.assertEqual(len(stand.fetched), 1)
        su.remove(p, self.ws)
        p = self.added("example.chime")

        def full(w, folder, models_dir, should_stop):
            raise OSError(28, "No space left on device")

        su.set_up(p, self.ws, run=stand.run, fetch=stand.fetch, verify=False, adopt=full)
        self.assertEqual(len(stand.fetched), 2)
        self.assertTrue(su.state(p, self.ws)["weights"][0]["present"])

    def test_a_download_that_fails_after_a_copy_was_found_leaves_the_folder_unfinished(self):
        make_cache(self.shared)
        p = self.added()

        def fetch(w, folder, should_stop=None):
            raise RuntimeError("Connection refused")

        with self.assertRaises(su.SetupError) as e:
            su.set_up(p, self.ws, run=StandIns().run, fetch=fetch, verify=False)
        self.assertIn("Downloading the weights of Tone (template) (main) failed: Connection refused", str(e.exception))
        self.assertIsNone(wt.marked(self.weights("example.tone")), "not marked finished: the copy was not known to be whole")
        self.assertFalse(su.state(p, self.ws)["weights"][0]["present"])
        self.assertEqual(json.loads(json.dumps(su.state(p, self.ws)["weights"][0]["on_computer"])), "found")
