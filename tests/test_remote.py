"""A model that runs somewhere else is one more plugin, used only when the project says so: the rule in select and the
registry in each combination, the project's `remote` field, work/remote.json, the pool's remote workers, and the key
never leaving the worker's environment. Every request goes to a fake endpoint served on 127.0.0.1."""
import copy
import importlib.util
import json
import os
import threading
import unittest
from pathlib import Path
from unittest import mock

from kakapo import memory
from kakapo.project.artifacts import ArtifactStore
from kakapo.project.store import ProjectStore
from kakapo.runtime import manifest as mf
from kakapo.runtime import registry as rg
from kakapo.runtime import remote_config as rc
from kakapo.runtime import select as sel
from kakapo.runtime.pool import EnvironmentMissing, Pool, default_env_python
from tests.helpers import WorkspaceCase
from tests.test_http_speech_plugin import KEY, FakeSpeech

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
HTTP = "generic.http-speech"
KEY_VAR = "VS_TEST_SPEECH_KEY"

BASE = {
    "plugin": {"id": "acme.local", "name": "Local", "version": "1.0.0", "protocol": 1, "code_licence": "Apache-2.0"},
    "about": {"en": "Speaks.", "zh": "说话。"},
    "licence": {"weights": "Apache-2.0", "commercial_use": "yes", "outputs": "unrestricted", "acceptance": False, "verified": True,
                "hosted_service": "yes"},
    "variant": [],
    "op": [{"contract": "speak/1", "languages": ["zh", "en"], "voice": {"modes": ["clone", "preset"]}, "direction": {"style_text": "native"}}],
}
LOCAL = {"name": "mlx", "backend": "mlx", "platforms": ["darwin-arm64"], "python": "3.11", "lock": "l.txt", "entry": "w.py", "memory_gb": 8,
         "weights": [{"source": "huggingface", "repo": "acme/local", "size_mb": 4000}]}
FAR = {"name": "remote", "backend": "remote", "entry": "w.py"}


def manifest(pid, variants, name=None, licence=None, modes=None):
    d = copy.deepcopy(BASE)
    d["plugin"].update(id=pid, name=name or pid.split(".")[1].title())
    d["licence"].update(licence or {})
    d["variant"] = [copy.deepcopy(v) for v in variants]
    if modes:
        d["op"][0]["voice"]["modes"] = list(modes)
    return mf.parse(d, f"/plugins/{pid}/plugin.toml", envs={})


LOCAL_ONLY = manifest("acme.local", [LOCAL])
FAR_ONLY = manifest("acme.far", [FAR], name="Far")
BOTH = manifest("acme.both", [LOCAL, FAR], name="Both")


def choose(plugins, remote=False, hosts=None, budget=16.0, needs=("lang:en",), backend="mlx", platform="darwin-arm64", **kw):
    return sel.choose("speak", needs, plugins, kw.pop("policy", "personal"), backend, platform, budget,
                      kw.pop("installed", {p.id for p in plugins}), remote=remote, hosts=hosts, **kw)


