"""Folder browsing for the workspace picker. The server only listens on localhost."""

from __future__ import annotations

import os
import string
from pathlib import Path

from fastapi import APIRouter, HTTPException

from agent.engine.workspace import IGNORED_DIRS
from server.schemas import FileContent, FsListing

router = APIRouter(prefix="/fs", tags=["filesystem"])


@router.get("/list", response_model=FsListing)
def fs_list(path: str = "") -> dict:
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
                entries.append({"name": child.name, "path": str(child), "dir": child.is_dir()})
            except OSError:
                continue
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    parent = str(folder.parent) if folder.parent != folder else ""
    return {"path": str(folder), "parent": parent, "entries": entries[:500]}


@router.get("/read", response_model=FileContent)
def fs_read(path: str) -> dict:
    target = Path(path).expanduser().resolve()
    if not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    if target.stat().st_size > 400_000:
        raise HTTPException(status_code=413, detail="File is too large to show")
    try:
        return {"path": str(target), "content": target.read_text(encoding="utf-8")}
    except UnicodeDecodeError:
        raise HTTPException(status_code=415, detail="Not a UTF-8 text file") from None
