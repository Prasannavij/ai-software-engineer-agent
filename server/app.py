"""HTTP API for the React UI.

Start with ``python main.py serve`` (or ``uvicorn server.app:app``). The server
binds to 127.0.0.1 and refuses state-changing requests from other web origins,
because a run can execute code on this machine.
"""

from __future__ import annotations

import json
import os
import string
from pathlib import Path
from typing import Iterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # optional
    pass

from agent.config import REPO_ROOT, get_settings
from agent.engine.runs import ACTIVE, RunManager
from agent.engine.workspace import IGNORED_DIRS
from agent.llm_gateway import LLMGateway, LLMGatewayError

app = FastAPI(title="AI Software Engineer Agent", version="2.0")
DEV_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]
app.add_middleware(CORSMiddleware, allow_origins=DEV_ORIGINS, allow_methods=["*"], allow_headers=["*"])

_manager: RunManager | None = None


def manager() -> RunManager:
    global _manager
    if _manager is None:
        _manager = RunManager()
    return _manager


@app.middleware("http")
async def same_origin_only(request: Request, call_next):
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        if origin:
            host = origin.split("://", 1)[-1].split(":", 1)[0]
            if host not in {"localhost", "127.0.0.1", "[::1]"}:
                return JSONResponse({"detail": "Cross-origin requests are not allowed."}, status_code=403)
    return await call_next(request)


# ----------------------------------------------------------------------- models
class StartRun(BaseModel):
    mode: str = Field(pattern="^(create|modify|run|ask)$")
    instruction: str = Field(min_length=1, max_length=20_000)
    workspace: str = Field(min_length=1)
    project_name: str = ""
    model: str = ""
    max_fix_rounds: int = Field(default=4, ge=0, le=10)


class Decision(BaseModel):
    approved: bool
    files: list[str] | None = None


def _not_found(run_id: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"No run {run_id}")


# ------------------------------------------------------------------------- API
@app.get("/api/health")
def health() -> dict:
    settings = get_settings()
    try:
        models = LLMGateway().list_models()
        ollama = {"ok": True, "models": models}
    except LLMGatewayError as error:
        ollama = {"ok": False, "error": str(error), "models": []}
    chat_models = [m for m in ollama["models"] if not any(k in m for k in ("embed", "minilm", "bge-"))]
    return {
        "ollama": ollama,
        "chat_models": chat_models,
        "default_model": settings.model,
        "model_available": any(m == settings.model or m.split(":")[0] == settings.model for m in ollama["models"]),
        "embed_model": settings.embed_model,
        "home": str(Path.home()),
    }


@app.get("/api/runs")
def list_runs() -> list[dict]:
    return manager().list()


@app.post("/api/runs", status_code=201)
def start_run(body: StartRun) -> dict:
    try:
        run = manager().start(**body.model_dump())
    except (ValueError, RuntimeError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return run.meta()


@app.get("/api/runs/{run_id}")
def get_run(run_id: str) -> dict:
    try:
        run = manager().get(run_id)
    except KeyError:
        raise _not_found(run_id)
    return {**run.meta(), "events": run.events}


@app.get("/api/runs/{run_id}/events")
def stream_events(run_id: str, after: int = 0) -> StreamingResponse:
    try:
        run = manager().get(run_id)
    except KeyError:
        raise _not_found(run_id)

    def generate() -> Iterator[str]:
        seen = max(0, after)
        idle = 0
        while True:
            events = manager().wait_for_events(run_id, seen, timeout=10.0)
            for event in events:
                yield f"id: {event['seq']}\nevent: run\ndata: {json.dumps(event, default=str)}\n\n"
            seen += len(events)
            if not events:
                yield ": keep-alive\n\n"
                idle += 1
            if run.status not in ACTIVE and seen >= len(run.events):
                yield "event: end\ndata: {}\n\n"
                return
            if run.status == "waiting_approval" and seen >= len(run.events) and idle > 360:
                return  # an hour without news; the client reconnects

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/runs/{run_id}/changes")
def run_changes(run_id: str) -> list[dict]:
    try:
        return manager().changes(run_id)
    except KeyError:
        raise _not_found(run_id)


@app.post("/api/runs/{run_id}/decision")
def decide(run_id: str, body: Decision) -> dict:
    try:
        return manager().decide(run_id, body.approved, body.files).meta()
    except KeyError:
        raise _not_found(run_id)
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@app.post("/api/runs/{run_id}/cancel")
def cancel(run_id: str) -> dict:
    try:
        return manager().cancel(run_id).meta()
    except KeyError:
        raise _not_found(run_id)


@app.delete("/api/runs/{run_id}", status_code=204)
def delete(run_id: str) -> None:
    try:
        manager().delete(run_id)
    except KeyError:
        raise _not_found(run_id)
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


# ------------------------------------------------------------------ filesystem
@app.get("/api/fs/list")
def fs_list(path: str = "") -> dict:
    """Browse folders so the UI can pick a workspace. Local use only."""
    if not path:
        if os.name == "nt":
            drives = [f"{letter}:\\" for letter in string.ascii_uppercase if Path(f"{letter}:\\").exists()]
            return {"path": "", "parent": None, "entries": [{"name": d, "path": d, "dir": True} for d in drives]}
        path = "/"
    folder = Path(path).expanduser().resolve()
    if not folder.is_dir():
        raise HTTPException(status_code=404, detail=f"Not a folder: {folder}")
    entries = []
    try:
        for child in sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if child.name.startswith(".") or child.name in IGNORED_DIRS:
                continue
            try:
                is_dir = child.is_dir()
            except OSError:
                continue
            entries.append({"name": child.name, "path": str(child), "dir": is_dir})
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    parent = str(folder.parent) if folder.parent != folder else ""
    return {"path": str(folder), "parent": parent, "entries": entries[:500]}


@app.get("/api/fs/read")
def fs_read(path: str) -> dict:
    target = Path(path).expanduser().resolve()
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    if target.stat().st_size > 400_000:
        raise HTTPException(status_code=413, detail="File is too large to show")
    try:
        return {"path": str(target), "content": target.read_text(encoding="utf-8")}
    except UnicodeDecodeError:
        raise HTTPException(status_code=415, detail="Not a UTF-8 text file")


# ------------------------------------------------------------------- frontend
WEB_DIST = REPO_ROOT / "web" / "dist"
if (WEB_DIST / "index.html").is_file():
    app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str) -> FileResponse:
        candidate = (WEB_DIST / full_path).resolve()
        if full_path and candidate.is_file() and candidate.is_relative_to(WEB_DIST):
            return FileResponse(candidate)
        return FileResponse(WEB_DIST / "index.html")
else:

    @app.get("/", include_in_schema=False)
    def no_frontend() -> JSONResponse:
        return JSONResponse(
            {"detail": "The web UI is not built. Run: cd web && npm install && npm run build"}, status_code=503
        )