class SelectRule(unittest.TestCase):
    def test_never_remote_unless_the_project_allows_it(self):
        c = choose([FAR_ONLY], remote=False, hosts={"acme.far": "speech.example"})
        self.assertFalse(c)
        self.assertEqual(c.reason["en"], "The only models that can do this run somewhere else, and this project keeps everything on this computer.")
        self.assertIn("只在这台电脑上", c.reason["zh"])

    def test_remote_when_allowed_says_what_leaves_and_to_where(self):
        c = choose([FAR_ONLY], remote=True, hosts={"acme.far": "speech.example:8443"})
        self.assertIs(c.plugin, FAR_ONLY)
        self.assertEqual(c.variant.backend, "remote")
        self.assertEqual(c.reason["en"], "Using Far, which runs somewhere else: the text and audio of this step leave this computer and are "
                                         "sent to speech.example:8443, because no model on this computer can do this.")
        self.assertIn("离开这台电脑", c.reason["zh"])
        self.assertIn("speech.example:8443", c.reason["zh"])

    def test_remote_only_when_set_up(self):
        c = choose([FAR_ONLY], remote=True, hosts={})
        self.assertFalse(c)
        self.assertEqual(c.reason["en"], "The only models that can do this run somewhere else, and none of them is set up yet.")
        # without hosts, `installed` says what is set up
        self.assertFalse(choose([FAR_ONLY], remote=True, installed=set()))
        c = choose([FAR_ONLY], remote=True, installed={"acme.far"})
        self.assertTrue(c)
        self.assertIn("the service it is set up for", c.reason["en"])

    def test_a_local_model_that_meets_the_needs_wins_even_when_remote_is_allowed(self):
        c = choose([FAR_ONLY, LOCAL_ONLY], remote=True, hosts={"acme.far": "h"})
        self.assertIs(c.plugin, LOCAL_ONLY)
        self.assertNotIn("somewhere else", c.reason["en"])

    def test_remote_when_no_local_model_fits(self):
        c = choose([FAR_ONLY, LOCAL_ONLY], remote=True, hosts={"acme.far": "h"}, budget=4.0)
        self.assertIs(c.plugin, FAR_ONLY)
        self.assertIn("every model here needs more memory than the 4 GB free (the smallest needs 8 GB)", c.reason["en"])
        c = choose([FAR_ONLY, LOCAL_ONLY], remote=False, hosts={"acme.far": "h"}, budget=4.0)
        self.assertFalse(c)
        self.assertIn("needs more memory", c.reason["en"])

    def test_a_plugin_with_both_variants(self):
        c = choose([BOTH], remote=True, hosts={"acme.both": "h"})
        self.assertEqual(c.variant.backend, "mlx")  # the local one when it runs here
        c = choose([BOTH], remote=False, backend="cuda", platform="linux-x86_64", hosts={"acme.both": "h"})
        self.assertFalse(c)  # its local variant does not run there, and remote is not allowed
        c = choose([BOTH], remote=True, backend="cuda", platform="linux-x86_64", hosts={"acme.both": "h"})
        self.assertEqual(c.variant.name, "remote")
        c = choose([BOTH], remote=True, budget=2.0, hosts={"acme.both": "h"})
        self.assertEqual(c.variant.name, "remote")  # too big here: the same model, somewhere else

    def test_variant_helpers(self):
        self.assertEqual(sel.variant_for(BOTH, "mlx", "darwin-arm64").name, "mlx")
        self.assertIsNone(sel.variant_for(FAR_ONLY, "mlx", "darwin-arm64"))
        self.assertEqual(sel.variant_for(FAR_ONLY, "mlx", "darwin-arm64", remote=True).name, "remote")
        self.assertIsNone(sel.local_variant(FAR_ONLY, "remote", None))

    def test_preferred_remote(self):
        c = choose([FAR_ONLY, LOCAL_ONLY], remote=False, hosts={"acme.far": "h"}, preferred="acme.far")
        self.assertIs(c.plugin, LOCAL_ONLY)
        self.assertIn("Far, the one chosen, runs somewhere else, which this project does not allow", c.reason["en"])
        c = choose([FAR_ONLY, LOCAL_ONLY], remote=True, hosts={}, preferred="acme.far")
        self.assertIn("runs somewhere else and is not set up yet", c.reason["en"])
        c = choose([FAR_ONLY, LOCAL_ONLY], remote=True, hosts={"acme.far": "h"}, preferred="acme.far")
        self.assertIs(c.plugin, FAR_ONLY)
        self.assertTrue(c.reason["en"].endswith("sent to h, as chosen."))

    def test_the_bundled_http_plugin_is_never_picked_for_a_clone(self):
        http = rg.load(backend="mlx", installed=False).get(HTTP)
        c = sel.choose("speak", ["lang:en", "voice:clone"], [http], "personal", "mlx", "darwin-arm64", 16, {HTTP}, remote=True, hosts={HTTP: "h"})
        self.assertFalse(c)
        self.assertIn("clone", c.reason["en"])
        c = sel.choose("speak", ["lang:en", "voice:preset"], [http], "personal", "mlx", "darwin-arm64", 16, {HTTP}, remote=True, hosts={HTTP: "h"})
        self.assertTrue(c)

    def test_licence_policy_as_today(self):
        http = rg.load(backend="mlx", installed=False).get(HTTP)
        self.assertTrue(sel.allowed(http.manifest, "personal"))
        self.assertFalse(sel.allowed(http.manifest, "commercial-safe"))  # conditional and unverified
        c = sel.choose("speak", ["lang:en"], [http], "commercial-safe", "mlx", "darwin-arm64", 16, {HTTP}, remote=True, hosts={HTTP: "h"})
        self.assertFalse(c)
        self.assertIn("licence setting", c.reason["en"])
        self.assertEqual(http.manifest.licence.conditions, ("the terms of the service you configure",))
        self.assertEqual((http.manifest.licence.outputs, http.manifest.licence.commercial_use, http.manifest.licence.verified),
                         ("conditional", "conditional", False))

    def test_every_reason_is_one_sentence(self):
        for c in (choose([FAR_ONLY]), choose([FAR_ONLY], remote=True, hosts={"acme.far": "h"}),
                  choose([FAR_ONLY, LOCAL_ONLY], remote=True, hosts={"acme.far": "h"}, budget=1.0), choose([FAR_ONLY], remote=True, hosts={})):
            self.assertTrue(c.reason["en"].endswith("."), c.reason)
            self.assertEqual(c.reason["en"].count(". "), 0, c.reason)
            self.assertTrue(c.reason["zh"].endswith("。"), c.reason)


