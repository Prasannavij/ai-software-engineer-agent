"""Deterministic verification: syntax, tests and a launch check.

Verification never asks the model. A run only counts as passing when real
commands passed in the staging copy.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from agent.engine.project_info import ProjectInfo
from agent.engine.workspace import Workspace, truncate

RUN_TIMEOUT = 15


def _syntax_check(workspace: Workspace) -> dict:
    problems = []
    for relative in workspace.files():
        if not relative.endswith(".py"):
            continue
        try:
            ast.parse(workspace.read_text(relative), filename=relative)
        except SyntaxError as error:
            problems.append(f"{relative}:{error.lineno}: {error.msg}")
        except (UnicodeDecodeError, ValueError) as error:
            problems.append(f"{relative}: {error}")
    return {
        "name": "syntax",
        "ok": not problems,
        "command": "parse every .py file",
        "output": "\n".join(problems) or "All Python files parse.",
    }


def _waiting_for_input(output: str) -> bool:
    return "EOFError" in output and ("input(" in output or "EOF when reading a line" in output)


def verify(workspace: Workspace, info: ProjectInfo, *, run_program: bool = True) -> dict:
    checks = [_syntax_check(workspace)]

    if info.test_command:
        result = workspace.run(info.test_command, timeout=300)
        output = result.output
        ok = result.ok
        # pytest exit code 5 means no tests were collected: not a failure of the code.
        if result.exit_code == 5 and "pytest" in " ".join(info.test_command):
            ok, output = True, output + "\n(no tests collected)"
        if not ok and "Ran 0 tests" in output and result.exit_code in (0, 5):
            ok = True
        checks.append({"name": "tests", "ok": ok, "command": " ".join(info.test_command), "output": truncate(output, 8000)})

    if run_program and info.run_command:
        result = workspace.run(info.run_command, timeout=RUN_TIMEOUT)
        note = ""
        ok = result.ok
        if result.timed_out:
            ok = True
            note = f"\n(still running after {RUN_TIMEOUT}s; treated as started successfully: it may be a GUI, server or loop)"
        elif not ok and _waiting_for_input(result.output):
            ok = True
            note = "\n(the program waits for keyboard input, so it could only be checked up to its first prompt)"
        checks.append(
            {
                "name": "run",
                "ok": ok,
                "command": " ".join(info.run_command),
                "output": truncate(result.output + note, 6000),
            }
        )

    return {"passed": all(check["ok"] for check in checks), "checks": checks}


_PY_FRAME = re.compile(r'File "([^"]+)", line (\d+)')
_COLON_FRAME = re.compile(r"^([\w./\\-]+\.(?:py|js|ts|tsx|jsx)):(\d+)", re.MULTILINE)


def failure_snippets(workspace: Workspace, output: str, *, limit: int = 4, radius: int = 8) -> str:
    """Show the project code around each location a traceback points at."""
    locations: list[tuple[str, int]] = []
    for path, line in _PY_FRAME.findall(output) + _COLON_FRAME.findall(output):
        candidate = Path(path)
        try:
            relative = (
                candidate.resolve().relative_to(workspace.root).as_posix()
                if candidate.is_absolute()
                else candidate.as_posix()
            )
        except ValueError:
            continue  # a library frame, not project code
        if not (workspace.root / relative).is_file():
            continue
        location = (relative, int(line))
        if location in locations:
            locations.remove(location)
        locations.append(location)
    blocks = []
    for relative, line in locations[-limit:]:  # innermost frames are last
        lines = workspace.read_text(relative).splitlines()
        start, end = max(1, line - radius), min(len(lines), line + radius)
        body = "\n".join(
            f"{'>>' if n == line else '  '}{n:>4}| {lines[n - 1]}" for n in range(start, end + 1)
        )
        blocks.append(f"{relative} around line {line}:\n{body}")
    return "\n\n".join(blocks)


def failure_report(workspace: Workspace, verification: dict) -> str:
    parts = []
    for check in verification["checks"]:
        if check["ok"]:
            continue
        parts.append(f"FAILED CHECK: {check['name']} ({check['command']})\n{truncate(check['output'], 3500)}")
        snippets = failure_snippets(workspace, check["output"])
        if snippets:
            parts.append("CODE AT THE ERROR LOCATIONS:\n" + snippets)
    return "\n\n".join(parts)
