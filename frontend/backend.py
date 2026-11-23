from __future__ import annotations

import difflib
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from langgraph.types import Command

from agent.project_generator import ProjectSpec, RequestAnalyzer
from agent.workflow import build_project_generation_workflow

WORKFLOW_STAGES = (
    "Request Analysis",
    "Planning",
    "Research",
    "Code Generation",
    "Code Review",
    "Approval",
    "File Creation/Modification",
    "Dependency Installation",
    "Project Execution",
    "Testing",
    "Debugging",
    "Final Report",
)

NODE_TO_STAGE = {
    "request_analyzer": "Request Analysis",
    "project_planner": "Planning",
    "project_research": "Research",
    "project_coding": "Code Generation",
    "project_reviewer": "Code Review",
    "project_approval": "Approval",
    "project_generator": "File Creation/Modification",
    "project_test": "Testing",
    "debug_agent": "Debugging",
    "final_report": "Final Report",
}

_PROJECT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MAX_LOG_BYTES = 500_000


def validate_workspace(path: str | Path, *, create: bool = False) -> Path:
    raw_path = str(path).strip()
    if not raw_path:
        raise ValueError("Enter a workspace directory.")
    workspace = Path(raw_path).expanduser().resolve()
    if workspace.exists():
        if not workspace.is_dir():
            raise NotADirectoryError(f"Workspace is not a directory: {workspace}")
        return workspace
    if not create:
        raise FileNotFoundError(f"Workspace does not exist: {workspace}")
    if not workspace.parent.is_dir():
        raise FileNotFoundError(f"Workspace parent directory does not exist: {workspace.parent}")
    workspace.mkdir(parents=False, exist_ok=True)
    return workspace


def validate_project_name(name: str) -> str:
    normalized = (name or "").strip()
    if not _PROJECT_NAME.fullmatch(normalized) or normalized in {".", ".."}:
        raise ValueError("Project name must be a simple folder name (letters, digits, dot, underscore, or hyphen).")
    return normalized


def project_destination(workspace: str | Path, project_name: str) -> Path:
    workspace_root = Path(workspace).expanduser().resolve()
    destination = (workspace_root / validate_project_name(project_name)).resolve()
    if not destination.is_relative_to(workspace_root):
        raise PermissionError("Project directory is outside the configured workspace.")
    return destination


def resolve_existing_project_directory(
    workspace: str | Path,
    project_name: str,
) -> Path:
    workspace_root = validate_workspace(workspace, create=False)
    name = validate_project_name(project_name)
    if workspace_root.name.casefold() == name.casefold():
        return workspace_root

    project_root = project_destination(workspace_root, name)
    if not project_root.is_dir():
        raise FileNotFoundError(f"Project directory does not exist: {project_root}")
    return project_root


def get_project_preview(workspace: str | Path, project_name: str, spec: ProjectSpec) -> list[dict[str, str]]:
    workspace_root = Path(workspace).resolve()
    project_root = project_destination(workspace_root, project_name)

    changes = []
    for relative_path, proposed in spec.files.items():
        target = (project_root / relative_path).resolve()
        if not target.is_relative_to(project_root):
            raise PermissionError(f"Generated path escapes the project directory: {relative_path}")
        if target.is_file():
            original = target.read_text(encoding="utf-8")
            action = "Modified"
        else:
            original = ""
            action = "Created"
        diff = "".join(
            difflib.unified_diff(
                original.splitlines(keepends=True),
                proposed.splitlines(keepends=True),
                fromfile=f"a/{relative_path}",
                tofile=f"b/{relative_path}",
            )
        )
        changes.append(
            {
                "path": relative_path,
                "action": action,
                "summary": f"{action} {relative_path} ({len(proposed.splitlines())} proposed lines)",
                "diff": diff,
            }
        )
    return changes


