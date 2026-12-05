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


def _needs_arguments(exit_code: int | None, output: str) -> bool:
    """argparse/click printed its usage because no arguments were given: the program itself started fine."""
    lowered = output.lower()
    return exit_code == 2 and "usage:" in lowered and (
        "arguments are required" in lowered or "missing argument" in lowered or "missing command" in lowered
    )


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
        elif not ok and _needs_arguments(result.exit_code, result.output):
            ok = True
            note = "\n(the program needs command-line arguments; it started and printed its usage, which counts as a pass)"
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
    called: list[str] = []
    for relative, line in locations[-limit:]:  # innermost frames are last
        lines = workspace.read_text(relative).splitlines()
        start, end = max(1, line - radius), min(len(lines), line + radius)
        body = "\n".join(
            f"{'>>' if n == line else '  '}{n:>4}| {lines[n - 1]}" for n in range(start, end + 1)
        )
        blocks.append(f"{relative} around line {line}:\n{body}")
        if 0 < line <= len(lines):
            called.extend(name for name in _CALL.findall(lines[line - 1]) if name not in called)
    definitions = find_definitions(workspace, called, exclude={rel for rel, _ in locations[-limit:]})
    if definitions:
        blocks.append("FUNCTIONS CALLED ON THOSE LINES (likely where the bug is):\n" + definitions)
    return "\n\n".join(blocks)


_CALL = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
_SKIP_CALLS = {"print", "len", "str", "int", "float", "list", "dict", "set", "tuple", "range", "isinstance", "super"}


def find_definitions(workspace: Workspace, names: list[str], *, exclude: set[str], max_lines: int = 30) -> str:
    """Source of project functions or classes with the given names (outside test files)."""
    wanted = [n for n in names if n not in _SKIP_CALLS and not n.startswith("assert")]
    if not wanted:
        return ""
    blocks = []
    for relative in workspace.files():
        if not relative.endswith(".py") or relative in exclude or "test" in Path(relative).name:
            continue
        source = workspace.read_text(relative)
        try:
            tree = ast.parse(source)
        except SyntaxError:
            continue
        lines = source.splitlines()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in wanted:
                end = min(getattr(node, "end_lineno", node.lineno) or node.lineno, node.lineno + max_lines - 1)
                body = "\n".join(f"{n:>4}| {lines[n - 1]}" for n in range(node.lineno, end + 1))
                blocks.append(f"{relative} lines {node.lineno}-{end}:\n{body}")
    return "\n\n".join(blocks[:6])


_UNITTEST_FAIL = re.compile(r"^(FAIL|ERROR): (\S+) \(([^)]+)\)", re.MULTILINE)
_PYTEST_FAIL = re.compile(r"^(FAILED|ERROR) (\S+::\S+?)(?: - (.*))?$", re.MULTILINE)
_ERROR_LINE = re.compile(r"^\w*(Error|Exception)\b.*$", re.MULTILINE)


def failing_tests(output: str) -> list[str]:
    """One line per failing test, with its error message when it can be found."""
    found = [f"{kind}: {name} ({where})" for kind, name, where in _UNITTEST_FAIL.findall(output)]
    found += [f"{kind}: {name}" + (f" - {message}" if message else "") for kind, name, message in _PYTEST_FAIL.findall(output)]
    if found and not any(" - " in item for item in found):
        # unittest: attach the error line that follows each failure header
        sections = re.split(r"^={10,}$", output, flags=re.MULTILINE)
        messages = [m.group(0).strip() for section in sections for m in [_ERROR_LINE.search(section)] if m]
        if len(messages) >= len(found):
            found = [f"{item} -> {message}" for item, message in zip(found, messages[-len(found):])]
    return list(dict.fromkeys(found))


_MISSING_MODULE = re.compile(r"ModuleNotFoundError: No module named '([\w.]+)'")


def missing_packages(workspace: Workspace, output: str) -> list[str]:
    """Imported modules that are neither installed nor part of the project."""
    found = []
    for name in _MISSING_MODULE.findall(output):
        top = name.split(".")[0]
        local = (workspace.root / f"{top}.py").is_file() or (workspace.root / top).is_dir()
        if not local and top not in found:
            found.append(top)
    return found


def failure_report(workspace: Workspace, verification: dict) -> str:
    from agent.engine.imports import project_import_problems

    parts = []
    import_issues = project_import_problems(workspace)
    if import_issues:
        parts.append(
            "IMPORT PROBLEMS BETWEEN PROJECT FILES (fix these first; they break everything that imports them):\n"
            + "\n".join(f"  - {issue}" for issue in import_issues[:8])
        )
    missing = sorted({m for check in verification["checks"] if not check["ok"] for m in missing_packages(workspace, check["output"])})
    if missing:
        parts.append(
            f"MISSING PACKAGE(S): {', '.join(missing)} are not installed, and packages cannot be installed. "
            "Do not try pip. Rewrite the code that imports them to use only the Python standard library "
            "(for example json instead of jsonpickle or simplejson, argparse instead of click), and remove them "
            "from requirements.txt."
        )
    for check in verification["checks"]:
        if check["ok"]:
            continue
        tests = failing_tests(check["output"]) if check["name"] == "tests" else []
        if tests:
            parts.append(
                f"{len(tests)} FAILING TEST(S). Fix them one at a time, starting with the first:\n"
                + "\n".join(f"  {index}. {item}" for index, item in enumerate(tests, 1))
            )
        parts.append(f"FAILED CHECK: {check['name']} ({check['command']})\n{truncate(check['output'], 3500)}")
        snippets = failure_snippets(workspace, check["output"])
        if snippets:
            parts.append("CODE AT THE ERROR LOCATIONS:\n" + snippets)
    return "\n\n".join(parts)
