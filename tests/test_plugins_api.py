"""The plugin routes (studio/plugins_api.py) through FastAPI's test client, with the stand-in environment maker and
downloader of test_plugin_setup."""
import os
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.test_plugin_setup import HAVE_TOML, SDK, SetupCase, StandIns, copy_plugin

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
except ImportError:  # pragma: no cover
    FastAPI = None

from kakapo import config
from kakapo.studio import plugins_api


@unittest.skipUnless(HAVE_TOML and FastAPI is not None, "needs tomllib and fastapi")
class PluginRoutes(SetupCase):
    def setUp(self):
        super().setUp()
        self.stand = StandIns()
        self.app = FastAPI()
        self.router = plugins_api.mount(self.app, self.ws, run=self.stand.run, fetch=self.stand.fetch, budget=64)
        self.client = TestClient(self.app)
        nowhere = mock.patch.object(config, "uv_cache_in_use", return_value=Path(self.ws) / "no-cache")  # never this computer's own
        nowhere.start()
        self.addCleanup(nowhere.stop)

    def add(self, src="template", **kw):
        folder = copy_plugin(SDK / src, self.elsewhere, **kw)
        self.assertEqual(self.cli("add", str(folder))[0], 0)

    def wait(self, job, timeout=30):
        t = time.time()
        while time.time() - t < timeout:
            v = self.client.get(f"/api/plugins/jobs/{job}").json()
            if v["state"] != "running":
                return v
            time.sleep(0.05)
        self.fail("the set-up job did not finish")

    def test_a_models_licence_is_shown_and_never_asked_to_be_accepted(self):
        """Drama 3's licence once had to be accepted here. As in other local model tools, it is now only shown: the
        sheet reads it, and there is no step to accept it."""
        mac = mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "mlx"})  # Drama 3 is a model of the Mac's sheet only (CI runs on Linux)
        mac.start()
        self.addCleanup(mac.stop)

        drama = "fishaudio.drama3"
        self.assertNotIn("licence", self.one(drama)["state"])
        lic = self.client.get(f"/api/plugins/{drama}/licence").json()
        self.assertEqual(lic["text"], "")
        self.assertFalse({"must_accept", "accepted", "accepted_at"} & set(lic))
        self.assertTrue(lic["url"].startswith("https://"))  # read on the maker's page: the folder has no copy
        self.assertIn(self.client.post(f"/api/plugins/{drama}/accept").status_code, (404, 405))

    def test_what_the_environments_take_on_disk_and_sharing_it(self):
        import os

        from kakapo import models
        from kakapo.runtime import setup as su
        from kakapo.runtime import share

        self.assertEqual(self.client.get("/api/plugins/disk").json()["environments"], [])
        self.add()
        self.wait(self.client.post("/api/plugins/example.tone/setup").json()["job"])
        made = su.shared_env_dir(self.plugin("example.tone"), self.ws)
        other = Path(self.ws) / "work/envs/acme.other-cpu"  # another plugin's environment, with the same library in it
        data = os.urandom(share.MIN_BYTES * 4)
        for d in (made, other):
            (d / "lib").mkdir(parents=True)
            (d / "lib" / "libbig.so").write_bytes(data)
        (other / models.DONE_MARK).write_text("")
        size = (made / "lib" / "libbig.so").stat().st_blocks * 512

        d = self.client.get("/api/plugins/disk").json()
        self.assertEqual([(e["name"], e["plugins"]) for e in d["environments"]], [("acme.other-cpu", []), (made.name, ["example.tone"])])
        self.assertEqual(d["shown"], 2 * size)
        if not share.can_share(made):  # a disk without clones: sizes only, nothing to press
            self.assertIsNone(d["twice"])
            self.assertEqual(self.client.post("/api/plugins/disk/maintain").json(), d)
            self.assertFalse(self.client.post("/api/plugins/disk/share").json()["supported"])
            return
        self.assertEqual((d["exact"], d["on_disk"], d["twice"]), (True, 2 * size, size))
        self.assertEqual([e["own"] for e in d["environments"]], [size, size])
        with mock.patch.object(share, "share", wraps=share.share) as sharing:
            maintained = self.client.post("/api/plugins/disk/maintain").json()
            self.assertEqual((maintained["on_disk"], maintained["twice"]), (size, 0))
            self.assertEqual([e["own"] for e in maintained["environments"]], [0, 0])
            self.assertEqual(self.client.post("/api/plugins/disk/maintain").json(), maintained)
            sharing.assert_called_once()
        self.assertEqual(self.client.get("/api/plugins/disk").json(), maintained)
        manual = self.client.post("/api/plugins/disk/share").json()
        self.assertEqual((manual["files"], manual["bytes"], manual["disk"]), (0, 0, maintained))
        self.assertEqual((made / "lib" / "libbig.so").read_bytes(), data)

        code, out, _ = self.cli("disk")
        self.assertEqual(code, 0)
        self.assertIn("example.tone", out)
        self.assertIn("\"its own\" is what deleting one frees", out)
        self.assertNotIn("kept twice", out)

    def test_files_are_not_shared_while_a_plugin_is_being_set_up(self):
        self.add()
        gate = threading.Event()
        run = self.stand.run
        self.router.jobs.run = lambda cmd, stop=None: (gate.wait(10), run(cmd, stop))[1]
        job = self.client.post("/api/plugins/example.tone/setup").json()["job"]
        try:
            r = self.client.post("/api/plugins/disk/share")
            self.assertEqual(r.status_code, 409)
            self.assertIn("being set up", r.json()["detail"])
            report = {"twice": 100, "environments": []}
            with mock.patch.object(plugins_api.sh, "report", return_value=report), mock.patch.object(plugins_api.sh, "share") as share:
                self.assertEqual(self.client.post("/api/plugins/disk/maintain").json(), report)
                share.assert_not_called()
        finally:
            gate.set()
            self.wait(job)

    def one(self, pid):
        r = self.client.get("/api/plugins")
        self.assertEqual(r.status_code, 200)
        return next(p for p in r.json()["plugins"] if p["id"] == pid)

    def test_what_a_model_does_and_what_runs_it_come_from_its_manifest(self):
        """The Model Library's badges: every operation, those used only when named ([[op]] auto = false), and the
        runtime that runs the picked variant, kept apart from `runtime` (a data-only model of a runtime)."""
        mac = mock.patch.dict(os.environ, {"KAKAPO_BACKEND": "mlx"})
        mac.start()
        self.addCleanup(mac.stop)
        breeze, voxcpm = self.one("breezeblue.breeze-tts2"), self.one("openbmb.voxcpm2")
        # Breeze designs voices (Design a Voice…, scored); its speech only clones the voices it designed, when named
        self.assertEqual((breeze["operations"], breeze["named_only"]), (["design_voice/1", "speak/1"], ["speak/1"]))
        # VoxCPM2 narrates; its voice design makes the starter voices, when named
        self.assertEqual((voxcpm["operations"], voxcpm["named_only"]), (["speak/1", "design_voice/1"], ["design_voice/1"]))
        for p in (breeze, voxcpm):
            self.assertEqual((p["runtime"], p["runs_with"]), (None, "kakapo.mlx-audio"), p["id"])
        self.add()
        tone = self.one("example.tone")
        self.assertEqual((tone["named_only"], tone["runtime"], tone["runs_with"]), ([], None, None))

    def test_list_licence_setup_job_and_delete(self):
        self.add(licence="acceptance = true")  # an older manifest's key: read past
        p = self.one("example.tone")
        self.assertEqual((p["name"], p["version"], p["source"], p["operations"]), ("Tone (template)", "1.0.0", "installed", ["speak/1"]))
        self.assertEqual(p["variant"]["name"], "cpu")
        self.assertEqual(p["licence"]["commercial_use"], "yes")
        self.assertNotIn("acceptance", p["licence"])
        self.assertFalse(p["state"]["ready"])
        bundled = self.one("openbmb.voxcpm2")
        self.assertEqual(bundled["source"], "bundled")

        r = self.client.get("/api/plugins/example.tone/licence")
        self.assertEqual(r.status_code, 200)
        self.assertIn("This template has no model weights", r.json()["text"])  # to read; nothing to accept

        r = self.client.post("/api/plugins/example.tone/setup")
        self.assertEqual(r.status_code, 200)
        job = r.json()["job"]
        v = self.wait(job)
        self.assertEqual(v["state"], "done", v)
        self.assertEqual((v["frac"], v["stage"], v["error"]), (1.0, "ready", None))
        self.assertEqual(v["describe"]["plugin"], "example.tone@1.0.0")
        self.assertIn("answered as example.tone@1.0.0", v["said"]["en"])
        self.assertTrue(self.one("example.tone")["state"]["ready"])

        r = self.client.delete("/api/plugins/example.tone")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(self.env("example.tone").exists())
        self.assertFalse((Path(self.ws) / "work/plugins/example.tone").exists())
        self.assertEqual(self.client.get("/api/plugins/example.tone/licence").status_code, 404)

    def test_the_licence_sheet_says_what_hugging_face_wants_first(self):
        from tests.test_plugin_setup import RepoTerms, gated_plugin

        terms = RepoTerms("agree")
        app = FastAPI()
        plugins_api.mount(app, self.ws, run=self.stand.run, fetch=self.stand.fetch, budget=64, access=terms.access,
                          licence_fetch=terms.fetch)
        client = TestClient(app)
        self.assertEqual(self.cli("add", str(gated_plugin(self.elsewhere, repo_licence=True)))[0], 0)
        row = next(x for x in client.get("/api/plugins").json()["plugins"] if x["id"] == "example.tone")
        self.assertTrue(row["licence"]["has_text"])  # read from the repo: the sheet opens to show it
        self.assertTrue(row["state"]["weights"][0]["gated"])
        lic = client.get("/api/plugins/example.tone/licence").json()
        self.assertEqual((lic["text"], lic["hf"]["url"]), ("", "https://huggingface.co/example/tone-weights"))
        terms.said = "yes"  # agreed to on Hugging Face's page: the only agreement there is
        lic = client.get("/api/plugins/example.tone/licence").json()
        self.assertEqual((lic["text"], lic["hf"], lic["problem"]), ("THE REPO'S TERMS", None, None))
        terms.said = "agree"  # agreed on the page, then withdrawn: the set-up job says so before downloading
        v = self.wait_on(client, client.post("/api/plugins/example.tone/setup").json()["job"])
        self.assertEqual(v["state"], "failed")
        self.assertIn("agree to their terms first", v["error"])
        self.assertEqual(self.stand.fetched, [])

    def wait_on(self, client, job, timeout=30):
        t = time.time()
        while time.time() - t < timeout:
            v = client.get(f"/api/plugins/jobs/{job}").json()
            if v["state"] != "running":
                return v
            time.sleep(0.05)
        self.fail("the set-up job did not finish")

    def test_a_failing_set_up_says_why(self):
        self.add(lock="no-such-package==0.0.0\n")
        v = self.wait(self.client.post("/api/plugins/example.tone/setup").json()["job"])
        self.assertEqual(v["state"], "failed")
        self.assertTrue(v["error"].startswith("Making the environment of Tone (template) failed:"), v)
        self.assertFalse(self.env("example.tone").exists())

    def test_cancel_stops_the_job_and_leaves_nothing(self):
        self.add()
        go = threading.Event()
        made = threading.Event()

        def run(cmd, should_stop=None):
            self.stand.run(cmd, should_stop)
            made.set()
            go.wait(10)

        self.router.jobs.run = run
        job = self.client.post("/api/plugins/example.tone/setup").json()["job"]
        self.assertTrue(made.wait(10))
        self.assertEqual(self.client.post("/api/plugins/example.tone/setup").status_code, 409)  # one at a time
        self.assertEqual(self.client.delete("/api/plugins/example.tone").status_code, 409)
        r = self.client.post(f"/api/plugins/jobs/{job}/cancel")
        self.assertEqual(r.status_code, 200)
        go.set()
        v = self.wait(job)
        self.assertEqual(v["state"], "stopped")
        self.assertFalse(self.env("example.tone").exists())

    def test_refusals(self):
        self.assertEqual(self.client.get("/api/plugins/jobs/nope").status_code, 404)
        self.assertEqual(self.client.post("/api/plugins/jobs/nope/cancel").status_code, 404)
        self.assertEqual(self.client.post("/api/plugins/nobody.here/setup").status_code, 404)
        self.assertEqual(self.client.get("/api/plugins/..%2Fetc/licence").status_code, 404)
        self.assertEqual(self.client.delete("/api/plugins/nobody.here").status_code, 404)

    def test_removing_a_bundled_plugin_deletes_what_was_downloaded_and_keeps_it_listed(self):
        r = self.client.delete("/api/plugins/openbmb.voxcpm2")
        self.assertEqual((r.status_code, r.json()), (200, {"removed": "openbmb.voxcpm2", "deleted": [], "kept": "listed"}))
        self.assertIn("openbmb.voxcpm2", [x["id"] for x in self.client.get("/api/plugins").json()["plugins"]])

    def test_a_plugin_that_failed_to_load_is_listed_with_its_problem(self):
        bad = Path(self.ws) / "work/plugins/acme.broken"
        bad.mkdir(parents=True)
        (bad / "plugin.toml").write_text("[plugin\n")
        probs = self.client.get("/api/plugins").json()["problems"]
        self.assertEqual([x["id"] for x in probs], ["acme.broken"])
        self.assertIn("not valid TOML", probs[0]["problem"])

    def test_capabilities(self):
        self.add()
        self.add("examples/split-stub")
        caps = self.client.get("/api/capabilities").json()
        self.assertIn("speak", caps)
        sep = caps["separate"]
        self.assertEqual(sep["plugin"], "example.split-stub")
        self.assertEqual(sep["name"], "Split stub (example)")
        self.assertEqual(sep["licence"], {"commercial_use": "yes", "outputs": "unrestricted"})
        self.assertTrue(sep["auto"])
        self.assertIn("needs a 0.0 GB download", sep["reason"]["en"])
        for k in ("about", "memory_gb", "languages", "options"):
            self.assertIn(k, sep)
        # once set up, it counts as installed
        v = self.wait(self.client.post("/api/plugins/example.split-stub/setup").json()["job"])
        self.assertEqual(v["state"], "done", v)
        sep = self.client.get("/api/capabilities").json()["separate"]
        self.assertIn("already installed", sep["reason"]["en"])
        self.assertIn("64 GB", sep["reason"]["en"])
        # the plugin the separate step's setting names is the one a timeline's step uses, as a book's does
        from kakapo.services import steps

        steps.choose("separate", "example.split-stub")
        sep = self.client.get("/api/capabilities").json()["separate"]
        self.assertTrue(sep["reason"]["en"].startswith("Using Split stub (example), as chosen"), sep["reason"]["en"])


if __name__ == "__main__":
    unittest.main()
