"""Background runs: start, stream events, approve, cancel.

Each run executes the LangGraph pipeline on a worker thread. Every event is
kept in memory for live streaming and appended to
``<data_dir>/runs/<id>/events.jsonl`` so finished runs can be reviewed later.
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from langgraph.types import Command

from agent.config import get_settings
from agent.engine.agent_loop import Cancelled
from agent.engine.pipeline import MODES, RunContext, build_graph, register_context, release_context
from agent.engine.workspace import Workspace
from agent.llm_gateway import LLMGateway

ACTIVE = {"queued", "running", "waiting_approval"}
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]{0,63}$")


@dataclass
class Run:
    id: str
    mode: str
    instruction: str
    target: str
    model: str
    created: float
    status: str = "queued"
    summary: str = ""
    events: list[dict] = field(default_factory=list)
    condition: threading.Condition = field(default_factory=threading.Condition, repr=False)

    def meta(self) -> dict:
        return {
            "id": self.id,
            "mode": self.mode,
            "instruction": self.instruction,
            "target": self.target,
            "model": self.model,
            "created": self.created,
            "status": self.status,
            "summary": self.summary,
            "event_count": len(self.events),
        }


class RunManager:
    def __init__(self, data_dir: Path | None = None, gateway_factory=None) -> None:
        self.data_dir = Path(data_dir or get_settings().data_dir)
        self.runs_dir = self.data_dir / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.graph = build_graph()
        self.gateway_factory = gateway_factory or (lambda model: LLMGateway(model))
        self.runs: dict[str, Run] = {}
        self.contexts: dict[str, RunContext] = {}
        self.lock = threading.Lock()
        self._load_history()

    # -------------------------------------------------------------- history
    def _load_history(self) -> None:
        for meta_path in sorted(self.runs_dir.glob("*/run.json")):
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            run = Run(
                id=meta["id"], mode=meta["mode"], instruction=meta["instruction"], target=meta["target"],
                model=meta.get("model", ""), created=meta.get("created", 0), status=meta.get("status", "unknown"),
                summary=meta.get("summary", ""),
            )
            if run.status in ACTIVE:
                run.status = "interrupted"
                run.summary = run.summary or "The server stopped before this run finished."
            events_path = meta_path.parent / "events.jsonl"
            if events_path.is_file():
                for line in events_path.read_text(encoding="utf-8").splitlines():
                    try:
                        run.events.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
            self.runs[run.id] = run

    def _save_meta(self, run: Run) -> None:
        folder = self.runs_dir / run.id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "run.json").write_text(json.dumps(run.meta(), indent=2), encoding="utf-8")

    # --------------------------------------------------------------- events
    def _emit(self, run: Run, type_: str, **data: Any) -> None:
        event = {"seq": len(run.events), "time": time.time(), "type": type_, **data}
        with run.condition:
            run.events.append(event)
            run.condition.notify_all()
        try:
            with open(self.runs_dir / run.id / "events.jsonl", "a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, default=str) + "\n")
        except OSError:
            pass

    def _set_status(self, run: Run, status: str, summary: str | None = None) -> None:
        run.status = status
        if summary is not None:
            run.summary = summary
        self._save_meta(run)
        self._emit(run, "status", status=status, summary=run.summary)

    def wait_for_events(self, run_id: str, after: int, timeout: float = 15.0) -> list[dict]:
        run = self.get(run_id)
        with run.condition:
            if len(run.events) <= after and run.status in ACTIVE:
                run.condition.wait(timeout)
            return run.events[after:]

    # ----------------------------------------------------------------- API
    def get(self, run_id: str) -> Run:
        run = self.runs.get(run_id)
        if run is None:
            raise KeyError(run_id)
        return run

    def list(self) -> list[dict]:
        return [run.meta() for run in sorted(self.runs.values(), key=lambda r: r.created, reverse=True)]

    def start(self, *, mode: str, instruction: str, workspace: str, project_name: str = "", model: str = "",
              max_fix_rounds: int = 4) -> Run:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        if not instruction.strip():
            raise ValueError("Describe what the agent should do.")
        base = Path(workspace).expanduser()
        if not str(workspace).strip():
            raise ValueError("Choose a workspace folder.")
        base = base.resolve()
        if project_name.strip():
            if not _NAME.match(project_name.strip()):
                raise ValueError("Project name may use letters, digits, spaces, dot, dash and underscore.")
            target = (base / project_name.strip()).resolve()
            if not target.is_relative_to(base):
                raise ValueError("Project folder must be inside the workspace.")
        else:
            target = base
        if mode == "create":
            if target.exists() and any(target.iterdir()):
                raise ValueError(f"{target} is not empty. Use 'modify' to change an existing project.")
            if not target.parent.is_dir():
                raise ValueError(f"Parent folder does not exist: {target.parent}")
        elif not target.is_dir():
            raise ValueError(f"Project folder does not exist: {target}")

        model = model.strip() or get_settings().model
        run = Run(
            id=time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6],
            mode=mode, instruction=instruction.strip(), target=str(target), model=model, created=time.time(),
        )
        with self.lock:
            if any(r.status in {"queued", "running"} for r in self.runs.values()):
                raise RuntimeError("Another run is in progress. Wait for it to finish or cancel it.")
            self.runs[run.id] = run
        self._save_meta(run)
        context = RunContext(emit=lambda type_, **data: self._emit(run, type_, **data), gateway=self.gateway_factory(model))
        self.contexts[run.id] = context
        register_context(run.id, context)

        state = {
            "run_id": run.id,
            "mode": mode,
            "instruction": run.instruction,
            "target": run.target,
            "staging": str(self.runs_dir / run.id / "workspace"),
            "backup_dir": str(self.runs_dir / run.id / "backups"),
            "max_fix_rounds": max(0, min(int(max_fix_rounds), 10)),
        }
        self._emit(run, "started", mode=mode, instruction=run.instruction, target=run.target, model=model)
        self._spawn(run, state)
        return run

    def _config(self, run: Run) -> dict:
        return {"configurable": {"thread_id": run.id}, "recursion_limit": 80}

    def _spawn(self, run: Run, payload: Any) -> None:
        threading.Thread(target=self._worker, args=(run, payload), daemon=True, name=f"run-{run.id}").start()

    def _worker(self, run: Run, payload: Any) -> None:
        self._set_status(run, "running")
        try:
            result = self.graph.invoke(payload, self._config(run))
            snapshot = self.graph.get_state(self._config(run))
            if snapshot.next:
                self._set_status(run, "waiting_approval", "Review the changes and approve or reject them.")
                self._emit(run, "approval_required", files=result.get("changes", []))
                return
            self._set_status(run, result.get("status", "completed"), result.get("summary", ""))
        except Cancelled:
            self._emit(run, "done", status="cancelled", summary="Cancelled. Your project was not modified.")
            self._set_status(run, "cancelled", "Cancelled. Your project was not modified.")
        except Exception as error:  # report every failure; never pretend success
            self._emit(run, "error", message=f"{type(error).__name__}: {error}")
            self._set_status(run, "failed", f"{type(error).__name__}: {error}")
        if run.status not in ACTIVE:
            release_context(run.id)

    def changes(self, run_id: str) -> list[dict]:
        run = self.get(run_id)
        staging = self.runs_dir / run.id / "workspace"
        if not staging.is_dir():
            return []
        return Workspace(run.target, staging).changes()

    def decide(self, run_id: str, approved: bool, files: list[str] | None = None) -> Run:
        run = self.get(run_id)
        if run.status != "waiting_approval":
            raise RuntimeError(f"Run is {run.status}, not waiting for approval.")
        self._emit(run, "decision", approved=approved, files=files)
        self._spawn(run, Command(resume={"approved": bool(approved), "files": files}))
        return run

    def cancel(self, run_id: str) -> Run:
        run = self.get(run_id)
        context = self.contexts.get(run_id)
        if run.status == "waiting_approval":
            return self.decide(run_id, False)
        if context and run.status in ACTIVE:
            context.cancel_event.set()
            self._emit(run, "log", message="Cancelling after the current action finishes...")
        return run

    def delete(self, run_id: str) -> None:
        run = self.get(run_id)
        if run.status in ACTIVE:
            raise RuntimeError("Cancel the run before deleting it.")
        shutil.rmtree(self.runs_dir / run.id, ignore_errors=True)
        self.runs.pop(run_id, None)
