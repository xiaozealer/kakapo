"""Model library removal must change the actual files, including Hugging Face's shared store."""
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from kakapo import config, models
from kakapo.runtime import registry, setup
from kakapo.studio import server
from tests.helpers import WorkspaceCase, speech_engine


class StorageTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.root = Path(self.ws) / "work/models"
        env = patch.dict(os.environ, KAKAPO_MODELS=str(self.root), HF_HUB_CACHE=str(self.root / "hub"),
                         HF_HOME=str(Path(self.ws) / "shared"), KAKAPO_BACKEND="mlx", KAKAPO_LLM_PATH="",
                         KAKAPO_LOCAL_MODELS=str(Path(self.ws) / "private-registry"))
        env.start()
        self.addCleanup(env.stop)
        self.write_json("clone/bank/bank.json", {"NARRATOR": []})
        self.engine = speech_engine(self)
        self.client = TestClient(server.create_app(self.engine, line_checker=None))

    def tearDown(self):
        self.client.close()
        self.engine.close()
        super().tearDown()

    def report(self):
        return self.client.get("/api/models/storage").json()

    def remove(self, row):
        return self.client.post("/api/models/storage/remove", json={"id": row["id"]})

    def file(self, path, size=16):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        return path

    def blob(self, *repos):
        hub = config.hub_dir()
        key = "a" * 64
        blob = self.file(hub / "blobs/aa" / key, 2000000)
        (hub / "blobs/.huggingface-shared-blobs").write_text("1\n")
        links = []
        for repo in repos:
            link = models.cache_folder(repo) / "blobs" / ("b" * 64)
            link.parent.mkdir(parents=True)
            link.symlink_to(os.path.relpath(blob, link.parent))
            links.append(str(link.relative_to(hub)))
            snapshot = link.parent.parent / "snapshots/abc/model.bin"
            snapshot.parent.mkdir(parents=True)
            snapshot.symlink_to(os.path.relpath(link, snapshot.parent))
        blob.with_suffix(".refs").write_text("\n".join(links) + "\n")
        return blob

    def test_shared_program_is_a_runtime_only(self):
        folder = self.root / "plugins/kakapo.audio-cpp/program"
        self.file(folder / "audio.cpp/audiocpp_server", 1024)
        self.file(self.root / "plugins/acestep.ace-step-1.5/main/weights", 4096)
        reg = registry.load(workspace=self.ws, platform="darwin-arm64")
        with patch.object(registry, "load", return_value=reg):
            report = self.report()
            self.assertEqual(report["bytes"], 4096)
            self.assertEqual([x["plugin"] for x in report["rows"]], ["acestep.ace-step-1.5"])
            programs = self.client.get("/api/runtimes").json()["programs"]
            program = next(r for r in programs if r["id"] == "kakapo.audio-cpp")
            self.assertEqual((program["name"], program["bytes"], program["paths"]), ("audio.cpp", 1024, [str(folder)]))
            self.assertFalse(program["installed"])  # missing the verified archive receipt

    def test_program_can_be_downloaded_checked_removed_and_downloaded_again(self):
        import time

        from kakapo.runtime import runtime_sources

        reg = registry.load(workspace=self.ws, platform="darwin-arm64")
        plugin = reg.get("kakapo.audio-cpp")
        folder = self.root / "plugins/kakapo.audio-cpp/program"
        target = folder / "audio.cpp/audiocpp_server"
        weights = self.file(self.root / "plugins/acestep.ace-step-1.5/main/weights", 4096)
        body = {"runtime": plugin.id, "versions": [plugin.manifest.version]}

        def download(path, files, **kwargs):
            self.assertEqual(Path(path), folder)
            self.file(target, 1024)

        with (patch.object(registry, "load", return_value=reg),
              patch("kakapo.runtime.files.fetch", side_effect=download),
              patch.object(setup, "weights_ready", side_effect=lambda p: p.id == plugin.id and target.exists()),
              patch.object(runtime_sources.Sources, "latest_tag", return_value="0.9.9") as release,
              patch("kakapo.runtime.runtime_manager.Manager.check")):
            for _ in range(2):
                response = self.client.post("/api/runtimes/program", json=body)
                self.assertEqual(response.status_code, 200)
                for _ in range(100):
                    job = self.client.get("/api/runtimes/job").json()
                    if job["state"] != "running":
                        break
                    time.sleep(0.01)
                self.assertEqual(job["state"], "done", job)
                self.assertTrue(target.exists())
                checks = self.client.post("/api/runtimes/check-all", json={}).json()["checks"]
                self.assertEqual(checks[plugin.id]["latest"], "0.9.9")
                release.assert_called_with("0xShug0/audio.cpp")
                self.assertEqual(self.client.post("/api/runtimes/uninstall", json=body).status_code, 200)
                self.assertFalse(folder.exists())
                self.assertTrue(weights.exists())

    def test_external_hub_cache_survives_both_uninstall_routes_and_weights_only(self):
        external = Path(self.ws) / "shared/hub"
        with patch.dict(os.environ, HF_HUB_CACHE=str(external)):
            repo = "MERaLiON/MERaLiON-SER-v1"
            model = self.file(models.cache_folder(repo) / "snapshots/abc/model.bin", 2_000_000)
            row, = self.report()["rows"]
            self.assertEqual((row["plugin"], row["blocked"]), ("astar.meralion-ser", "external"))
            self.assertEqual(self.remove(row).status_code, 409)
            response = self.client.delete("/api/plugins/astar.meralion-ser")
            self.assertEqual(response.status_code, 409, response.text)
            self.assertTrue(model.is_file())
            plugin = registry.load(workspace=self.ws, platform="darwin-arm64").get("openbmb.voxcpm2")
            folder, = setup.kept_paths(plugin)
            voice = self.file(Path(folder) / "snapshots/abc/voice.safetensors")
            with self.assertRaises(OSError):
                setup.remove(plugin, self.ws, weights_only=True)
            self.assertTrue(voice.is_file())
            self.assertFalse(models._record().get("removed"))

    def test_linked_hub_ancestor_cannot_delete_or_mend_another_cache(self):
        external = self.root / "another-cache"
        external.mkdir(parents=True)
        config.hub_dir().symlink_to(external, target_is_directory=True)
        repo = "MERaLiON/MERaLiON-SER-v1"
        model = self.file(models.cache_folder(repo) / "snapshots/main/model.bin")
        link = model.parents[2] / "blobs/missing"
        link.parent.mkdir()
        link.symlink_to("missing-target")
        shared = models.shared_hf_cache() / model.parents[2].name
        self.file(shared / "blobs/missing")
        self.file(shared / "snapshots/main/model.bin")
        models.centralize()
        self.assertTrue(link.is_symlink())
        self.assertEqual(self.client.delete("/api/plugins/astar.meralion-ser").status_code, 409)
        self.assertTrue(model.exists())

    def test_directory_override_inside_workspace_is_not_owned(self):
        custom = Path(self.ws) / "my-weights"
        with patch.dict(os.environ, KAKAPO_SPEECH_WEIGHTS=str(custom)):
            path = self.file(custom / "2.0" / models.DONE_MARK)
            with self.assertRaises(OSError):
                models.remove({"weights": ("dir", "acme/test", lambda: config.speech_weights_dir("2.0"))})
            self.assertTrue(path.is_file())

    def test_multiple_cache_entries_preflight_before_removing_any(self):
        first, second = "acme/one", "acme/two"
        path = self.file(models.cache_folder(first) / "snapshots/a/model.bin")
        other = self.file(models.cache_folder(second) / "snapshots/b/model.bin")
        extra = self.file(models.cache_folder(second) / "snapshots/c/different.bin")
        with self.assertRaises(OSError):
            models.remove({"weights": ("cache", [first, second])})
        self.assertTrue(all(p.exists() for p in (path, other, extra)))
        self.assertFalse(models._record().get("removed"))

    def test_custom_cache_root_needs_an_unchanged_download_receipt(self):
        root = Path(self.ws) / "other-models"
        with patch.dict(os.environ, KAKAPO_MODELS=str(root), HF_HUB_CACHE=str(root / "hub")):
            repo = "acme/test"
            model = self.file(models.cache_folder(repo) / "snapshots/main/model.bin")
            with self.assertRaises(OSError):
                models.remove_cache(repo)
            models._save_record({"done": [repo]})
            other = self.file(model.parent / "user-file.txt")
            with self.assertRaises(OSError):
                models.remove_cache(repo)
            self.assertTrue(model.exists() and other.exists())
            another = "acme/test2"
            ready = self.file(models.cache_folder(another) / "snapshots/abc/model.bin")
            record = models._record()
            record["done"].append(another)
            models._save_record(record)
            models.remove_cache(another)
            self.assertFalse(ready.exists())
            self.assertTrue(other.exists())

    def test_hub_metadata_changes_preserve_receipt_for_owned_revisions(self):
        repo = "acme/owned"
        folder = models.cache_folder(repo)
        models._save_record({"started": [repo]})
        for rev in ("abc", "def"):
            self.file(folder / "snapshots" / rev / "model.safetensors")
        ref = self.file(folder / "refs/main")
        ref.write_text("a" * 40)
        models._save_record({"done": [repo]})
        ref.write_text("b" * 40)
        self.file(folder / ".no_exist/def/tokenizer.json", 0)
        self.file(folder / "snapshots/def/.DS_Store")
        extra = self.file(folder / "snapshots/def/user.txt")
        with self.assertRaises(OSError):
            models.remove_cache(repo)
        extra.unlink()
        models.remove_cache(repo)
        self.assertFalse(folder.exists())

    def test_uninstall_adopted_repo_unlinks_only_the_managed_link(self):
        repo = "acme/shared"
        folder = models.cache_folder(repo)
        shared = models.shared_hf_cache() / folder.name
        weight = self.file(shared / "snapshots/main/model.safetensors")
        folder.parent.mkdir(parents=True, exist_ok=True)
        folder.symlink_to(shared, target_is_directory=True)
        models.remove_cache(repo)
        self.assertFalse(os.path.lexists(folder))
        self.assertTrue(weight.is_file())

    def test_finishing_partial_download_does_not_claim_existing_files(self):
        repo = "acme/existing"
        model = self.file(models.cache_folder(repo) / "snapshots/main/model.bin")
        models._save_record({"started": [repo]})
        record = models._record()
        record["done"] = [repo]
        models._save_record(record)
        with self.assertRaises(OSError):
            models.remove_cache(repo)
        self.assertTrue(model.is_file())

    def test_external_blob_store_survives_cleanup(self):
        external = Path(self.ws) / "shared/hub"
        with patch.dict(os.environ, HF_HUB_CACHE=str(external)):
            blob = self.blob("other/Model")
            link, = (models.cache_folder("other/Model") / "blobs").iterdir()
            link.unlink()
            self.assertFalse(models.unused_blobs())
            with self.assertRaises(OSError):
                models.collect_blobs([blob])
            self.assertTrue(blob.is_file())

    def test_active_chat_snapshot_blocks_enclosing_cache_removal(self):
        repo = "someone/chat"
        folder = models.cache_folder(repo) / "snapshots/main"
        self.file(folder / "model.safetensors", 2_000_000)
        self.file(folder / "config.json")
        self.file(folder / "tokenizer.json")
        with patch.dict(os.environ, KAKAPO_REVIEWER_PATH=str(folder)):
            row = next(row for row in self.report()["rows"] if row["kind"] == "cache")
            self.assertEqual(row["blocked"], "external")
            self.assertEqual(self.remove(row).status_code, 409)
            self.assertTrue(folder.is_dir())

    def test_relative_paths_still_check_cache_ownership_and_links(self):
        os.chdir(self.ws)
        with patch.dict(os.environ, KAKAPO_MODELS="work/models", HF_HUB_CACHE="work/models/hub"):
            repo = "someone/model"
            path = self.file(models.cache_folder(repo) / "snapshots/main/model.bin")
            self.assertTrue(models.removal_check()(path.absolute().parents[2]))
            self.assertFalse(models.removal_check()(Path("work/models/hub/../other")))
            models.remove_cache(repo)
            self.assertFalse(path.exists())
            self.assertFalse(models.removal_check()(config.models_dir()))
        with patch.dict(os.environ, KAKAPO_MODELS="work/models", HF_HUB_CACHE="shared/hub"):
            path = self.file(models.cache_folder(repo) / "snapshots/main/model.bin")
            with self.assertRaises(OSError):
                models.remove_cache(repo)
            self.assertTrue(path.exists())

    def test_inventory_reads_protection_once_and_removal_checks_again(self):
        from kakapo.runtime import external

        for repo in ("someone/one", "someone/two"):
            self.file(models.cache_folder(repo) / "snapshots/main/model.bin", 2_000_000)
        with patch.object(external, "protected", wraps=external.protected) as snapshot:
            self.assertEqual(len(self.report()["rows"]), 2)
            snapshot.assert_called_once()
        with patch.object(external, "guard", side_effect=external.InUse("Model added after inventory")):
            with self.assertRaises(OSError):
                models.remove_cache(repo)
            self.assertTrue(models.cache_folder(repo).exists())

    def test_registration_in_another_workspace_stops_uninstall_and_startup_migration(self):
        from kakapo.runtime import external

        other = Path(self.ws) / "another"
        repo = "MERaLiON/MERaLiON-SER-v1"
        model = self.file(models.cache_folder(repo) / "snapshots/main/model.bin")
        legacy = self.file(Path(self.ws) / "work/llm/mine/config.json")
        for pid, file in (("local.one", model), ("local.two", legacy)):
            folder = str(file.parent)
            record = dict(id=pid, name=pid, folder=folder, real=folder, digest=pid, files={file.name: {"target": str(file)}})
            external.add(other, record, lambda tmp: tmp.mkdir())
        self.assertEqual(self.report()["rows"][0]["blocked"], "external")
        with self.assertRaises(OSError):
            models.remove_cache(repo)
        models.centralize()
        self.assertTrue(model.exists())
        self.assertTrue(legacy.exists())
        external.forget("local.one", other)
        self.assertTrue(model.exists())
        models.remove_cache(repo)
        self.assertFalse(model.exists())
        self.assertTrue(legacy.exists())

    def test_detached_drive_keeps_shared_blobs_protected(self):
        from kakapo.runtime import external

        blob = self.blob("other/Model")
        link, = (models.cache_folder("other/Model") / "blobs").iterdir()
        link.unlink()
        offline = str(Path(self.ws) / "not-mounted")
        record = dict(id="local.offline", name="Voice", folder=offline, real=offline, digest="other", files={"model.safetensors": {"target": str(blob)}})
        external.add(Path(self.ws) / "another", record, lambda tmp: tmp.mkdir())
        self.assertFalse(models.unused_blobs())
        with self.assertRaises(OSError):
            models.collect_blobs([blob])
        self.assertTrue(blob.exists())

    def test_shared_blob_survives_until_last_uninstall_and_is_counted_once(self):
        blob = self.blob("MERaLiON/MERaLiON-SER-v1", "old/Model")
        self.assertEqual(self.report()["bytes"], 2000000)
        first = self.client.delete("/api/plugins/astar.meralion-ser")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertTrue(blob.exists())
        old, = self.report()["rows"]
        self.assertEqual(old["name"], "old/Model")
        self.assertEqual(self.remove(old).json()["removed_bytes"], 2000000)
        self.assertFalse(blob.exists())
        self.assertFalse(models.cache_folder("old/Model").exists())

    def test_previous_uninstall_leftovers_only_and_missing_manifest_protected(self):
        blob = self.blob("old/Model")
        link, = (models.cache_folder("old/Model") / "blobs").iterdir()
        link.unlink()
        unknown = self.file(blob.with_name("a" * 63 + "1"))
        row, = self.report()["rows"]
        self.assertEqual(row["kind"], "leftovers")
        self.assertEqual(self.remove(row).status_code, 200)
        self.assertFalse(blob.exists())
        self.assertTrue(unknown.exists())

    def test_uninstall_does_not_import_again_at_startup(self):
        repo = "MERaLiON/MERaLiON-SER-v1"
        local = models.cache_folder(repo)
        shared = models.shared_hf_cache() / local.name
        src = self.file(shared / "snapshots/main/model.bin")
        self.file(local / "snapshots/main/model.bin")
        row, = self.report()["rows"]
        self.assertEqual(self.remove(row).status_code, 200)
        models.centralize()
        self.assertFalse(local.exists())
        self.assertTrue(src.exists())

    def test_role_change_stale_inventory_and_manually_added_chat(self):
        for repo in ("z/custom", "a/download"):
            folder = config.llm_dir() / repo.replace("/", "--")
            for name in ("config.json", "tokenizer.json", "model.safetensors"):
                self.file(folder / name)
        self.file(folder / models.DONE_MARK, 0)
        self.write_json(str(folder / ".voice-source.json"), {"repo": repo})
        download, manual = self.report()["rows"]
        self.assertFalse(download["blocked"])
        self.assertEqual(self.remove(manual).status_code, 409)
        with patch.dict(os.environ, KAKAPO_REVIEWER_PATH=str(folder)):
            self.assertEqual(self.remove(download).status_code, 409)
        self.assertEqual(self.remove({"id": "../chat"}).status_code, 409)
        self.file(folder / "new", 3)
        self.assertEqual(self.remove(download).status_code, 409)
        self.assertTrue(folder.exists())
        self.assertEqual(self.remove(self.report()["rows"][0]).status_code, 200)
        self.assertFalse(folder.exists())
        self.assertEqual(self.report()["previous"], ["a/download"])
        self.assertTrue(Path(manual["paths"][0]).exists())

    def test_missing_reference_cannot_break_another_repository(self):
        blob = self.blob("old/Model", "other/Model")
        refs = blob.with_suffix(".refs")
        refs.write_text(refs.read_text().splitlines()[0] + "\n")
        models.remove_cache("old/Model")
        self.assertTrue(blob.is_file())
        self.assertFalse(models.unused_blobs())

    def test_last_local_chat_can_be_explicitly_removed_with_roles(self):
        folder = config.llm_dir() / "My model"
        for name in ("config.json", "tokenizer.json", "model.safetensors"):
            self.file(folder / name)
        os.environ.update(KAKAPO_LLM_PATH=str(folder), KAKAPO_REVIEWER_PATH=str(folder),
                          KAKAPO_ASSISTANT="folder:" + str(folder))
        row, = self.report()["rows"]
        self.assertEqual(set(row["roles"]), {"director", "reviewer", "assistant"})
        self.assertEqual(self.remove(row).status_code, 409)
        response = self.client.post("/api/models/storage/remove", json={"id": row["id"], "confirm_roles": True, "confirm_folder": True})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(folder.exists())
        self.assertFalse(config.llm_path())
        self.assertFalse(config.assistant_choice())
        self.assertFalse(config.reviewer_chosen())

    def test_default_director_can_be_installed_removed_and_reinstalled(self):
        folder = config.llm_download_dir("director-0.8b")
        plugin = registry.load(workspace=self.ws).get("kakapo.director-0.8b")
        # Exercise real setup and removal against a tiny local payload instead of downloading 2 GB.
        script = (f"from pathlib import Path; p = Path({str(folder)!r}); p.mkdir(parents=True, exist_ok=True); "
                  f"[(p / name).write_bytes(b'{{}}') for name in ('model.safetensors', 'tokenizer.json', 'config.json', {models.DONE_MARK!r})]")
        with patch.object(models, "download_command", return_value=[sys.executable, "-c", script]):
            setup.set_up(plugin, self.ws, verify=False, share=False, adopt=False)
            row, = self.report()["rows"]
            self.assertIn("director", row["roles"])
            removed = self.client.post("/api/models/storage/remove", json={"id": row["id"], "confirm_roles": True})
            self.assertEqual(removed.status_code, 200, removed.text)
            self.assertFalse(folder.exists())
            default = next(p for p in self.client.get("/api/plugins").json()["plugins"] if p["id"] == plugin.id)
            self.assertTrue(default["default"])
            self.assertFalse(default["state"]["installed"])
            setup.set_up(plugin, self.ws, verify=False, share=False, adopt=False)
            self.assertTrue((folder / "model.safetensors").is_file())
            self.assertEqual(self.report()["rows"][0]["plugin"], plugin.id)

    @pytest.mark.usefixtures("optional_speech_catalogue")
    def test_remove_narrator_then_download_again(self):
        folder = self.root / "speech_mlx/2.0"
        self.file(folder / models.DONE_MARK)
        self.engine.version = "2.0"
        row, = self.report()["rows"]
        self.assertIn("speech", row["roles"])
        self.assertEqual(self.remove(row).status_code, 409)
        with patch.object(config, "speech_model", return_value="voxcpm2"):
            response = self.client.post("/api/models/storage/remove", json={"id": row["id"], "confirm_roles": True})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(folder.exists())
        self.assertEqual(self.engine.version, "voxcpm2")
        plugin = next(r for r in self.client.get("/api/plugins").json()["plugins"] if r["id"] == row["plugin"])
        self.assertFalse(plugin["state"]["weights"][0]["present"])
        self.file(folder / models.DONE_MARK)
        self.assertEqual(self.report()["rows"][0]["plugin"], row["plugin"])

    def test_external_chat_link_and_its_target_stay(self):
        folder = Path(self.ws) / "other"
        for name in ("config.json", "tokenizer.json", "model.safetensors"):
            self.file(folder / name)
        config.llm_dir().mkdir(parents=True)
        link = config.llm_dir() / "linked"
        link.symlink_to(folder)
        row, = self.report()["rows"]
        self.assertEqual(row["blocked"], "external")
        self.assertEqual(self.client.post("/api/models/storage/remove", json={"id": row["id"], "confirm_roles": True, "confirm_folder": True}).status_code, 409)
        self.assertTrue(link.is_symlink())
        self.assertTrue(folder.is_dir())

    @pytest.mark.usefixtures("optional_speech_catalogue")
    def test_weights_without_an_environment_and_busy_engine(self):
        path = self.file(self.root / "speech_mlx/2.0/model.safetensors")
        self.engine.version = "voxcpm2"
        row, = self.report()["rows"]
        with self.engine.lock:
            self.assertEqual(self.remove(row).status_code, 409)
        with patch("shutil.rmtree", side_effect=PermissionError("read only")):
            self.assertEqual(self.remove(row).status_code, 409)
        self.assertTrue(path.is_file())
        self.assertEqual(self.remove(row).status_code, 200)
        self.assertFalse(path.exists())
