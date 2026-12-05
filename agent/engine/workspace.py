"""A private working copy of the target project.

The agent never edits the user's folder directly. At the start of a run the
target project is copied into a staging folder; every read, edit, test and run
happens there. When the run ends, the difference between the staging copy and
the real folder is shown for approval, and only approved files are copied back
(with backups kept outside the project).
"""

from __future__ import annotations

import difflib
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

IGNORED_DIRS = {
    ".git", ".hg", ".svn", "__pycache__", ".venv", "venv", "env", "node_modules", ".agent_store",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", ".idea", ".vscode", "dist", "build",
    ".next", ".cache", "chroma_db", ".eggs",
}
IGNORED_SUFFIXES = {".pyc", ".pyo", ".bak", ".tmp", ".log", ".sqlite3", ".db"}
MAX_COPY_BYTES = 5_000_000
MAX_READ_LINES = 250
MAX_OUTPUT_CHARS = 6_000

TEXT_SUFFIXES = {
    ".py", ".pyi", ".txt", ".md", ".rst", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".csv",
    ".sql", ".html", ".htm", ".css", ".scss", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue",
    ".java", ".kt", ".go", ".rs", ".c", ".h", ".cpp", ".hpp", ".cs", ".rb", ".php", ".sh", ".bat",
    ".ps1", ".xml", ".svg", ".env.example", ".gitignore", ".dockerignore", "",
}

# Executables the agent may launch. Anything else is refused.
ALLOWED_COMMANDS = {"python", "python3", "py", "pytest", "node", "npm"}
NPM_SUBCOMMANDS = {"test", "t", "run", "start"}  # no install: the agent never adds packages
BLOCKED_ARGS = {"-c"}  # no inline code strings; the agent should write a file


class WorkspaceError(Exception):
    """A tool request that cannot be carried out; the message is shown to the model."""


def is_ignored(relative: Path) -> bool:
    if any(part in IGNORED_DIRS for part in relative.parts[:-1]):
        return True
    name = relative.name
    return relative.suffix.lower() in IGNORED_SUFFIXES or name in IGNORED_DIRS


def truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    head = limit // 3
    tail = limit - head
    return f"{text[:head]}\n... [{len(text) - limit} characters cut] ...\n{text[-tail:]}"


