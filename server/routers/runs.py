from __future__ import annotations

import json
from typing import Iterator

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import StreamingResponse

from agent.engine.runs import ACTIVE, RunManager
from server.deps import get_manager, get_run
from server.schemas import Change, Decision, RunDetail, RunMeta, StartRun

router = APIRouter(prefix="/runs", tags=["runs"])


@router.get("", response_model=list[RunMeta])
def list_runs(manager: RunManager = Depends(get_manager)) -> list[dict]:
    return manager.list()


@router.post("", response_model=RunMeta, status_code=201)
def start_run(body: StartRun, manager: RunManager = Depends(get_manager)) -> dict:
    """Start a run in the background. Follow it with GET /runs/{id}/events."""
    try:
        return manager.start(**body.model_dump()).meta()
    except (ValueError, RuntimeError) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.get("/{run_id}", response_model=RunDetail)
def get_run_detail(run_id: str, manager: RunManager = Depends(get_manager)) -> dict:
    run = get_run(manager, run_id)
    return {**run.meta(), "events": run.events}


@router.get("/{run_id}/events")
def stream_events(run_id: str, after: int = 0, manager: RunManager = Depends(get_manager)) -> StreamingResponse:
    """Server-Sent Events: every event after index `after`, then live ones until the run ends."""
    run = get_run(manager, run_id)

    def generate() -> Iterator[str]:
        seen, idle = max(0, after), 0
        while True:
            events = manager.wait_for_events(run_id, seen, timeout=10.0)
            for event in events:
                yield f"id: {event['seq']}\nevent: run\ndata: {json.dumps(event, default=str)}\n\n"
            seen += len(events)
            if events:
                idle = 0
            else:
                idle += 1
                yield ": keep-alive\n\n"
            if run.status not in ACTIVE and seen >= len(run.events):
                yield "event: end\ndata: {}\n\n"
                return
            if idle > 360:  # an hour with no events; the browser reconnects by itself
                return

    return StreamingResponse(
        generate(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


@router.get("/{run_id}/changes", response_model=list[Change])
def run_changes(run_id: str, manager: RunManager = Depends(get_manager)) -> list[dict]:
    """Per-file diff between the run's working copy and your project."""
    get_run(manager, run_id)
    return manager.changes(run_id)


@router.post("/{run_id}/decision", response_model=RunMeta)
def decide(run_id: str, body: Decision, manager: RunManager = Depends(get_manager)) -> dict:
    """Approve (all or some files) or reject a run that is waiting for review."""
    get_run(manager, run_id)
    try:
        return manager.decide(run_id, body.approved, body.files).meta()
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.post("/{run_id}/cancel", response_model=RunMeta)
def cancel(run_id: str, manager: RunManager = Depends(get_manager)) -> dict:
    get_run(manager, run_id)
    return manager.cancel(run_id).meta()


@router.delete("/{run_id}", status_code=204)
def delete(run_id: str, manager: RunManager = Depends(get_manager)) -> Response:
    get_run(manager, run_id)
    try:
        manager.delete(run_id)
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return Response(status_code=204)
