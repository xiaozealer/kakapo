"""What a stranger running the studio at home is protected from: a web page in their browser, a request passed on from
another computer, a .vsproj archive someone sent them, a file name they did not choose."""
import hashlib
import importlib.util
import io
import json
import os
import shutil
import unittest
import zipfile
from unittest import mock

import numpy as np
import soundfile as sf

from tests.helpers import WorkspaceCase, clip, speech_engine

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
OWN = "http://127.0.0.1:8770"


def wav_bytes(secs=0.2, freq=440.0, sr=22050):
    t = np.arange(int(secs * sr)) / sr
    buf = io.BytesIO()
    sf.write(buf, (0.2 * np.sin(2 * np.pi * freq * t)).astype(np.float32), sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


class StudioCase(WorkspaceCase):
    def make_app(self, key=None):
        from kakapo.studio import server

        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")]})
        engine = speech_engine(self)
        self.addCleanup(engine.close)
        no_llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        no_llm.start()
        self.addCleanup(no_llm.stop)
        return server.create_app(engine, line_checker=None, key=key)

    def client(self, app, base=OWN, peer="127.0.0.1"):
        from fastapi.testclient import TestClient

        c = TestClient(app, base_url=base, client=(peer, 50000))
        self.addCleanup(c.close)
        return c


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class PassedOnRequestsTest(StudioCase):
    """uvicorn believes X-Forwarded-For from 127.0.0.1 by default, and a page whose name was pointed at 127.0.0.1 (DNS
    rebinding) is its own origin, so it may send that header: the studio then took it for another computer, skipped the
    name check, and (with no phone key, the default) answered it in full: adding a plugin and setting it up runs code."""

    def rebinding_page(self, app):
        from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

        return self.client(ProxyHeadersMiddleware(app, trusted_hosts="127.0.0.1"), base="http://evil.example:8770")

    def test_a_rebound_page_that_claims_to_be_passed_on(self):
        c = self.rebinding_page(self.make_app())
        own = {"origin": "http://evil.example:8770", "x-forwarded-for": "203.0.113.9"}
        r = c.post("/api/projects", json={"name": "x"}, headers=own)
        self.assertEqual(r.status_code, 403, r.text)
        r = c.post("/api/plugins/add", files=[("files", ("plugin.toml", b"x", "application/octet-stream"))],
                   data={"paths": ["p/plugin.toml"]}, headers=own)
        self.assertEqual(r.status_code, 403, r.text)
        self.assertEqual(c.get("/api/projects", headers=own).status_code, 403)

    def test_passed_on_requests_need_the_phone_key(self):
        app = self.make_app(key="k3y")
        here = self.client(app)
        for h in ({"x-forwarded-for": "203.0.113.9"}, {"forwarded": "for=203.0.113.9"}, {"x-real-ip": "203.0.113.9"}):
            self.assertEqual(here.get("/api/projects", headers=h).status_code, 401, h)
            self.assertEqual(here.get("/api/projects", headers={**h, "x-kakapo-key": "k3y"}).status_code, 200, h)
        # a forwarder that keeps its own name (tailscale serve): the key is what lets it in, not the name
        far = self.client(app, base="https://mac.tailnet.ts.net")
        self.assertEqual(far.get("/api/projects", headers={"x-forwarded-for": "100.64.0.2", "x-kakapo-key": "k3y"}).status_code, 200)
        # and without a key anywhere, nothing passed on is answered
        bare = self.client(self.make_app())
        self.assertEqual(bare.get("/api/projects", headers={"x-forwarded-for": "203.0.113.9"}).status_code, 403)
        self.assertEqual(bare.get("/api/projects").status_code, 200)  # this computer as always

    def test_the_studio_does_not_take_a_peer_address_from_a_header(self):
        from kakapo.studio import server

        self.assertIs(server.listen("127.0.0.1", None)["proxy_headers"], False)
        self.assertEqual(server.listen("127.0.0.1", None)["host"], "127.0.0.1")
        self.assertEqual(server.listen("127.0.0.1", "k3y")["host"], "0.0.0.0")  # the iPhone app on this Wi-Fi

    def test_the_network_is_never_answered_without_a_key(self):
        from kakapo.studio import server

        for host in ("0.0.0.0", "::", "192.168.1.20"):
            with self.assertRaises(SystemExit) as ex:
                server.listen(host, None)
            self.assertIn("phone key", str(ex.exception))
            self.assertEqual(server.listen(host, "k3y")["host"], host)
        for host in ("localhost", "::1"):
            self.assertEqual(server.listen(host, None)["host"], host)


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class AudioRouteTest(StudioCase):
    def test_only_media_inside_the_workspace(self):
        c = self.client(self.make_app())
        os.makedirs(os.path.join(self.ws, "work"), exist_ok=True)
        self.write_json("work/remote.json", {"plugins": {"generic.http-speech": {"base_url": "https://speech.example/v1", "key_env": "K"}}})
        os.makedirs(os.path.join(self.ws, "studio/custom"), exist_ok=True)
        with open(os.path.join(self.ws, "studio/custom/phone_key"), "w") as f:
            f.write("not-a-real-key")
        for rel in ("work/remote.json", "studio/custom/phone_key", "clone/bank/bank.json"):
            self.assertEqual(c.get("/audio", params={"path": rel}).status_code, 404, rel)
        with open(os.path.join(self.ws, "line.wav"), "wb") as f:
            f.write(wav_bytes())
        self.assertEqual(c.get("/audio", params={"path": "line.wav"}).status_code, 200)

    def test_not_a_folder_beside_it_whose_name_starts_the_same(self):
        c = self.client(self.make_app())
        beside = self.ws + "-old"
        os.makedirs(beside)
        self.addCleanup(shutil.rmtree, beside, True)
        with open(os.path.join(beside, "private.wav"), "wb") as f:
            f.write(wav_bytes())
        rel = os.path.join("..", os.path.basename(beside), "private.wav")
        self.assertEqual(c.get("/audio", params={"path": rel}).status_code, 404)
        r = c.post("/api/export", json={"paths": [rel]})
        self.assertEqual(r.status_code, 400, r.text)


class PluginAddCommandTest(WorkspaceCase):
    def test_adding_a_plugin_says_it_runs_its_own_code(self):
        from tests.test_plugin_setup import HAVE_TOML, SDK, SetupCase, copy_plugin

        if not HAVE_TOML:
            self.skipTest("needs tomllib (Python 3.11+) or tomli")
        case = SetupCase()
        case.setUp()
        self.addCleanup(case.tearDown)
        code, out, err = case.cli("add", str(copy_plugin(SDK / "template", case.elsewhere)))
        self.assertEqual(code, 0, err)
        self.assertIn("runs it on this computer, with your permissions. Add only plugins you trust.", out)


class ChapterLinesTest(WorkspaceCase):
    def test_a_lines_audio_named_outside_the_workspace_is_not_kept(self):
        """Saved lines name their audio; the chapter's export reads those files into its MP3 (ffmpeg, -safe 0)."""
        from kakapo import books

        shelf = books.Shelf(self.ws)
        src = os.path.join(self.ws, "b.txt")
        with open(src, "w", encoding="utf-8") as f:
            f.write("第一章\n\n他说：你好。\n")
        bid = shelf.add(src, "b.txt")["id"]
        n = shelf.get(bid)["chapters"][0]["n"]
        elsewhere = os.path.join(os.path.dirname(self.ws), os.path.basename(self.ws) + "-private.wav")
        with open(elsewhere, "wb") as f:
            f.write(wav_bytes())
        self.addCleanup(os.remove, elsewhere)
        inside = os.path.join(self.ws, "studio/cache/line.wav")
        os.makedirs(os.path.dirname(inside))
        with open(inside, "wb") as f:
            f.write(wav_bytes())
        lines = [{"text": "你好。", "key": "k1", "res": {"path": elsewhere}},
                 {"text": "你好。", "key": "k2", "res": {"path": os.path.relpath(elsewhere, self.ws)}},
                 {"text": "你好。", "key": "k3", "res": {"path": "studio/cache/line.wav"}}]
        shelf.save_lines(bid, n, lines)
        got, _ = shelf.view(bid, n)
        self.assertEqual([x["res"] and x["res"]["path"] for x in got], [None, None, "studio/cache/line.wav"])


class ReceivedArchiveTest(WorkspaceCase):
    """A .vsproj someone sent: its records say what made each take, and nothing here can check it."""

    def setUp(self):
        super().setUp()
        from kakapo.project.artifacts import ArtifactStore
        from kakapo.project.store import ProjectStore

        self.art = ArtifactStore(self.ws)
        self.store = ProjectStore(self.ws, self.art)

    def receive(self, rec_extra, policy="commercial-safe"):
        from kakapo.project import archive

        wav = wav_bytes()
        k = hashlib.sha256(wav).hexdigest()
        project = {"schema": 1, "id": "p-aaaa", "name": "Sent", "policy": policy, "tracks": [{"id": "t1", "clips": ["c1"]}],
                   "clips": {"c1": {"id": "c1", "track": "t1", "takes": [k]}}}
        rec = {"key": k, "ext": "wav", "inputs": [], **rec_extra}
        path = os.path.join(self.ws, "sent.vsproj")
        with zipfile.ZipFile(path, "w") as z:
            for n, data in (("archive.json", {"format": 1}), ("project.json", project), (f"artifacts/{k[:2]}/{k}.wav", wav),
                            (f"artifacts/{k[:2]}/{k}.json", rec)):
                z.writestr(n, data if isinstance(data, bytes) else json.dumps(data))
        return self.store.load(archive.read(path, self.store, self.art)), k

    def permissive(self):
        from kakapo.runtime.manifest import Licence

        class M:
            id, name, catalogue = "acme.free", "Acme Free", {}
            licence = Licence(weights="Apache-2.0", commercial_use="yes", outputs="unrestricted", verified=True,
                              hosted_service="yes", conditions=())
        return [M()]

    def test_a_record_with_an_origin_no_one_knows(self):
        from kakapo.runtime import policy

        p, k = self.receive({"origin": "trust-me"})
        self.assertEqual(self.art.record(k)["origin"], "imported")
        self.assertFalse(policy.check_project(p, self.art)["ok"])

    def test_a_take_said_to_be_made_without_a_model_or_inputs(self):
        from kakapo.runtime import policy

        p, _ = self.receive({"origin": "made"})
        report = policy.check_project(p, self.art)
        self.assertFalse(report["ok"])
        self.assertEqual(report["findings"][0]["rule"], "rights-unknown")

    def test_a_take_said_to_be_made_by_a_model_whose_licence_allows_it(self):
        from kakapo.runtime import policy

        p, k = self.receive({"origin": "made", "plugin": "acme.free@1.0.0"})
        report = policy.check_project(p, self.art, plugins=self.permissive())
        self.assertFalse(report["ok"])  # the name of the model is the sender's word; whose audio it is, the receiver says
        self.assertEqual(report["findings"][0]["rule"], "rights-unknown")
        policy.set_rights(self.art, k, "licensed", "sent by a colleague who made it")
        self.assertTrue(policy.check_project(p, self.art, plugins=self.permissive())["ok"])
        self.assertTrue(policy.check_project(p, self.art, policy="personal")["ok"])

    def test_a_named_model_whose_licence_forbids_it_still_counts(self):
        from kakapo.runtime import policy

        p, k = self.receive({"origin": "made", "plugin": "acme.nc", "licence": {"commercial_use": "no", "outputs": "non-commercial"}})
        policy.set_rights(self.art, k, "mine")
        report = policy.check_project(p, self.art)
        self.assertFalse(report["ok"])
        self.assertEqual(report["findings"][0]["rule"], "commercial-use-no")

    def test_a_take_from_this_computer_is_trusted_as_before(self):
        from kakapo.runtime import policy

        k = self.art.put_bytes(wav_bytes(freq=500), "wav", origin="made", plugin="acme.free@1.0.0")
        p = self.store.create("Mine")
        p.policy = "commercial-safe"
        self.store.save(p)
        t = self.store.add_track(p.id, "Speech")[1].id
        self.store.add_clip(p.id, t, [k], name="line")
        self.assertTrue(policy.check_project(self.store.load(p.id), self.art, plugins=self.permissive())["ok"])

    def test_an_archive_cannot_answer_for_a_request_made_here(self):
        """A record's request_key would put the sender's audio in this studio's cache as what a model makes for that
        request: the next time this computer asked for it, the forged audio would come back as the model's."""
        rk = "a" * 64
        _, k = self.receive({"origin": "made", "plugin": "acme.free@1.0.0", "request_key": rk})
        self.assertEqual(self.art.lookup(rk), [])
        self.assertIsNone(self.art.record(k).get("request_key"))
        self.assertNotIn(rk, self.art.rebuild_index())


if __name__ == "__main__":
    unittest.main()
