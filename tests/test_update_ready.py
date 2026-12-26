"""A desktop restart must wait until Studio is idle."""

from fastapi.testclient import TestClient

from kakapo.studio import server
from tests.helpers import WorkspaceCase, speech_engine


class UpdateReadyTest(WorkspaceCase):
    def test_wait_for_the_worker(self):
        engine = speech_engine(self)
        self.addCleanup(engine.close)
        with TestClient(server.create_app(engine)) as client:
            route = "/api/desktop/update-ready"
            self.assertEqual(client.get(route).json(), {"ready": True})
            with engine.lock:
                self.assertEqual(client.get(route).json(), {"ready": False})
            self.assertEqual(client.get(route).json(), {"ready": True})
            self.assertEqual(client.post(route).status_code, 405)