class RegistryRule(unittest.TestCase):
    def test_remote_plugin_found_whatever_the_backend(self):
        for backend in ("mlx", "cuda", "cpu"):
            for platform in (None, "darwin-arm64", "linux-x86_64"):
                p = rg.load(backend=backend, platform=platform, installed=False).get(HTTP)
                self.assertIsNotNone(p.variant, (backend, platform))
                self.assertEqual(p.variant.backend, "remote")
                self.assertTrue(p.remote)

    def test_local_variant_first(self):
        self.assertEqual(BOTH.variant_for("mlx", "darwin-arm64").name, "mlx")
        self.assertEqual(BOTH.variant_for("cuda", "linux-x86_64").name, "remote")
        p = rg.Plugin(BOTH, BOTH.variant_for("mlx", "darwin-arm64"), "installed", "/plugins/acme.both")
        self.assertFalse(p.remote)
        far = p.using(sel.remote_variant(BOTH))
        self.assertTrue(far.remote)
        self.assertEqual(far.id, p.id)
        self.assertIs(p.using(p.variant), p)
        with self.assertRaises(ValueError):
            p.using(LOCAL_ONLY.variants[0].__class__(name="other", backend="cpu"))


class ProjectField(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.art = ArtifactStore(self.ws)
        self.ps = ProjectStore(self.ws, self.art)

    def test_default_no_and_old_files_read_as_no(self):
        p = self.ps.create("Ad read")
        self.assertIs(p.remote, False)
        f = Path(self.ws) / "studio/projects" / p.id / "project.json"
        data = json.loads(f.read_text())
        self.assertIs(data["remote"], False)
        del data["remote"]
        f.write_text(json.dumps(data))
        self.assertIs(self.ps.load(p.id).remote, False)
        data["remote"] = "yes"  # anything but true is no
        f.write_text(json.dumps(data))
        self.assertIs(self.ps.load(p.id).remote, False)

    def test_change(self):
        p = self.ps.create("Ad read")
        self.assertIs(self.ps.change(p.id, remote=True).remote, True)
        self.assertIs(self.ps.load(p.id).remote, True)
        self.assertIs(self.ps.change(p.id, name="Other").remote, True)  # untouched when not given
        from kakapo.project.model import ProjectError

        with self.assertRaises(ProjectError):
            self.ps.change(p.id, remote="on")
        self.assertIs(self.ps.change(p.id, remote=False).remote, False)


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class ProjectApi(WorkspaceCase):
    def test_patch_remote(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from kakapo.studio import projects_api

        app = FastAPI()
        app.include_router(projects_api.make_router(self.ws))
        with TestClient(app) as client:
            p = client.post("/api/projects", json={"name": "Ad read"}).json()
            self.assertIs(p["remote"], False)
            r = client.patch(f"/api/projects/{p['id']}", json={"remote": True})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertIs(r.json()["remote"], True)
            self.assertIs(client.get(f"/api/projects/{p['id']}").json()["remote"], True)
            r = client.patch(f"/api/projects/{p['id']}", json={"remote": "yes"})
            self.assertEqual(r.status_code, 400)
            self.assertEqual(r.json()["detail"], "A project's remote setting is true or false.")


class RemoteConfig(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.http = rg.load(backend="mlx", installed=False).get(HTTP)

    def test_set_get_remove(self):
        self.assertIsNone(rc.get(self.ws, HTTP))
        e = rc.set(self.ws, HTTP, "https://speech.example:8443/v1/", key_env=KEY_VAR, options={"voice": "nova"})
        self.assertEqual((e.base_url, e.host, e.key_env), ("https://speech.example:8443/v1", "speech.example:8443", KEY_VAR))
        self.assertEqual(rc.get(self.ws, HTTP), e)
        self.assertEqual(rc.hosts(self.ws), {HTTP: "speech.example:8443"})
        saved = json.loads((Path(self.ws) / "work" / "remote.json").read_text())
        self.assertEqual(saved, {"plugins": {HTTP: {"base_url": "https://speech.example:8443/v1", "key_env": KEY_VAR, "options": {"voice": "nova"}}}})
        self.assertTrue(rc.remove(self.ws, HTTP))
        self.assertFalse(rc.remove(self.ws, HTTP))
        self.assertIsNone(rc.get(self.ws, HTTP))

    def test_refuses_what_would_hold_a_key(self):
        for kw in ({"base_url": "https://user:pw@speech.example/v1"}, {"base_url": "https://speech.example/v1?key=abc"},
                   {"base_url": "ftp://speech.example"}, {"base_url": ""},
                   {"base_url": "https://speech.example/v1", "key_env": KEY},
                   {"base_url": "https://speech.example/v1", "options": {"api_key": "abc"}},
                   {"base_url": "https://speech.example/v1", "options": {"Authorization": "Bearer abc"}}):
            with self.assertRaises(rc.RemoteConfigError) as cm:
                rc.set(self.ws, HTTP, **kw)
            self.assertTrue(str(cm.exception).endswith("."))
            self.assertNotIn(KEY, str(cm.exception))
        self.assertFalse((Path(self.ws) / "work" / "remote.json").exists())

    def test_status(self):
        st = rc.status(self.ws, self.http)
        self.assertEqual(st["set_up"], False)
        self.assertEqual(st["en"], "Speech service (HTTP) is not set up: give the address of its service (and the name of the variable "
                                   "holding its key) in work/remote.json.")
        self.assertTrue(st["zh"].endswith("。"))
        rc.set(self.ws, HTTP, "http://127.0.0.1:1/v1", key_env=KEY_VAR)
        with mock.patch.dict(os.environ, {KEY_VAR: ""}):
            st = rc.status(self.ws, self.http)
        self.assertEqual(st["set_up"], False)
        self.assertIn(f"the variable {KEY_VAR} that should hold its key is empty", st["en"])
        with mock.patch.dict(os.environ, {KEY_VAR: KEY}):
            st = rc.status(self.ws, self.http)
            self.assertEqual((st["set_up"], st["host"]), (True, "127.0.0.1:1"))
            self.assertEqual(rc.worker_env(self.ws, self.http), {"VS_REMOTE_KEY": KEY})
            params = rc.load_params(self.ws, self.http, {"weights": {}, "options": {}})
        self.assertNotIn(KEY, json.dumps(params))
        self.assertEqual(params["options"], {"model": "tts-1", "voice": "alloy", "speed": 1.0, "instructions": True, "timeout_s": 60,
                                             "base_url": "http://127.0.0.1:1/v1"})
        rc.set(self.ws, HTTP, "http://127.0.0.1:1/v1")  # a service without a key
        self.assertTrue(rc.status(self.ws, self.http)["set_up"])
        self.assertEqual(rc.worker_env(self.ws, self.http), {})

    def test_the_plugins_list_says_ready_only_once_it_is_set_up(self):
        """The Models sheet reads state(): a service no one has pointed anywhere is not ready, and says what to do."""
        from kakapo.runtime import setup as su

        p = rg.load(workspace=self.ws).get(HTTP)
        st = su.state(p, self.ws)
        self.assertEqual((st["ready"], st["remote"]), (False, {"set_up": False, "host": ""}))
        self.assertIn("work/remote.json", st["next"]["en"])
        rc.set(self.ws, HTTP, "http://127.0.0.1:9/v1")
        st = su.state(p, self.ws)
        self.assertEqual((st["ready"], st["remote"]), (True, {"set_up": True, "host": "127.0.0.1:9"}))
        self.assertEqual(st["catalogue"], None)

    def test_a_broken_file_is_not_set_up(self):
        f = Path(self.ws) / "work" / "remote.json"
        f.parent.mkdir(parents=True)
        f.write_text("{not json")
        self.assertEqual(rc.read(self.ws), {})
        f.write_text(json.dumps({"plugins": {HTTP: {"base_url": "https://u:p@h/v1"}}}))
        self.assertEqual(rc.read(self.ws), {})


class RemotePool(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.fake = FakeSpeech()
        self.http = rg.load(backend="mlx", installed=False).get(HTTP)
        self.pool = Pool(workspace=self.ws)
        self._env = mock.patch.dict(os.environ, {KEY_VAR: KEY})
        self._env.start()

    def tearDown(self):
        self.pool.stop_all()
        self._env.stop()
        self.fake.close()
        super().tearDown()

    def item(self, name="a.wav", **kw):
        return {"key": "k", "text": "Hello there.", "lang": "en", "seed": 0, "voice": {"refs": []}, "direction": kw.pop("direction", {}),
                "out": os.path.join(self.ws, name)}

    def test_unconfigured_is_not_started(self):
        with self.assertRaises(EnvironmentMissing) as cm:
            self.pool.run(self.http, "speak/1", [self.item()])
        self.assertIn("is not set up", str(cm.exception))
        with self.assertRaises(EnvironmentMissing):
            default_env_python(self.http)  # so the executor counts it as not installed
        self.assertEqual(self.fake.requests, [])

    def test_runs_with_the_studios_python_off_the_gpu_lane_and_not_resident(self):
        rc.set(self.ws, HTTP, self.fake.base, key_env=KEY_VAR, options={"voice": "nova"})
        import sys

        self.assertEqual(default_env_python(self.http), sys.executable)
        self.assertEqual(self.pool.need_gb(self.http), 0.0)
        got = {}
        with self.pool.gpu:  # a local model holds the GPU lane: the remote run does not wait for it
            t = threading.Thread(target=lambda: got.update(r=self.pool.run(self.http, "speak/1", [self.item(direction={"style_text": "warm"})])))
            t.start()
            t.join(30)
        self.assertFalse(t.is_alive())
        it = got["r"]["items"][0]
        self.assertTrue(it["ok"], it)
        self.assertEqual(it["lowering"]["native"]["host"], self.fake.host)
        self.assertNotIn(HTTP, memory._RESIDENTS)
        self.assertNotIn(HTTP, self.pool.peak_gb)
        c = self.pool.client(self.http)
        self.assertEqual(c.command[0], sys.executable)
        req = self.fake.requests[-1]
        self.assertEqual(req["headers"]["Authorization"], f"Bearer {KEY}")
        self.assertEqual((req["body"]["voice"], req["body"]["instructions"]), ("nova", "warm"))
        s = self.pool.settings(self.http)
        self.assertEqual(s["host"], self.fake.host)

    def test_settings_follow_the_address(self):
        rc.set(self.ws, HTTP, self.fake.base, key_env=KEY_VAR)
        k1 = self.pool._settings_key(self.http)
        rc.set(self.ws, HTTP, "http://127.0.0.1:1/v1", key_env=KEY_VAR)
        self.assertNotEqual(k1, self.pool._settings_key(self.http))

    def test_only_this_plugins_key_reaches_the_worker(self):
        rc.set(self.ws, HTTP, self.fake.base)  # no key: none is sent, even if one is lying around
        with mock.patch.dict(os.environ, {"VS_REMOTE_KEY": "stray"}):
            it = self.pool.run(self.http, "speak/1", [self.item()])["items"][0]
        self.assertTrue(it["ok"], it)
        self.assertNotIn("Authorization", self.fake.requests[-1]["headers"])

    def test_an_edited_remote_json_starts_a_new_worker(self):
        rc.set(self.ws, HTTP, self.fake.base, key_env=KEY_VAR, options={"voice": "nova"})
        self.pool.run(self.http, "speak/1", [self.item()])
        old = self.pool.client(self.http)
        k1 = old.settings_key
        rc.set(self.ws, HTTP, self.fake.base, key_env=KEY_VAR, options={"voice": "alloy"})
        it = self.pool.run(self.http, "speak/1", [self.item("b.wav")])["items"][0]
        self.assertTrue(it["ok"], it)
        self.assertEqual(self.fake.requests[-1]["body"]["voice"], "alloy")  # not the old worker, still pointed at nova
        new = self.pool.client(self.http)
        self.assertIsNot(new, old)
        self.assertTrue(old.closed)
        self.assertNotEqual(new.settings_key, k1)
        self.assertIn(new.settings_key, self.pool._settings)

    def test_no_worker_but_the_remote_one_sees_a_remote_key(self):
        import sys

        from tests.test_pool import install_plugins, make_registry

        rc.set(self.ws, HTTP, self.fake.base, key_env=KEY_VAR)
        rc.set(self.ws, "other.remote", self.fake.base, key_env="VS_TEST_OTHER_KEY")
        install_plugins(self.ws)
        tone = make_registry(self.ws).get("test.tone")
        pool = Pool(lambda plugin: sys.executable, workspace=self.ws, env=lambda: dict(os.environ))
        try:
            with mock.patch.dict(os.environ, {"VS_TEST_OTHER_KEY": "other", "VS_REMOTE_KEY": "stray"}):
                local = pool.client(tone)._environment()
                remote = pool.client(self.http)._environment()
        finally:
            pool.stop_all()
        for name in (KEY_VAR, "VS_TEST_OTHER_KEY", "VS_REMOTE_KEY"):
            self.assertNotIn(name, local)
        self.assertEqual(remote.get("VS_REMOTE_KEY"), KEY)  # its own key, under the name it reads
        self.assertNotIn(KEY_VAR, remote)
        self.assertNotIn("VS_TEST_OTHER_KEY", remote)
        self.assertNotIn(KEY, local.values())


class KeyNeverLeaks(WorkspaceCase):
    """A whole job through the executor (read only here), then everything the run left behind is searched for the key."""

    def setUp(self):
        super().setUp()
        self.fake = FakeSpeech()
        self._env = mock.patch.dict(os.environ, {KEY_VAR: KEY})
        self._env.start()
        rc.set(self.ws, HTTP, self.fake.base, key_env=KEY_VAR)

    def tearDown(self):
        self._env.stop()
        self.fake.close()
        super().tearDown()

    def test_key_appears_nowhere(self):
        from kakapo.runtime.executor import Executor

        reg = rg.load(backend="mlx", installed=False)
        pool = Pool(workspace=self.ws)
        art = ArtifactStore(self.ws)
        store = ProjectStore(self.ws, art)
        ex = Executor(self.ws, reg, pool, art, store, budget=lambda: 16.0, log=lambda *a: None)
        p = store.create("Ad read")
        store.change(p.id, remote=True)
        try:
            jid = ex.start(p.id, [{"op": "speak/1", "plugin": HTTP, "args": {"text": "Hello there.", "lang": "en",
                                                                             "direction": {"style_text": "warm"}}}])
            ok = ex.wait(jid, 30)
            self.fake.mode["status"] = 401  # and a failure, whose sentence must not carry it either
            jid2 = ex.start(p.id, [{"op": "speak/1", "plugin": HTTP, "args": {"text": "Again.", "lang": "en"}}])
            bad = ex.wait(jid2, 30)
        finally:
            pool.stop_all()
        self.assertEqual(ok["state"], "done", ok)
        self.assertEqual(bad["state"], "failed", bad)
        self.assertIn("did not accept the key (HTTP 401)", json.dumps(bad))
        self.assertTrue(any(r["headers"].get("Authorization") == f"Bearer {KEY}" for r in self.fake.requests))  # it was used
        rec = art.record(ok["steps"][0]["artifacts"][0])
        self.assertEqual(rec["variant"], "remote")
        self.assertEqual(rec["lowering"]["native"]["host"], self.fake.host)
        leaks = [str(f) for f in Path(self.ws).rglob("*") if f.is_file() and KEY.encode() in f.read_bytes()]
        self.assertEqual(leaks, [])
        self.assertNotIn(KEY, json.dumps([ok, bad]))
        self.assertTrue((Path(self.ws) / "work" / "plugins.log").exists())


if __name__ == "__main__":
    unittest.main()