def _sha(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()


def _is_text(path: Path) -> bool:
    if path.suffix.lower() in TEXT_SUFFIXES or path.name in {"Makefile", "Dockerfile", "LICENSE"}:
        try:
            path.read_text(encoding="utf-8")
            return True
        except (UnicodeDecodeError, OSError):
            return False
    return False


@dataclass
class CommandResult:
    command: list[str]
    exit_code: int | None
    output: str
    timed_out: bool
    duration: float

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    def describe(self) -> str:
        status = "timed out" if self.timed_out else f"exit code {self.exit_code}"
        return f"$ {' '.join(self.command)}\n[{status}, {self.duration:.1f}s]\n{truncate(self.output)}"


class Workspace:
    """Tools over a staging copy of a project."""

    def __init__(self, target: str | Path, staging: str | Path, *, python: str | None = None) -> None:
        self.target = Path(target).resolve()
        self.root = Path(staging).resolve()
        self.python = python or self._find_python()

    # ------------------------------------------------------------- lifecycle
    @classmethod
    def create(cls, target: str | Path, staging: str | Path) -> "Workspace":
        """Copy the target project (if it exists) into a fresh staging folder."""
        target = Path(target).resolve()
        staging = Path(staging).resolve()
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True)
        baseline: dict[str, str] = {}
        if target.is_dir():
            for source in target.rglob("*"):
                relative = source.relative_to(target)
                if not source.is_file() or is_ignored(relative):
                    continue
                if source.stat().st_size > MAX_COPY_BYTES:
                    continue
                destination = staging / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
                baseline[relative.as_posix()] = _sha(destination)
        workspace = cls(target, staging)
        workspace._baseline_path.write_text(json.dumps(baseline), encoding="utf-8")
        return workspace

    def _find_python(self) -> str:
        """Prefer the project's own virtual environment, else the agent's interpreter."""
        for folder in (".venv", "venv", "env"):
            for candidate in (self.target / folder / "Scripts" / "python.exe", self.target / folder / "bin" / "python"):
                if candidate.is_file():
                    return str(candidate)
        return sys.executable

    # ----------------------------------------------------------------- paths
    def resolve(self, relative: str) -> Path:
        cleaned = (relative or "").strip().strip("\"'").replace("\\", "/")
        if cleaned.startswith("./"):
            cleaned = cleaned[2:]
        if not cleaned or cleaned in {".", "/"}:
            return self.root
        candidate = Path(cleaned)
        if candidate.is_absolute():
            # Accept absolute paths that point inside the target or staging copy.
            for base in (self.root, self.target):
                try:
                    candidate = candidate.resolve().relative_to(base)
                    break
                except ValueError:
                    continue
            else:
                raise WorkspaceError(f"Path is outside the project: {relative}")
        target = (self.root / candidate).resolve()
        if target != self.root and not target.is_relative_to(self.root):
            raise WorkspaceError(f"Path is outside the project: {relative}")
        rel = target.relative_to(self.root)
        if rel.parts and is_ignored(rel):
            raise WorkspaceError(f"Path is in an ignored folder or has an ignored type: {relative}")
        return target

    def rel(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def files(self) -> list[str]:
        result = []
        for path in self.root.rglob("*"):
            if path.is_file():
                relative = path.relative_to(self.root)
                if not is_ignored(relative):
                    result.append(relative.as_posix())
        return sorted(result)

    # ----------------------------------------------------------------- tools
    def list_files(self, subdir: str = "", limit: int = 300) -> str:
        base = self.resolve(subdir)
        if not base.exists():
            raise WorkspaceError(f"Folder not found: {subdir}")
        if base.is_file():
            return self.rel(base)
        prefix = "" if base == self.root else self.rel(base) + "/"
        listed = [f for f in self.files() if f.startswith(prefix)]
        if not listed:
            return "(no files)"
        shown = listed[:limit]
        extra = f"\n... and {len(listed) - limit} more" if len(listed) > limit else ""
        return "\n".join(shown) + extra

    def read_file(self, path: str, start_line: int = 0, end_line: int = 0) -> str:
        target = self.resolve(path)
        if not target.is_file():
            suggestions = difflib.get_close_matches(path, self.files(), n=3)
            hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else ""
            raise WorkspaceError(f"File not found: {path}.{hint}")
        if not _is_text(target):
            raise WorkspaceError(f"Not a UTF-8 text file: {path}")
        lines = target.read_text(encoding="utf-8").splitlines()
        total = len(lines)
        if total == 0:
            return f"{self.rel(target)} is empty."
        start = max(1, int(start_line or 1))
        end = int(end_line or 0) or min(total, start + MAX_READ_LINES - 1)
        end = min(total, end, start + MAX_READ_LINES - 1)
        if start > total:
            raise WorkspaceError(f"{path} has only {total} lines.")
        body = "\n".join(f"{number:>4}| {lines[number - 1]}" for number in range(start, end + 1))
        more = f"\n(showing lines {start}-{end} of {total}; read again with start_line={end + 1} for more)" if end < total else ""
        return f"{self.rel(target)} (lines {start}-{end} of {total}):\n{body}{more}"

    def read_text(self, path: str) -> str:
        target = self.resolve(path)
        return target.read_text(encoding="utf-8") if target.is_file() else ""

    def search(self, query: str, glob: str = "", limit: int = 60) -> str:
        query = (query or "").strip()
        if not query:
            raise WorkspaceError("search needs a query.")
        try:
            pattern = re.compile(query, re.IGNORECASE)
        except re.error:
            pattern = re.compile(re.escape(query), re.IGNORECASE)
        hits: list[str] = []
        for relative in self.files():
            if glob and not fnmatch.fnmatch(relative, glob) and not fnmatch.fnmatch(Path(relative).name, glob):
                continue
            path = self.root / relative
            if not _is_text(path):
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                if pattern.search(line):
                    hits.append(f"{relative}:{number}: {line.strip()[:200]}")
                    if len(hits) >= limit:
                        return "\n".join(hits) + f"\n(stopped at {limit} matches)"
            if pattern.search(relative):
                hits.append(f"{relative}: (file name matches)")
        return "\n".join(hits) if hits else f"No matches for {query!r}."

    def write_file(self, path: str, content: str) -> str:
        target = self.resolve(path)
        if target == self.root or (target.exists() and target.is_dir()):
            raise WorkspaceError(f"Not a file path: {path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        existed = target.exists()
        if content and not content.endswith("\n"):
            content += "\n"
        target.write_text(content, encoding="utf-8", newline="\n")
        lines = content.count("\n")
        return f"{'Updated' if existed else 'Created'} {self.rel(target)} ({lines} lines)."

    def replace_lines(self, path: str, start_line: int, end_line: int, new_text: str) -> str:
        target = self.resolve(path)
        if not target.is_file():
            raise WorkspaceError(f"File not found: {path}")
        lines = target.read_text(encoding="utf-8").splitlines()
        start, end = int(start_line), int(end_line)
        if start < 1 or end < start - 1 or start > len(lines) + 1:
            raise WorkspaceError(f"Invalid line range {start}-{end} for {path} ({len(lines)} lines).")
        end = min(end, len(lines))
        replacement = new_text.rstrip("\n").split("\n") if new_text.strip() else []
        updated = lines[: start - 1] + replacement + lines[end:]
        target.write_text("\n".join(updated) + "\n", encoding="utf-8", newline="\n")
        return f"Replaced lines {start}-{end} of {self.rel(target)} with {len(replacement)} lines."

    def delete_file(self, path: str) -> str:
        target = self.resolve(path)
        if not target.is_file():
            raise WorkspaceError(f"File not found: {path}")
        target.unlink()
        return f"Deleted {self.rel(target)}."

    def run(self, command: str | list[str], *, timeout: int = 120, stdin_text: str | None = None) -> CommandResult:
        argv = self.parse_command(command)
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPATH"] = str(self.root) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env.pop("VIRTUAL_ENV", None)
        started = time.monotonic()
        try:
            completed = subprocess.run(
                argv,
                cwd=str(self.root),
                input=stdin_text if stdin_text is not None else "",
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                shell=False,
                env=env,
            )
            output = (completed.stdout or "") + (("\n" + completed.stderr) if completed.stderr else "")
            return CommandResult(argv, completed.returncode, output.strip(), False, time.monotonic() - started)
        except subprocess.TimeoutExpired as error:
            out = error.stdout or ""
            err = error.stderr or ""
            if isinstance(out, bytes):
                out = out.decode("utf-8", "replace")
            if isinstance(err, bytes):
                err = err.decode("utf-8", "replace")
            return CommandResult(argv, None, (out + "\n" + err).strip(), True, time.monotonic() - started)
        except FileNotFoundError as error:
            raise WorkspaceError(f"Command not found: {argv[0]} ({error})") from error

    def parse_command(self, command: str | list[str]) -> list[str]:
        if isinstance(command, str):
            import shlex

            try:
                argv = shlex.split(command, posix=True)
            except ValueError as error:
                raise WorkspaceError(f"Could not parse command: {error}") from error
        else:
            argv = list(command)
        if not argv:
            raise WorkspaceError("Empty command.")
        if any(token in {"&&", "||", "|", ";", ">", ">>", "<"} for token in argv):
            raise WorkspaceError("Shell operators are not supported; run one command at a time.")
        executable = Path(argv[0]).name.lower().removesuffix(".exe")
        if executable in {"pip", "pip3", "uv", "conda", "poetry"}:
            raise WorkspaceError("Installing packages is not allowed here and never will be. If code needs a package that is not installed, rewrite that code to use only the Python standard library.")
        if executable not in ALLOWED_COMMANDS:
            raise WorkspaceError(
                f"Command '{argv[0]}' is not allowed. Allowed: {', '.join(sorted(ALLOWED_COMMANDS))}."
            )
        if executable in {"python", "python3", "py"}:
            if any(arg in BLOCKED_ARGS for arg in argv[1:2]):
                raise WorkspaceError("python -c is not allowed; write a script file and run it instead.")
            if len(argv) > 2 and argv[1] == "-m" and argv[2] in {"pip", "ensurepip", "venv", "uv"}:
                raise WorkspaceError("Installing packages is not allowed here and never will be. If code needs a package that is not installed, rewrite that code to use only the Python standard library.")
            argv[0] = self.python
        elif executable == "pytest":
            argv = [self.python, "-m", "pytest", *argv[1:]]
        else:
            if executable == "npm" and (len(argv) < 2 or argv[1] not in NPM_SUBCOMMANDS):
                raise WorkspaceError(f"Only these npm commands are allowed: {', '.join(sorted(NPM_SUBCOMMANDS))}.")
            resolved = shutil.which(argv[0])
            if resolved:
                argv[0] = resolved
        return argv

    # --------------------------------------------------------------- changes
    def changes(self) -> list[dict]:
        """Every file that differs between the staging copy and the real project."""
        staged = set(self.files())
        original: set[str] = set()
        if self.target.is_dir():
            for path in self.target.rglob("*"):
                if path.is_file():
                    relative = path.relative_to(self.target)
                    if not is_ignored(relative) and path.stat().st_size <= MAX_COPY_BYTES:
                        original.add(relative.as_posix())
        result = []
        for relative in sorted(staged | original):
            new_path = self.root / relative
            old_path = self.target / relative
            if relative in staged and relative in original:
                if _sha(new_path) == _sha(old_path):
                    continue
                status = "modified"
            elif relative in staged:
                status = "added"
            else:
                status = "deleted"
            result.append({"path": relative, "status": status, "diff": self._diff(relative, old_path, new_path, status)})
        return result

    def _diff(self, relative: str, old_path: Path, new_path: Path, status: str) -> str:
        def lines(path: Path) -> list[str] | None:
            if not path.is_file():
                return []
            if not _is_text(path):
                return None
            return path.read_text(encoding="utf-8").splitlines(keepends=True)

        old = lines(old_path) if status != "added" else []
        new = lines(new_path) if status != "deleted" else []
        if old is None or new is None:
            return f"Binary file {relative} {status}.\n"
        diff = difflib.unified_diff(old, new, fromfile=f"a/{relative}", tofile=f"b/{relative}")
        return "".join(line if line.endswith("\n") else line + "\n" for line in diff)

    def apply(self, paths: list[str] | None, backup_dir: str | Path) -> dict:
        """Copy approved changes into the real project, backing up what they replace."""
        changes = {change["path"]: change for change in self.changes()}
        selected = list(changes) if paths is None else [p for p in paths if p in changes]
        backup_root = Path(backup_dir).resolve()
        self.target.mkdir(parents=True, exist_ok=True)
        baseline = self.baseline()
        applied, backups, conflicts = [], [], []
        for relative in selected:
            destination = (self.target / relative).resolve()
            if not destination.is_relative_to(self.target):
                continue
            if baseline is not None:
                now = _sha(destination) if destination.is_file() else None
                if now != baseline.get(relative):
                    # Someone changed this file after the agent copied it; never overwrite that.
                    conflicts.append(relative)
                    continue
            if destination.exists():
                backup = backup_root / relative
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(destination, backup)
                backups.append(relative)
            if changes[relative]["status"] == "deleted":
                destination.unlink(missing_ok=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(self.root / relative, destination)
            applied.append(relative)
        return {"applied": applied, "backups": backups, "conflicts": conflicts, "backup_dir": str(backup_root)}

    # -------------------------------------------------------------- baseline
    @property
    def _baseline_path(self) -> Path:
        return self.root.parent / f"{self.root.name}.baseline.json"

    def baseline(self) -> dict[str, str] | None:
        """Hashes of the real project's files at the moment they were copied."""
        try:
            return json.loads(self._baseline_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