class ProjectWorkflow:
    """Owns a checkpointed project workflow for one Streamlit session."""

    def __init__(self) -> None:
        self.app = build_project_generation_workflow()
        self.thread_id = f"streamlit-project-{uuid.uuid4()}"
        self.config = {"configurable": {"thread_id": self.thread_id}}
        self.state: dict[str, Any] = {}
        self.awaiting_approval = False

    def prepare(
        self,
        request: str,
        workspace: str | Path,
        project_name: str,
        project_mode: str = "Create new project",
        on_update: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        if not request.strip():
            raise ValueError("Describe the project or change before starting.")
        root = validate_workspace(workspace, create=True)
        name = validate_project_name(project_name) if project_name.strip() else RequestAnalyzer().analyze(request).name
        project_directory = project_destination(root, name)
        if project_mode == "Create new project" and project_directory.exists():
            raise FileExistsError(f"Project already exists: {project_directory}. Select modify mode to update it.")
        if project_mode == "Modify existing project" and not project_directory.is_dir():
            raise FileNotFoundError(f"Project directory does not exist: {project_directory}")
        initial_state = {
            "task": request.strip(),
            "project_root": str(root),
            "workspace_root": str(root),
            "target_project_dir": str(project_directory),
            "project_name": name,
            "project_mode": project_mode,
            "safe_mode": True,
            "approved": False,
            "approval_required": True,
            "repair_attempts": 0,
            "status": "started",
        }
        self._consume(initial_state, on_update)
        return self.state

    def resume(
        self,
        approved: bool,
        on_update: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        if not self.awaiting_approval:
            raise RuntimeError("The workflow is not waiting for an approval decision.")
        self._consume(Command(resume={"approved": approved}), on_update)
        return self.state

    def _consume(
        self,
        command: Any,
        on_update: Callable[[str, dict[str, Any]], None] | None,
    ) -> None:
        for event in self.app.stream(command, config=self.config, stream_mode=["tasks", "updates"]):
            if isinstance(event, tuple):
                mode, payload = event
            else:
                mode, payload = "updates", event
            if mode == "tasks" and isinstance(payload, dict) and "input" in payload:
                node_name = payload.get("name", "")
                stage = NODE_TO_STAGE.get(node_name, node_name)
                if on_update:
                    on_update(stage, {"_event": "running"})
                continue
            if mode != "updates" or not isinstance(payload, dict):
                continue
            for node_name, node_state in payload.items():
                stage = NODE_TO_STAGE.get(node_name, node_name)
                if isinstance(node_state, dict):
                    self.state.update(node_state)
                if on_update:
                    on_update(stage, {"_event": "completed", **node_state} if isinstance(node_state, dict) else {})

        snapshot = self.app.get_state(self.config)
        self.state = dict(snapshot.values)
        self.awaiting_approval = bool(snapshot.tasks and any(task.interrupts for task in snapshot.tasks))
        if self.awaiting_approval:
            self.state["approval_required"] = True
            self.state["status"] = "waiting_for_project_approval"


def list_project_files(project_root: str | Path) -> list[Path]:
    root = Path(project_root).resolve()
    if not root.is_dir():
        return []
    ignored = {".git", ".venv", "venv", "__pycache__", ".pytest_cache"}
    files = []
    for path in root.rglob("*"):
        if any(part in ignored for part in path.relative_to(root).parts):
            continue
        resolved = path.resolve()
        if not resolved.is_relative_to(root):
            continue
        if path.is_file():
            files.append(path)
    return sorted(files)


def read_project_file(project_root: str | Path, relative_path: str | Path) -> str:
    root = Path(project_root).resolve()
    target = (root / relative_path).resolve()
    if not target.is_relative_to(root):
        raise PermissionError("File path is outside the project workspace.")
    if not target.is_file():
        raise FileNotFoundError(f"Project file does not exist: {relative_path}")
    return target.read_text(encoding="utf-8")


def detect_entry_points(project_root: str | Path) -> list[str]:
    root = Path(project_root).resolve()
    candidates = [
        path.relative_to(root).as_posix()
        for path in list_project_files(root)
        if path.suffix.lower() == ".py"
        and not any(part.lower() in {"test", "tests"} for part in path.relative_to(root).parts)
    ]
    return sorted(candidates, key=lambda item: (item.lower() != "main.py", item.lower() != "app.py", item))


def detect_run_command(project_root: str | Path) -> dict[str, str]:
    root = Path(project_root).resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"Project directory does not exist: {root}")

    python_names = {"python", "python.exe", "python3", "py", "py.exe"}
    for readme_name in ("README.md", "README.rst", "README.txt"):
        readme = root / readme_name
        if not readme.is_file():
            continue
        for line in readme.read_text(encoding="utf-8", errors="replace").splitlines():
            candidate = line.strip().strip("`").replace("\\", "/")
            if candidate.startswith("$ "):
                candidate = candidate[2:].strip()
            elif candidate.startswith("> "):
                candidate = candidate[2:].strip()
            try:
                arguments = shlex.split(candidate, posix=True)
            except ValueError:
                continue
            if len(arguments) < 2 or Path(arguments[0]).name.lower() not in python_names:
                continue
            if arguments[1].startswith("-") or Path(arguments[1]).suffix.lower() != ".py":
                continue

            command = "python " + shlex.join(arguments[1:])
            try:
                validated = validate_python_command(root, command)
            except (FileNotFoundError, PermissionError, ValueError):
                continue
            entry_point = Path(validated[1]).relative_to(root).as_posix()
            return {
                "command": command,
                "entry_point": entry_point,
                "source": readme_name,
            }

    entry_points = detect_entry_points(root)
    if not entry_points:
        raise FileNotFoundError(
            "No runnable Python entry point was found in the project or its README."
        )
    entry_point = entry_points[0]
    command = "python " + shlex.quote(entry_point)
    validate_python_command(root, command)
    return {
        "command": command,
        "entry_point": entry_point,
        "source": f"Detected {entry_point} (README has no matching run command)",
    }


def validate_python_command(project_root: str | Path, command: str) -> list[str]:
    root = Path(project_root).resolve()
    try:
        args = shlex.split(command, posix=True)
    except ValueError as error:
        raise ValueError(f"Could not parse run command: {error}") from error
    if len(args) < 2:
        raise ValueError("Run commands must use Python followed by a project .py entry-point file.")

    executable = Path(args[0]).name.lower()
    if executable not in {"python", "python.exe", Path(sys.executable).name.lower()}:
        raise ValueError("Only Python entry-point commands are allowed.")
    if args[1].startswith("-") or Path(args[1]).suffix.lower() != ".py":
        raise ValueError("Only a Python script path is allowed; shell commands and python -c/-m are blocked.")

    script = (root / args[1]).resolve()
    if not script.is_relative_to(root):
        raise PermissionError("Run entry point is outside the project workspace.")
    if not script.is_file():
        raise FileNotFoundError(f"Run entry point does not exist: {args[1]}")
    return [sys.executable, str(script), *args[2:]]


@dataclass
class ManagedProcess:
    process: subprocess.Popen[bytes]
    stdout_path: Path
    stderr_path: Path
    started_at: float
    timeout_seconds: int
    timed_out: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def status(self) -> dict[str, Any]:
        with self._lock:
            if self.process.poll() is None and time.monotonic() - self.started_at > self.timeout_seconds:
                self.timed_out = True
                self._terminate()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            return {
                "running": self.process.poll() is None,
                "exit_code": self.process.poll(),
                "timed_out": self.timed_out,
            }

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if self.process.poll() is None:
                self._terminate()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            return {"running": False, "exit_code": self.process.poll(), "timed_out": self.timed_out}

    def _terminate(self) -> None:
        if os.name == "nt":
            interrupt_signal = getattr(subprocess, "CTRL_BREAK_EVENT", None)
            if interrupt_signal is not None:
                try:
                    self.process.send_signal(interrupt_signal)
                    return
                except OSError:
                    pass
        self.process.terminate()

    def logs(self) -> tuple[str, str]:
        stdout = self._read_log(self.stdout_path)
        stderr = self._read_log(self.stderr_path)
        return stdout, stderr

    @staticmethod
    def _read_log(path: Path) -> str:
        if not path.exists():
            return ""
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - _MAX_LOG_BYTES))
            return stream.read().decode("utf-8", errors="replace")


