"""No other website's page may drive the studio through this computer's browser (server.foreign_request)."""
import importlib.util
import os
import unittest
from unittest import mock

from tests.helpers import WorkspaceCase, clip, speech_engine

HAVE_WEB = bool(importlib.util.find_spec("fastapi") and importlib.util.find_spec("httpx"))
OWN = "http://127.0.0.1:8770"


class HostNameTest(unittest.TestCase):
    def test_the_name_without_its_port(self):
        from kakapo.studio.server import host_name

        for host, name in (("127.0.0.1:8770", "127.0.0.1"), ("localhost", "localhost"), ("LocalHost:80", "localhost"),
                           ("[::1]:8770", "::1"), ("evil.example:8770", "evil.example"), ("", "")):
            self.assertEqual(host_name(host), name)


@unittest.skipUnless(HAVE_WEB, "needs fastapi and httpx")
class OwnPageOnlyTest(WorkspaceCase):
    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient

        from kakapo.studio import server

        self.write_json("clone/bank/bank.json", {"NARRATOR": [clip("n1")]})
        self.engine = speech_engine(self)
        self.addCleanup(self.engine.close)
        no_llm = mock.patch.multiple(server.llm, ready=lambda: False, ensure=mock.Mock(side_effect=RuntimeError("no LLM")), unload=mock.Mock())
        no_llm.start()
        self.addCleanup(no_llm.stop)
        self.app = server.create_app(self.engine, line_checker=None, key="k3y")
        self.TestClient = TestClient

    def here(self, base=OWN):
        c = self.TestClient(self.app, base_url=base, client=("127.0.0.1", 50000))
        self.addCleanup(c.close)
        return c

    def test_this_computer_under_its_own_names(self):
        for base in (OWN, "http://localhost:8770", "http://[::1]:8770", "http://studio.localhost:8770"):
            self.assertEqual(self.here(base).get("/api/projects").status_code, 200, base)

    def test_a_page_whose_name_was_pointed_at_this_computer(self):
        r = self.here("http://evil.example:8770").get("/api/projects")
        self.assertEqual((r.status_code, r.json()["detail"]), (403, "this studio answers this computer only as 127.0.0.1 or localhost"))
        with mock.patch.dict(os.environ, {"KAKAPO_HOSTS": "studio.example, other.example"}):
            self.assertEqual(self.here("http://studio.example").get("/api/projects").status_code, 200)

    def test_a_change_asked_by_another_sites_page(self):
        c = self.here()
        made = lambda **headers: c.post("/api/projects", content=b'{"name": "x"}', headers={"content-type": "text/plain", **headers})  # noqa: E731
        for headers in ({"origin": "http://evil.example"}, {"origin": "null"}, {"origin": "http://127.0.0.1:9999"},
                        {"origin": "http://localhost:8770"}, {"sec-fetch-site": "cross-site"}):
            r = made(**headers)
            self.assertEqual((r.status_code, r.json()["detail"]), (403, "this studio takes changes only from its own page"), headers)
        self.assertEqual(c.get("/api/projects").json(), [])  # nothing was made
        self.assertEqual(c.get("/api/projects", headers={"origin": "http://evil.example"}).status_code, 200)  # reading changes nothing
        self.assertEqual(made(origin=OWN).status_code, 200)  # the studio's own page
        self.assertEqual(made().status_code, 200)  # a script or the app: no Origin
        self.assertEqual(len(c.get("/api/projects").json()), 2)

    def test_another_sites_page_cannot_add_a_plugin(self):
        c = self.here()
        files = [("files", ("plugin.toml", b"x", "application/octet-stream"))]
        for headers in ({"origin": "http://evil.example"}, {"sec-fetch-site": "cross-site"}):
            r = c.post("/api/plugins/add", files=files, data={"paths": ["p/plugin.toml"]}, headers=headers)
            self.assertEqual((r.status_code, r.json()["detail"]), (403, "this studio takes changes only from its own page"), headers)
            r = c.post(f"/api/plugins/add/{'0' * 32}/confirm", headers=headers)
            self.assertEqual(r.status_code, 403, headers)
        self.assertFalse(os.path.exists(os.path.join(self.ws, "work/tmp/plugin_uploads")), "nothing was staged")
        r = c.post("/api/plugins/add", files=files, data={"paths": ["p/plugin.toml"]}, headers={"origin": OWN})
        self.assertEqual(r.status_code, 200, r.text)  # its own page is checked as usual (a bad manifest: not staged)
        self.assertFalse(r.json()["ok"])

    def test_the_phone_still_needs_its_key_and_sends_no_origin(self):
        far = self.TestClient(self.app, base_url="http://192.168.1.20:8770", client=("192.168.1.31", 50000))
        self.addCleanup(far.close)
        self.assertEqual(far.get("/api/projects").status_code, 401)
        self.assertEqual(far.post("/api/projects", json={"name": "from the phone"}, headers={"x-kakapo-key": "k3y"}).status_code, 200)
        r = far.post("/api/projects", json={"name": "x"}, headers={"x-kakapo-key": "k3y", "origin": "http://evil.example"})
        self.assertEqual(r.status_code, 403)


if __name__ == "__main__":
    unittest.main()
