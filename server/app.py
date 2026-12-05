"""FastAPI application: the agent's HTTP API plus the built React UI.

Run it with uvicorn from the repository root:

    uvicorn server.app:app --host 127.0.0.1 --port 8765

For development, reload on code changes but not on the agent's own working
copies under .agent_store:

    uvicorn server.app:app --port 8765 --reload --reload-dir agent --reload-dir server

(A reload restarts the process, which interrupts any run in progress.)

The API lives under /api (interactive docs at /docs). The server is meant for
localhost only and refuses state-changing requests from other web origins,
because a run executes code on this machine.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

try:  # optional .env support
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from agent.config import REPO_ROOT, get_settings
from agent.engine.runs import RunManager
from server.routers import fs, health, runs

logger = logging.getLogger("server")

DEV_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]"}
FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    if getattr(app.state, "manager", None) is None:  # tests may inject their own
        app.state.manager = RunManager()
    settings = get_settings()
    logger.info("Agent ready: model=%s ollama=%s data=%s", settings.model, settings.ollama_host, settings.data_dir)
    yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="AI Software Engineer Agent",
        version="2.0.0",
        description="Plan, edit, run and verify code with a local Ollama model; approve every diff.",
        lifespan=lifespan,
    )
    app.add_middleware(CORSMiddleware, allow_origins=DEV_ORIGINS, allow_methods=["*"], allow_headers=["*"])

    @app.middleware("http")
    async def same_origin_only(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            if origin and origin.split("://", 1)[-1].rsplit(":", 1)[0] not in LOCAL_HOSTS:
                return JSONResponse({"detail": "Cross-origin requests are not allowed."}, status_code=403)
        return await call_next(request)

    for router in (health.router, runs.router, fs.router):
        app.include_router(router, prefix="/api")

    _mount_frontend(app)
    return app


def _mount_frontend(app: FastAPI) -> None:
    """Serve the built React app (frontend/dist) at /, with client-side routing."""
    if not (FRONTEND_DIST / "index.html").is_file():

        @app.get("/", include_in_schema=False)
        def no_frontend() -> JSONResponse:
            return JSONResponse(
                {"detail": "The web UI is not built. Run: cd frontend && npm install && npm run build. API docs: /docs"},
                status_code=503,
            )

        return

    if (FRONTEND_DIST / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str) -> FileResponse:
        if full_path.startswith("api/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        candidate = (FRONTEND_DIST / full_path).resolve()
        if full_path and candidate.is_file() and candidate.is_relative_to(FRONTEND_DIST):
            return FileResponse(candidate)
        return FileResponse(FRONTEND_DIST / "index.html")


app = create_app()
