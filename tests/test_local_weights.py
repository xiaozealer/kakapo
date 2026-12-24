"""Local imports use temporary workspaces, a fake Hub inventory and no model execution."""
import hashlib
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from kakapo import models
from kakapo.runtime import local_weights, registry, setup, share, weights
from kakapo.studio import chat_hub, plugins_api
from tests.test_plugin_setup import StandIns, tree
from tests.test_weights_reuse import FILES, REPO, Caches, make_cache


def inventory(repo):
    files = []
    for name, data in FILES.items():
        digest = hashlib.sha1(f"blob {len(data)}\0".encode() + data, usedforsecurity=False).hexdigest()
        lfs = SimpleNamespace(sha256=hashlib.sha256(data).hexdigest()) if name.endswith(".safetensors") else None
        files.append(SimpleNamespace(rfilename=name, size=len(data), blob_id=digest, lfs=lfs))
    return SimpleNamespace(id=repo, sha="a" * 40, siblings=files)


class LocalWeights(Caches):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, HF_HUB_OFFLINE="0", TRANSFORMERS_OFFLINE="0"))
        self.p = self.added()
        self.stand = StandIns()
        self.dest = self.weights(self.p.id)
        self.src = make_cache(self.shared)
        self.hub = self.enterContext(mock.patch.object(weights, "_repo_info", return_value=inventory(REPO)))

    def test_offline_flag_blocks_lookup_before_any_network_checks(self):
        for flag in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"):
            with mock.patch.dict(os.environ, {flag: "1"}), mock.patch.object(setup, "hf_access") as access:
                with self.assertRaisesRegex(setup.SetupError, "Offline mode"):
                    setup.set_up(self.p, self.ws, local_folder=str(self.src), run=self.stand.run)
                access.assert_not_called()
                self.hub.assert_not_called()
                self.assertFalse(self.dest.exists())

    def test_use_existing_snapshot_without_fetching_or_modifying_it(self):
        before = tree(self.shared)
        with mock.patch.object(share, "_clone", side_effect=share.Unsupported):
            result = setup.set_up(self.p, self.ws, local_folder=str(self.src), verify=False,
                                  run=self.stand.run, fetch=self.stand.fetch)
        self.assertTrue(result["state"]["ready"])
        self.assertEqual(self.stand.fetched, [])
        self.hub.assert_called_once_with(REPO, "")
        self.assertEqual(tree(self.shared), before)
        self.assertEqual(weights.marked(self.dest)["verified_revision"], "a" * 40)
        self.assertFalse((self.dest / "config.json").is_symlink())
        self.assertIsNone(local_weights.target(self.p, Path(self.ws)))
        with self.assertRaises(setup.SetupError):
            local_weights.install(self.p, Path(self.ws), self.src, lambda: False)
        self.hub.assert_called_once()

    def test_no_automatic_download_or_partial_install_on_failure(self):
        # Even a same-size file with different content must not be published.
        file = self.src / "model.safetensors"
        file.write_bytes(b"X" * file.stat().st_size)
        with self.assertRaisesRegex(setup.SetupError, "does not match"):
            setup.set_up(self.p, self.ws, local_folder=str(self.src), run=self.stand.run, fetch=self.stand.fetch)
        self.assertEqual((self.stand.commands, self.stand.fetched), ([], []))
        self.assertFalse(self.dest.exists())
        self.assertEqual(list(self.dest.parent.iterdir()), [])
        self.hub.side_effect = RuntimeError("private details")
        with self.assertRaisesRegex(setup.SetupError, "Cannot verify"):
            local_weights.install(self.p, Path(self.ws), self.src, lambda: False)
        self.assertFalse(self.dest.exists())

    def test_forbidden_link_malformed_inventory_and_stop(self):
        plain = self.elsewhere / "plain"
        plain.mkdir()
        (plain / "config.json").symlink_to(self.src / "config.json")
        with self.assertRaisesRegex(setup.SetupError, "incompatible"):
            local_weights.install(self.p, Path(self.ws), plain, lambda: False)
        with self.assertRaises(setup.Stopped):
            local_weights.install(self.p, Path(self.ws), self.src, lambda: True)
        self.hub.return_value.siblings[0].rfilename = "../out"
        with self.assertRaisesRegex(setup.SetupError, "Invalid model file"):
            local_weights.install(self.p, Path(self.ws), self.src, lambda: False)
        self.assertFalse(self.dest.exists())

    def test_registry_picks_the_correct_audio_checkpoint_for_this_runtime(self):
        for backend, platform in [("cuda", "linux-x86_64"), ("mlx", "darwin-arm64")]:
            reg = registry.load(workspace=self.ws, backend=backend, platform=platform)
            plugin = reg.get("openbmb.voxcpm2")
            w, dest = local_weights.target(plugin, Path(self.ws))
            self.assertEqual(w.repo, plugin.variant.weights[0].repo)
            self.hub.return_value = inventory(w.repo)
            local_weights.install(plugin, Path(self.ws), self.src, lambda: False)
            self.assertTrue(models._cached(w.repo))
            self.assertEqual((dest / "refs/main").read_text(), "a" * 40)
            self.assertTrue((setup._snapshot(w.repo) / "config.json").is_file())

    def test_discovery_and_chat_validation_use_only_local_files(self):
        cfg = {"config.json": b'{"model_type":"test"}', "tokenizer.json": b"{}", "model.safetensors": b"model"}
        chat = make_cache(self.shared, "owner/chat", files=cfg)
        make_cache(self.shared, "owner/incomplete", files={**cfg, "model.safetensors.index.json":
                   json.dumps({"weight_map": {"x": "missing.safetensors"}}).encode()})
        app = FastAPI()
        chat_hub.mount(app, None)
        plugins_api.mount(app, self.ws)
        client = TestClient(app, client=("127.0.0.1", 12345))
        with mock.patch.object(chat_hub.chat_runtimes, "resolve", return_value="test"), mock.patch.object(chat_hub.chat_validation, "check") as check:
            result = client.get("/api/models/local").json()
            self.assertEqual(result["chat"], [{"repo": "owner/chat", "runtime": "test", "folder": str(chat)}])
            audio = next(x for x in result["audio"] if x["id"] == self.p.id)
            self.assertEqual(audio["paths"], [str(self.src)])
            check.assert_not_called()
            self.assertEqual(client.post("/api/chat-hub/local", json={"folder": str(chat)}).json()["folder"], str(chat))
            check.assert_called_once_with(chat, "test")
        self.hub.assert_not_called()
        self.assertEqual(client.post("/api/chat-hub/local", json={"folder": "relative"}).status_code, 400)
        far = TestClient(app, client=("10.10.0.2", 12345))
        self.assertEqual(far.get("/api/models/local").status_code, 403)
        self.assertEqual(far.post("/api/chat-hub/local", json={"folder": str(chat)}).status_code, 403)
        self.assertEqual(far.post(f"/api/plugins/{self.p.id}/setup", json={"folder": str(self.src)}).status_code, 403)

    def test_setup_job_receives_local_path(self):
        app = FastAPI()
        plugins_api.mount(app, self.ws, run=self.stand.run, fetch=self.stand.fetch)
        client = TestClient(app, client=("127.0.0.1", 12345))
        done = threading.Event()
        original = plugins_api.Jobs._go

        def finished(*args):
            try:
                original(*args)
            finally:
                done.set()

        with mock.patch.object(plugins_api.Jobs, "_go", finished):
            response = client.post(f"/api/plugins/{self.p.id}/setup", json={"folder": str(self.src)})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(done.wait(20))
            job = client.get("/api/plugins/jobs/" + response.json()["job"]).json()
            self.assertEqual(job["state"], "done", job)
            self.assertNotIn(str(self.src), str(job))
            self.assertEqual(self.stand.fetched, [])
