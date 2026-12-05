"""Request and response models for the HTTP API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Mode = Literal["create", "modify", "run", "ask"]


class StartRun(BaseModel):
    mode: Mode
    instruction: str = Field(min_length=1, max_length=20_000)
    workspace: str = Field(min_length=1, description="Project folder; for create, the parent folder")
    project_name: str = Field(default="", description="New folder name (create mode only)")
    model: str = Field(default="", description="Ollama model; empty means the configured default")
    max_fix_rounds: int = Field(default=4, ge=0, le=10)


class Decision(BaseModel):
    approved: bool
    files: list[str] | None = Field(default=None, description="Files to apply; null means all")


class RunMeta(BaseModel):
    id: str
    mode: str
    instruction: str
    target: str
    model: str
    created: float
    status: str
    summary: str
    event_count: int


class RunDetail(RunMeta):
    events: list[dict[str, Any]]


class Change(BaseModel):
    path: str
    status: Literal["added", "modified", "deleted"]
    diff: str


class OllamaStatus(BaseModel):
    ok: bool
    models: list[str]
    error: str | None = None


class Health(BaseModel):
    ollama: OllamaStatus
    chat_models: list[str]
    default_model: str
    model_available: bool
    embed_model: str
    home: str


class FsEntry(BaseModel):
    name: str
    path: str
    dir: bool


class FsListing(BaseModel):
    path: str
    parent: str | None
    entries: list[FsEntry]


class FileContent(BaseModel):
    path: str
    content: str
