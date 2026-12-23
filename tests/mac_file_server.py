"""Model-free server for the macOS launch, service and file publication integration test."""
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from kakapo.project.store import ProjectStore
from kakapo.studio.conversation import files


def main():
    home = Path(os.environ["APPTEST_DIR"])
    assert home.resolve() == Path.cwd() and sys.argv[1:3] == ["studio", "--port"]
    assert sys.argv[3] == os.environ["KAKAPO_PORT"]

    @asynccontextmanager
    async def lifespan(app):
        yield
        app.state.files.close()
        (home / "shutdown").touch()

    app = FastAPI(lifespan=lifespan)
    store = ProjectStore(home / "workspace")
    files.mount(app, store)

    @app.get("/api/info")
    def info():
        return dict(started=123, filesProof=app.state.files_proof)

    @app.get("/")
    def page():
        return HTMLResponse("<script>addEventListener('studio:openProject', e => window.receivedProject = e.detail.project)</script>")

    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[3]), log_level="warning")


if __name__ == "__main__":
    main()
