"""What the environments take on disk and sharing their identical files (runtime/share.py), on small made-up folders.
The tests that need a disk with copy-on-write clones are skipped where the temporary folder's disk has none."""
import hashlib
import os
import unittest
from pathlib import Path
from unittest import mock

from kakapo import config, models
from kakapo.runtime import share
from tests.helpers import WorkspaceCase

BIG = share.MIN_BYTES * 4


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class ShareCase(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.root = Path(self.ws) / "envs"
        self.a, self.b, self.c = (self.root / n for n in "abc")
        for d in (self.a, self.b, self.c):
            (d / "lib").mkdir(parents=True)
        self.bytes = os.urandom(BIG)

    def put(self, folder, name="lib/big.so", data=None, mode=0o644):
        p = folder / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(self.bytes if data is None else data)
        os.chmod(p, mode)
        return p

    def need_clones(self):
        if not share.can_share(self.root):
            self.skipTest("this disk has no copy-on-write clones")


class Survey(ShareCase):
    def test_identical_files_kept_apart_are_found_and_shared_ones_count_once(self):
        self.need_clones()
        one = self.put(self.a)
        self.put(self.b)
        share._clone(str(one), str(self.c / "lib" / "big.so"))  # c shares a's already, as uv's installs do
        self.put(self.b, "lib/own.so", os.urandom(BIG))
        s = share.survey([self.a, self.b, self.c])
        self.assertTrue(s["exact"])
        size = one.stat().st_blocks * 512
        self.assertEqual(s["shown"], 4 * size)
        self.assertEqual(s["on_disk"], 3 * size, "a and c share one copy")
        self.assertEqual(s["twice"], size, "b's copy is the same bytes kept apart")
        f = s["folders"]
        self.assertEqual((f[str(self.a)]["own"], f[str(self.c)]["own"]), (0, 0), "deleting either frees nothing: the other holds it")
        self.assertEqual(f[str(self.b)], {"bytes": 2 * size, "own": 2 * size})

    def test_what_the_cache_holds_is_not_an_environments_own(self):
        self.need_clones()
        cache = Path(self.ws) / "cache"
        cached = self.put(cache, "archive/big.so")
        (self.a / "lib").mkdir(exist_ok=True)
        share._clone(str(cached), str(self.a / "lib" / "big.so"))
        s = share.survey([self.a], cache=cache)
        self.assertEqual(s["folders"][str(self.a)]["own"], 0, "deleting the environment frees nothing while the cache has it")
        self.assertEqual(s["on_disk"], cached.stat().st_blocks * 512)
        self.assertEqual(share.survey([self.a])["folders"][str(self.a)]["own"], cached.stat().st_blocks * 512)

    def test_small_files_and_different_bytes_are_left_out(self):
        self.put(self.a, "lib/small.py", b"x" * 100)
        self.put(self.b, "lib/small.py", b"x" * 100)
        self.put(self.a, "lib/big.so", os.urandom(BIG))
        self.put(self.b, "lib/big.so", os.urandom(BIG))  # the same length, other bytes
        self.assertEqual(share._twins(share._read([self.a, self.b])), [])


class Share(ShareCase):
    def test_identical_files_become_one_copy_and_nothing_an_environment_reads_changes(self):
        self.need_clones()
        self.put(self.a)
        kept = self.put(self.b, mode=0o755)
        self.put(self.c, "lib/renamed.dylib")
        other = self.put(self.b, "lib/own.so", os.urandom(BIG))
        before = {p: (sha(p), p.stat().st_mode, p.stat().st_mtime_ns) for p in (kept, other, self.c / "lib/renamed.dylib")}
        size = kept.stat().st_blocks * 512
        r = share.share([self.a, self.b, self.c])
        self.assertEqual(r, {"supported": True, "files": 2, "bytes": 2 * size})
        for p, was in before.items():
            self.assertEqual((sha(p), p.stat().st_mode, p.stat().st_mtime_ns), was, p)
        s = share.survey([self.a, self.b, self.c])
        self.assertEqual((s["twice"], s["on_disk"]), (0, 2 * size))
        self.assertEqual(share.share([self.a, self.b, self.c]), {"supported": True, "files": 0, "bytes": 0}, "nothing left to do")
        self.assertEqual([p for p in self.root.rglob("*") if p.name.endswith(share.TMP)], [])

    def test_a_write_to_one_copy_does_not_reach_the_others(self):
        self.need_clones()
        one, two = self.put(self.a), self.put(self.b)
        share.share([self.a, self.b])
        with open(two, "r+b") as f:
            f.write(b"changed")
        self.assertEqual(one.read_bytes(), self.bytes)
        self.assertNotEqual(two.read_bytes(), self.bytes)

    def test_only_one_folders_files_are_replaced_when_asked(self):
        self.need_clones()
        one, two, new = self.put(self.a), self.put(self.b), self.put(self.c)
        was = {p: (p.stat().st_ino, share.where(p)) for p in (one, two)}
        r = share.share([self.a, self.b], only=self.c)
        self.assertEqual(r["files"], 1)
        self.assertEqual({p: (p.stat().st_ino, share.where(p)) for p in (one, two)}, was, "the other environments are read, never written")
        self.assertIn(share.where(new), (share.where(one), share.where(two)))
        self.assertEqual(r["bytes"], new.stat().st_blocks * 512)

    def test_a_disk_without_clones_is_left_as_it_is(self):
        one, two = self.put(self.a), self.put(self.b)
        was = (two.stat().st_ino, sha(two))
        with mock.patch.object(share, "_clone", side_effect=share.Unsupported(45, "no clones here")):
            r = share.share([self.a, self.b])
            self.assertFalse(share.can_share(self.root))
        self.assertEqual(r, {"supported": False, "files": 0, "bytes": 0})
        self.assertEqual((two.stat().st_ino, sha(two)), was)
        self.assertEqual(one.read_bytes(), self.bytes)
        self.assertEqual(sorted(p.name for p in (self.b / "lib").iterdir()), ["big.so"], "nothing is left behind")

    def test_windows_is_left_as_it_is_without_opening_a_file(self):
        """Each file opened is one its virus scanner reads: with a few environments that took minutes, for nothing."""
        one = self.put(self.a)
        self.put(self.b)
        with mock.patch.object(share, "fcntl", None), mock.patch.object(share.os, "open", side_effect=AssertionError("opened")):
            self.assertEqual(share.share([self.a, self.b]), {"supported": False, "files": 0, "bytes": 0})
            self.assertIsNone(share.where(one))

    def test_a_file_that_changed_meanwhile_is_left_alone(self):
        self.need_clones()
        one, two = self.put(self.a), self.put(self.b)
        files = share._read([self.a, self.b])
        keep, f = (next(x for x in files if x.path == str(p)) for p in (one, two))
        two.write_bytes(os.urandom(BIG))
        self.assertFalse(share._replace(keep, f))
        self.assertNotEqual(two.read_bytes(), self.bytes)
        self.assertFalse(Path(str(two) + share.TMP).exists())

        # The proposed source can change too, after both files were measured.
        two.write_bytes(self.bytes)
        files = share._read([self.a, self.b])
        keep, f = (next(x for x in files if x.path == str(p)) for p in (one, two))
        one.write_bytes(os.urandom(BIG))
        self.assertFalse(share._replace(keep, f))
        self.assertEqual(two.read_bytes(), self.bytes)

    def test_hard_links_are_never_made(self):
        self.need_clones()
        one, two = self.put(self.a), self.put(self.b)
        share.share([self.a, self.b])
        self.assertNotEqual(one.stat().st_ino, two.stat().st_ino)
        self.assertEqual((one.stat().st_nlink, two.stat().st_nlink), (1, 1))


class Folders(WorkspaceCase):
    def env(self, rel, done=True):
        d = Path(self.ws) / rel
        (d / "bin").mkdir(parents=True)
        (d / "pyvenv.cfg").write_text("home = /usr/bin\n")
        if done:
            (d / models.DONE_MARK).write_text("")
        return d

    def test_the_environments_made_in_the_workspace_each_once(self):
        shared = self.env("work/envs/lock-py311-abc")
        own = self.env("work/envs/acme.thing-cpu")
        self.env("work/envs/acme.half-cpu", done=False)  # a set-up still going, or stopped
        os.symlink(shared.name, Path(self.ws) / "work/envs/acme.one-cpu")
        os.symlink(shared.name, Path(self.ws) / "work/envs/acme.two-cpu")
        self.assertEqual(share.folders(self.ws), [own, shared])

    def test_the_studios_own_count_only_inside_the_workspace_in_use(self):
        mine = self.env(".venv-voxmlx", done=False)
        outside = Path(self.ws).parent / f"outside-{os.getpid()}"
        try:
            (outside / "bin").mkdir(parents=True)
            (outside / "pyvenv.cfg").write_text("home = /usr/bin\n")
            envs = {"voxcpm": ("3.11", lambda: str(mine / "bin" / "python"), "x.txt", []),
                    "main": ("3.13", lambda: str(outside / "bin" / "python"), "y.txt", [])}
            with mock.patch.object(models, "envs", return_value=envs):
                self.assertEqual(share.folders(self.ws), [mine], "one named from somewhere else is the user's own")
                other = Path(self.ws) / "another-workspace"
                other.mkdir()
                self.assertEqual(share.folders(other), [], "another workspace has only what was made in it")
        finally:
            import shutil

            shutil.rmtree(outside, ignore_errors=True)


class Cache(WorkspaceCase):
    def test_uv_keeps_its_cache_on_the_workspaces_disk(self):
        env = {k: v for k, v in os.environ.items() if k not in ("UV_CACHE_DIR", "KAKAPO_UV_CACHE")}
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(config, "same_disk", return_value=True):
                self.assertIsNone(config.uv_cache_dir(), "uv's own cache is on this disk: what was downloaded before is used")
                self.assertNotIn("UV_CACHE_DIR", config.child_env())
                self.assertEqual(config.uv_cache_in_use(), config._uv_default_cache())
            with mock.patch.object(config, "same_disk", return_value=False):
                mine = Path(self.ws) / "work" / "uv-cache"
                self.assertEqual(config.uv_cache_dir(), mine, "from another disk uv would copy every file, and say nothing")
                self.assertEqual(config.child_env()["UV_CACHE_DIR"], str(mine))
                self.assertEqual(config.uv_cache_in_use(), mine)
            with mock.patch.dict(os.environ, {"KAKAPO_UV_CACHE": "/big/disk/uv"}):
                self.assertEqual(config.uv_cache_dir(), Path("/big/disk/uv"))
            with mock.patch.dict(os.environ, {"UV_CACHE_DIR": "/my/own"}), mock.patch.object(config, "same_disk", return_value=False):
                self.assertIsNone(config.uv_cache_dir(), "what the user set is kept")
                self.assertEqual(config.child_env()["UV_CACHE_DIR"], "/my/own")
                self.assertEqual(config.uv_cache_in_use(), Path("/my/own"))

    def test_same_disk_goes_by_the_nearest_folder_that_is_there(self):
        self.assertTrue(config.same_disk(self.ws, Path(self.ws) / "not" / "made" / "yet"))
        with mock.patch("os.stat", side_effect=OSError("gone")):
            self.assertFalse(config.same_disk(self.ws, self.ws))


if __name__ == "__main__":
    unittest.main()
