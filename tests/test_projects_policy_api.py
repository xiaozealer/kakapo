"""The licence routes of the projects API: the project's policy, the report and summary, rights on recordings, and the
check before export. FastAPI's test client in a temporary workspace; no models."""
import importlib.util
import json
import os
import unittest

from tests.helpers import WorkspaceCase
from tests.test_projects_api import wav_bytes

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
CLEAN = {"name": "VoxCPM2", "commercial_use": "yes", "outputs": "unrestricted", "hosted_service": "yes", "verified": True}
NONCOM = {"name": "Breeze TTS 2", "commercial_use": "no", "outputs": "non-commercial", "hosted_service": "no", "verified": False}


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class ProjectsPolicyApiTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from kakapo.studio import projects_api

        app = FastAPI()
        self.router = projects_api.make_router(self.ws)
        app.include_router(self.router)
        self.client = TestClient(app)
        self.store = self.router.store
        self.arts = self.store.artifacts

    def tearDown(self):
        self.client.close()
        super().tearDown()

    def ok(self, r, status=200):
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def err(self, r, status):
        self.assertEqual(r.status_code, status, r.text)
        detail = r.json()["detail"]
        self.assertIsInstance(detail, str)
        self.assertTrue(detail.endswith("."), detail)
        return r.json()

    def new(self, **kw):
        return self.ok(self.client.post("/api/projects", json={"name": "Ad read", **kw}))

    def put_made(self, plugin, licence, freq, inputs=()):
        path = os.path.join(self.ws, f"take-{freq}.wav")
        with open(path, "wb") as f:
            f.write(wav_bytes(0.5, freq=freq))
        return self.arts.put(path, origin="made", op="speak/1", plugin=plugin, licence=licence, inputs=list(inputs),
                             name=f"take {freq}.wav")

    def project_with(self, *takes, policy="commercial-safe"):
        """A project with one track and a clip per take; returns (project id, [clip ids])."""
        pid = self.new()["id"]
        self.ok(self.client.patch(f"/api/projects/{pid}", json={"policy": policy}))
        _, t = self.store.add_track(pid, "Speech")
        cids = []
        for i, k in enumerate(takes):
            _, c = self.store.add_clip(pid, t.id, [k], name=f"read {i + 1}", start_s=i * 1.0)
            cids.append(c.id)
        return pid, cids

    def exports(self):
        d = os.path.join(self.ws, "studio", "exports")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    # ---------------- policy
    def test_invalid_attestation_leaves_the_whole_project_unchanged(self):
        path = f"/api/projects/{self.new()['id']}"
        before = self.ok(self.client.get(path))
        self.err(self.client.patch(path, json={"name": "Changed", "policy": "hosted", "attest": [" "]}), 400)
        self.assertEqual(self.ok(self.client.get(path)), before)

    def test_policy_is_validated_and_saved(self):
        pid = self.new()["id"]
        self.assertEqual(self.ok(self.client.get(f"/api/projects/{pid}"))["policy"], "personal")
        self.assertEqual(self.ok(self.client.patch(f"/api/projects/{pid}", json={"policy": "hosted"}))["policy"], "hosted")
        self.err(self.client.patch(f"/api/projects/{pid}", json={"policy": "anything goes"}), 400)
        self.assertEqual(self.ok(self.client.get(f"/api/projects/{pid}"))["policy"], "hosted")
        p = self.ok(self.client.patch(f"/api/projects/{pid}", json={"name": "Renamed"}))
        self.assertEqual((p["name"], p["policy"]), ("Renamed", "hosted"))

    def test_attest_and_withdraw_through_patch(self):
        pid = self.new()["id"]
        p = self.ok(self.client.patch(f"/api/projects/{pid}", json={"attest": ["fishaudio.drama3"]}))
        self.assertEqual([a["condition"] for a in p["attested"]], ["fishaudio.drama3"])
        p = self.ok(self.client.patch(f"/api/projects/{pid}", json={"withdraw": ["fishaudio.drama3"]}))
        self.assertEqual(p["attested"], [])
        self.err(self.client.patch(f"/api/projects/{pid}", json={"attest": "fishaudio.drama3"}), 400)

    # ---------------- report and summary
    def test_licence_returns_the_report_and_the_summary(self):
        bad = self.put_made("breezeblue.breeze-tts2", NONCOM, 300)
        pid, (cid,) = self.project_with(bad)
        r = self.ok(self.client.get(f"/api/projects/{pid}/licence"))
        self.assertEqual(set(r), {"report", "summary"})
        self.assertFalse(r["report"]["ok"])
        (f,) = r["report"]["findings"]
        self.assertEqual((f["clip"], f["plugin"], f["model"], f["rule"]), (cid, "breezeblue.breeze-tts2", "Breeze TTS 2", "commercial-use-no"))
        self.assertEqual(r["summary"]["models"][0]["clips"], [cid])
        self.err(self.client.get("/api/projects/p-none00/licence"), 404)

    # ---------------- rights
    def test_rights_on_an_imported_recording(self):
        pid = self.new()["id"]
        self.ok(self.client.patch(f"/api/projects/{pid}", json={"policy": "commercial-safe"}))
        up = self.ok(self.client.post(f"/api/projects/{pid}/import", files={"file": ("voice.wav", wav_bytes(0.5))}))
        key = up["artifact"]["key"]
        rep = self.ok(self.client.get(f"/api/projects/{pid}/licence"))["report"]
        self.assertEqual([f["rule"] for f in rep["findings"]], ["rights-unknown"])
        self.assertEqual(rep["findings"][0]["next"][0], {"action": "rights", "artifact": key,
                                                          "en": "Say whose recording voice.wav is: yours, licensed, or used with consent.",
                                                          "zh": "说明 voice.wav 属于谁：你自己的、已获授权的，或经本人同意使用的。"})
        rec = self.ok(self.client.patch(f"/api/artifacts/{key}/rights", json={"basis": "mine", "note": "my own voice"}))
        self.assertEqual((rec["rights"]["basis"], rec["rights"]["note"]), ("mine", "my own voice"))
        self.assertEqual(self.ok(self.client.get(f"/api/artifacts/{key}"))["rights"]["basis"], "mine")
        self.assertTrue(self.ok(self.client.get(f"/api/projects/{pid}/licence"))["report"]["ok"])
        self.err(self.client.patch(f"/api/artifacts/{key}/rights", json={"basis": "probably fine"}), 400)
        self.err(self.client.patch(f"/api/artifacts/{'0' * 64}/rights", json={"basis": "mine"}), 404)
        made = self.put_made("openbmb.voxcpm2", CLEAN, 500, inputs=[key])
        self.err(self.client.patch(f"/api/artifacts/{made}/rights", json={"basis": "mine"}), 400)

    def test_a_books_narration_has_no_rights_to_state(self):
        path = os.path.join(self.ws, "line.wav")
        with open(path, "wb") as f:
            f.write(wav_bytes(0.5, freq=330))
        key = self.arts.put(path, origin="legacy", plugin="Drama3-mlx-4bit", name="0001 line.wav")  # as book_bridge keeps it
        self.err(self.client.patch(f"/api/artifacts/{key}/rights", json={"basis": "mine"}), 400)
        self.assertNotIn("rights", self.ok(self.client.get(f"/api/artifacts/{key}")))

    # ---------------- export
    def test_commercial_safe_refuses_a_non_commercial_clip_and_exports_once_it_is_replaced(self):
        good = self.put_made("openbmb.voxcpm2", CLEAN, 440)
        bad = self.put_made("breezeblue.breeze-tts2", NONCOM, 300)
        pid, (c1, c2) = self.project_with(good, bad)
        r = self.client.post(f"/api/projects/{pid}/export", json={"format": "wav"})
        body = self.err(r, 409)
        self.assertEqual(body["detail"], "This project cannot be exported under the commercial-safe setting: clip read 2 "
                                         "(made by Breeze TTS 2) may not be used that way.")
        (f,) = body["findings"]
        self.assertEqual((f["clip"], f["clip_name"], f["take"], f["plugin"], f["model"]), (c2, "read 2", bad, "breezeblue.breeze-tts2", "Breeze TTS 2"))
        self.assertEqual([n["action"] for n in f["next"]], ["remake", "policy"])
        self.assertEqual(self.exports(), [])  # nothing written

        remade = self.put_made("openbmb.voxcpm2", CLEAN, 550)
        self.store.add_take(pid, c2, remade)
        out = self.ok(self.client.post(f"/api/projects/{pid}/export", json={"format": "wav"}))
        self.assertTrue(out["path"].startswith("studio/exports/") and out["path"].endswith(".wav"))
        self.assertEqual(out["licence_path"], out["path"] + ".licence.json")
        side = os.path.join(self.ws, out["licence_path"])
        with open(side, encoding="utf-8") as fh:
            written = json.load(fh)
        self.assertEqual(written, out["licence"])
        self.assertEqual(written["file"], os.path.basename(out["path"]))
        self.assertEqual(written["policy"], "commercial-safe")
        self.assertEqual([m["plugin"] for m in written["models"]], ["openbmb.voxcpm2"])
        self.assertEqual(sorted(written["models"][0]["clips"]), sorted([c1, c2]))
        self.assertEqual(written["uses"]["commercial-safe"]["ok"], True)
        self.assertIn("not legal advice", written["note"]["en"])

    def test_a_clip_cloned_from_a_designed_voice_is_refused(self):
        designed = self.put_made("breezeblue.breeze-tts2", NONCOM, 300)
        spoken = self.put_made("openbmb.voxcpm2", CLEAN, 440, inputs=[designed])
        pid, (cid,) = self.project_with(spoken, policy="hosted")
        body = self.err(self.client.post(f"/api/projects/{pid}/export", json={"format": "wav"}), 409)
        (f,) = body["findings"]
        self.assertEqual((f["clip"], f["artifact"], f["via"], f["model"]), (cid, designed, "input", "Breeze TTS 2"))

    def test_personal_exports_as_before_with_the_summary_added(self):
        bad = self.put_made("breezeblue.breeze-tts2", NONCOM, 300)
        pid, _ = self.project_with(bad, policy="personal")
        out = self.ok(self.client.post(f"/api/projects/{pid}/export", json={"format": "wav"}))
        self.assertTrue({"url", "path", "duration_s"} <= set(out))
        self.assertTrue(out["url"].startswith("/audio?path=studio/exports/"))
        self.assertEqual(out["licence"]["uses"]["personal"]["ok"], True)
        self.assertEqual(out["licence"]["uses"]["commercial-safe"]["ok"], False)
        self.assertEqual(sorted(self.exports()), sorted([os.path.basename(out["path"]), os.path.basename(out["licence_path"])]))


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class ClipPayloadTest(WorkspaceCase):
    def test_a_clips_payload_is_changed_key_by_key(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from kakapo.studio import projects_api

        app = FastAPI()
        router = projects_api.make_router(self.ws)
        app.include_router(router)
        with TestClient(app) as client:
            pid = client.post("/api/projects", json={"name": "P"}).json()["id"]
            tid = client.post(f"/api/projects/{pid}/tracks", json={"name": "T", "kind": "dialogue"}).json()["id"]
            _, clip = router.store.add_clip(pid, tid, [], name="c", kind="speech", payload={"text": "old", "lang": "en"}, status="pending")
            r = client.patch(f"/api/projects/{pid}/clips/{clip.id}", json={"payload": {"text": "new"}})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["payload"], {"text": "new", "lang": "en"})
            self.assertEqual(client.patch(f"/api/projects/{pid}/clips/{clip.id}", json={"payload": "x"}).status_code, 400)
