"""Shared dependencies for the routers."""

from __future__ import annotations

from fastapi import HTTPException, Request

from agent.engine.runs import Run, RunManager


def get_manager(request: Request) -> RunManager:
    """The app's single RunManager (created on startup, or lazily in tests)."""
    state = request.app.state
    if getattr(state, "manager", None) is None:
        state.manager = RunManager()
    return state.manager


def get_run(manager: RunManager, run_id: str) -> Run:
    try:
        return manager.get(run_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"No run {run_id}") from None