def start_project_process(
    project_root: str | Path,
    command: str,
    *,
    timeout_seconds: int = 300,
) -> ManagedProcess:
    root = Path(project_root).resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"Project directory does not exist: {root}")
    if not 1 <= timeout_seconds <= 3600:
        raise ValueError("Execution timeout must be between 1 and 3600 seconds.")
    argv = validate_python_command(root, command)
    stdout_descriptor, stdout_name = tempfile.mkstemp(prefix="ai-agent-run-", suffix=".stdout.log")
    stderr_descriptor, stderr_name = tempfile.mkstemp(prefix="ai-agent-run-", suffix=".stderr.log")
    stdout_path = Path(stdout_name)
    stderr_path = Path(stderr_name)
    os.close(stdout_descriptor)
    os.close(stderr_descriptor)
    stdout_file = stdout_path.open("wb")
    stderr_file = stderr_path.open("wb")
    try:
        process = subprocess.Popen(
            argv,
            cwd=str(root),
            stdin=subprocess.DEVNULL,
            stdout=stdout_file,
            stderr=stderr_file,
            shell=False,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
        )
    except Exception:
        stdout_file.close()
        stderr_file.close()
        stdout_path.unlink(missing_ok=True)
        stderr_path.unlink(missing_ok=True)
        raise
    stdout_file.close()
    stderr_file.close()
    return ManagedProcess(process, stdout_path, stderr_path, time.monotonic(), timeout_seconds)


def start_detected_project_process(
    project_root: str | Path,
    *,
    timeout_seconds: int = 3600,
) -> tuple[dict[str, str], ManagedProcess]:
    detected = detect_run_command(project_root)
    process = start_project_process(
        project_root,
        detected["command"],
        timeout_seconds=timeout_seconds,
    )
    return detected, process


def install_project_dependencies(
    project_root: str | Path,
    *,
    approved: bool,
    timeout_seconds: int = 600,
) -> subprocess.CompletedProcess[str]:
    if not approved:
        raise PermissionError("Dependency installation requires explicit user approval.")
    root = Path(project_root).resolve()
    requirements = (root / "requirements.txt").resolve()
    if not requirements.is_relative_to(root):
        raise PermissionError("Requirements file is outside the project workspace.")
    if not requirements.is_file():
        raise FileNotFoundError("The project does not contain requirements.txt.")
    if not 1 <= timeout_seconds <= 3600:
        raise ValueError("Installation timeout must be between 1 and 3600 seconds.")
    try:
        return subprocess.run(
            [sys.executable, "-m", "pip", "install", "-r", str(requirements)],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            shell=False,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise TimeoutError(f"Dependency installation exceeded {timeout_seconds} seconds.") from error
