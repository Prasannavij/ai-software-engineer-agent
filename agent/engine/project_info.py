"""Deterministic facts about a project: stack, test command, run command, repo map.

None of this uses the model. Small models do much better when the facts they
would otherwise have to discover (where the tests are, how to run the app,
which functions exist) are handed to them up front.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

from agent.engine.workspace import Workspace

ENTRY_POINT_NAMES = ("main.py", "app.py", "run.py", "cli.py", "manage.py", "__main__.py")


@dataclass
class ProjectInfo:
    languages: list[str] = field(default_factory=list)
    test_command: list[str] = field(default_factory=list)
    run_command: list[str] = field(default_factory=list)
    file_count: int = 0
    has_tests: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _has_module(python: str, module: str) -> bool:
    try:
        result = subprocess.run(
            [python, "-c", f"import {module}"], capture_output=True, timeout=30, shell=False
        )
        return result.returncode == 0
    except Exception:
        return False


def _readme_run_command(workspace: Workspace) -> list[str]:
    for name in ("README.md", "readme.md", "README.rst", "README.txt"):
        text = workspace.read_text(name) if (workspace.root / name).is_file() else ""
        match = re.search(r"^\s*(?:\$\s*)?python[0-9.]*\s+([\w./\\-]+\.py)\b", text, flags=re.MULTILINE)
        if match and (workspace.root / match.group(1).replace("\\", "/")).is_file():
            return ["python", match.group(1).replace("\\", "/")]
    return []


def detect(workspace: Workspace) -> ProjectInfo:
    files = workspace.files()
    info = ProjectInfo(file_count=len(files))
    suffixes = {Path(f).suffix.lower() for f in files}
    if ".py" in suffixes:
        info.languages.append("python")
    if "package.json" in files or suffixes & {".js", ".ts", ".tsx", ".jsx"}:
        info.languages.append("javascript")

    if "package.json" in files:
        try:
            scripts = json.loads(workspace.read_text("package.json")).get("scripts", {})
        except (json.JSONDecodeError, AttributeError):
            scripts = {}
        if "test" in scripts and "no test specified" not in scripts["test"]:
            info.test_command = ["npm", "test", "--silent"]
            info.has_tests = True
        if "start" in scripts:
            info.run_command = ["npm", "start"]
        if not (workspace.root / "node_modules").exists() and (workspace.target / "node_modules").exists():
            info.notes.append("node_modules exists only in the real project; JavaScript tests may not run in the staging copy.")

    if "python" in info.languages and not info.test_command:
        test_files = [f for f in files if re.search(r"(^|/)(test_[^/]*|[^/]*_test)\.py$", f)]
        if test_files:
            info.has_tests = True
            if _has_module(workspace.python, "pytest"):
                info.test_command = ["python", "-m", "pytest", "-q", "-x", "--no-header", "-p", "no:cacheprovider"]
            elif any(f.startswith("tests/") for f in test_files):
                info.test_command = ["python", "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-v"]
            else:
                info.test_command = ["python", "-m", "unittest", "discover", "-s", ".", "-p", "test_*.py", "-v"]

    if "python" in info.languages and not info.run_command:
        info.run_command = _readme_run_command(workspace)
        if not info.run_command:
            for name in ENTRY_POINT_NAMES:
                if name in files:
                    info.run_command = ["python", name]
                    break
        if not info.run_command:
            top_level = [f for f in files if f.endswith(".py") and "/" not in f and not f.startswith("test")]
            if len(top_level) == 1:
                info.run_command = ["python", top_level[0]]
    return info


def _python_outline(source: str) -> list[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        return [f"  (syntax error on line {error.lineno}: {error.msg})"]
    outline = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = ", ".join(a.arg for a in node.args.args)
            outline.append(f"  def {node.name}({args})  [line {node.lineno}]")
        elif isinstance(node, ast.ClassDef):
            outline.append(f"  class {node.name}  [line {node.lineno}]")
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    args = ", ".join(a.arg for a in item.args.args)
                    outline.append(f"    def {item.name}({args})  [line {item.lineno}]")
    return outline


def repo_map(workspace: Workspace, limit: int = 3500) -> str:
    """A compact tree with Python functions and classes per file."""
    files = workspace.files()
    if not files:
        return "(the project is empty)"
    lines: list[str] = []
    for relative in files:
        path = workspace.root / relative
        try:
            size = len(path.read_text(encoding="utf-8").splitlines())
            lines.append(f"{relative} ({size} lines)")
        except (UnicodeDecodeError, OSError):
            lines.append(f"{relative} (binary)")
            continue
        if relative.endswith(".py"):
            lines.extend(_python_outline(path.read_text(encoding="utf-8")))
    text = "\n".join(lines)
    if len(text) > limit:
        text = text[:limit] + "\n... (map cut; use list_files and search for the rest)"
    return text
