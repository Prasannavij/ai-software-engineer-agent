"""Create mode: write a new project file by file, deterministically.

Small models are good at "write this one file" but poor at deciding when a
task is done: in an open-ended tool loop they keep rewriting files they have
already written. So for a new project the engine drives the work itself:

1. The model proposes a file plan: paths and what each file contains.
2. The engine orders it (dependencies first, then the entry point, tests,
   README) and writes each file exactly once, giving every file the full code
   of the files written before it, so names and signatures line up.
3. Verification and the fix loop then repair whatever does not work.
"""

from __future__ import annotations

import ast
import difflib
import re
from pathlib import PurePosixPath
from typing import Any, Callable

from agent.engine.agent_loop import Cancelled, CodeWriter
from agent.engine.imports import defined_names, import_problems, module_name, project_modules
from agent.engine.workspace import Workspace, truncate
from agent.llm_gateway import LLMGateway, LLMGatewayError

MAX_FILES = 10
CONTEXT_BUDGET = 14000

FILE_PLAN_SYSTEM = (
    "You design a small, complete software project for a junior engineer. List every file to create. "
    "Keep it small: usually 2 to 6 files. For each file give its path relative to the project folder and a "
    "precise purpose: the functions or classes it defines, with names and arguments, and what they do. "
    "Put unit tests in tests/ (one test file per module is enough). Include README.md. Include requirements.txt "
    "only if third-party packages are needed. Reply with JSON: "
    '{"files": [{"path": "...", "purpose": "..."}]}.'
)

FILE_PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "files": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "purpose": {"type": "string"}},
                "required": ["path", "purpose"],
            },
        }
    },
    "required": ["files"],
}

_BAD_PATH = re.compile(r"(^/|^[A-Za-z]:|(^|/)\.\.(/|$)|[<>|*?\"])")


def _clean_path(raw: str) -> str:
    path = str(raw).strip().strip("`'\" ").replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path


def _is_test(path: str) -> bool:
    name = PurePosixPath(path).name
    return path.startswith("tests/") or name.startswith("test_") or name.endswith("_test.py")


def _order_key(item: dict) -> tuple[int, int]:
    path = item["path"]
    name = PurePosixPath(path).name.lower()
    if name in {"requirements.txt", "pyproject.toml", "package.json"}:
        rank = 0
    elif _is_test(path):
        rank = 3
    elif name in {"main.py", "app.py", "cli.py", "__main__.py", "index.js", "main.js"}:
        rank = 2
    elif name.endswith((".md", ".rst", ".txt")):
        rank = 4
    else:
        rank = 1
    return rank, item["index"]


_DEPENDENCY_WORDS = re.compile(
    r"\b(requirements?|packages?|librar(y|ies)|dependenc(y|ies)|pip|install|framework|flask|django|fastapi|"
    r"requests|pandas|numpy|click|typer|rich|sqlalchemy|pygame)\b",
    re.I,
)
_DATA_EXTENSIONS = (".json", ".csv", ".db", ".sqlite", ".txt", ".dat", ".yaml", ".yml")


def allows_dependencies(instruction: str) -> bool:
    return bool(_DEPENDENCY_WORDS.search(instruction))


def _drop_unrequested(plan: list[dict], instruction: str) -> list[dict]:
    """Small models invent dependencies and data files; keep them only when the request asks for them."""
    kept = []
    for item in plan:
        name = PurePosixPath(item["path"]).name.lower()
        if name == "requirements.txt":
            if allows_dependencies(instruction):
                kept.append(item)
            continue
        if name.endswith(_DATA_EXTENSIONS) and name not in instruction.lower():
            continue
        kept.append(item)
    return kept


def validate_file_plan(value: Any, instruction: str = "") -> list[dict]:
    files = value.get("files") if isinstance(value, dict) else None
    if not isinstance(files, list) or not files:
        raise ValueError('expected {"files": [{"path": "...", "purpose": "..."}]} with at least one file')
    plan: list[dict] = []
    seen: set[str] = set()
    for index, item in enumerate(files):
        if not isinstance(item, dict):
            raise ValueError("each file must be an object with path and purpose")
        path = _clean_path(item.get("path", ""))
        if not path or _BAD_PATH.search(path) or path.endswith("/"):
            raise ValueError(f"invalid path {item.get('path')!r}: use a relative file path such as src/app.py")
        if path in seen:
            continue
        seen.add(path)
        plan.append({"path": path, "purpose": str(item.get("purpose", "")).strip(), "index": index})
    plan = _drop_unrequested(plan, instruction)
    if not plan:
        raise ValueError("the plan has no source files; list the code files to create")
    return _complete_plan(plan)


def _complete_plan(plan: list[dict]) -> list[dict]:
    """Make sure a Python project gets tests and every project gets a README."""
    paths = {item["path"] for item in plan}
    modules = [item["path"] for item in plan if item["path"].endswith(".py") and not _is_test(item["path"])]
    if modules and not any(_is_test(p) and p.endswith(".py") for p in paths):
        stem = PurePosixPath(modules[0]).stem
        plan.append({"path": f"tests/test_{stem}.py", "purpose": f"Unit tests for {modules[0]}.", "index": 900})
    if not any(PurePosixPath(p).name.lower() == "readme.md" for p in paths):
        plan.append({"path": "README.md", "purpose": "What the project does, how to run it and how to run the tests.", "index": 901})
    plan.sort(key=_order_key)
    return [{"path": item["path"], "purpose": item["purpose"]} for item in plan[:MAX_FILES]]


def plan_files(gateway: LLMGateway, instruction: str) -> list[dict]:
    note = "" if allows_dependencies(instruction) else (
        "\n\nUse only the Python standard library (no requirements.txt). Do not list data files such as "
        "tasks.json: the program creates them when it runs."
    )
    return gateway.complete_json(
        FILE_PLAN_SYSTEM,
        f"PROJECT REQUEST:\n{instruction}{note}",
        schema=FILE_PLAN_SCHEMA,
        validate=lambda value: validate_file_plan(value, instruction),
    )


def step_label(item: dict) -> str:
    return f"Write {item['path']}: {item['purpose']}" if item["purpose"] else f"Write {item['path']}"


def _file_rules(path: str, entry_points: list[str], stdlib_only: bool = True) -> str:
    if path.endswith(".py") and _is_test(path):
        return (
            "Write unittest tests (import unittest) for the code shown above. Import from the project's modules by "
            "module name, for example `from todo_store import add_task`; the tests run from the project folder with "
            "`python -m unittest discover -s tests -t .`. Only call functions and classes that exist in the code "
            "above, with their exact names and arguments, and assert what that code really returns. Use tempfile for "
            "any file paths. No network, no input(), no GUI windows. End with: if __name__ == '__main__': unittest.main()"
        )
    if path.endswith(".py"):
        return (
            (
                "Use ONLY the Python standard library (json, argparse, pathlib, ...); do not import any other package. "
                if stdlib_only
                else "Use the standard library plus only the packages listed in requirements.txt. "
            )
            + "Put the logic in functions or "
            "classes that tests can import and call. Do nothing at import time except definitions: guard the program's "
            "entry point with `if __name__ == '__main__':`. Data file paths must be parameters or options with a "
            "default, so tests can use a temporary file."
        )
    if PurePosixPath(path).name.lower() == "readme.md":
        run = f"python {entry_points[0]}" if entry_points else "the main program"
        return (
            f"Explain what the project does, how to run it (for example `{run}` with its options, matching the code "
            "above exactly) and how to run the tests (`python -m unittest discover -s tests -t .`). Keep it short."
        )
    return "Match the code shown above."


def _context(workspace: Workspace, plan: list[dict], written: list[str]) -> str:
    listing = "\n".join(f"- {item['path']}: {item['purpose']}" for item in plan)
    blocks, budget = [], CONTEXT_BUDGET
    for path in reversed(written):  # the most recent files matter most; show them in written order
        text = workspace.read_text(path)
        snippet = truncate(text, min(budget, 6000))
        blocks.insert(0, f"--- {path} ---\n{snippet}")
        budget -= len(snippet)
        if budget <= 800:
            break
    context = f"ALL FILES OF THE PROJECT:\n{listing}"
    if blocks:
        context += "\n\nFILES ALREADY WRITTEN (use these exact names and signatures):\n" + "\n\n".join(blocks)
    return context


_CODE_NAME = re.compile(r"`?\b([A-Z][a-z0-9]+(?:[A-Z][a-z0-9]*)+|[A-Z][a-z0-9]{2,}|[a-z][a-z0-9]*(?:_[a-z0-9]+)+)\b`?(?=\s*(?:\(|class|function|,|\.|$| and| to| that| with| which| for| method))")
_PURPOSE_STOPWORDS = {"Contains", "Defines", "Provides", "Implements", "Stores", "Lists", "Unit", "Tests", "The", "This", "Python", "JSON", "README"}


def purpose_names(purpose: str) -> set[str]:
    """Identifiers a file's purpose promises, such as Task or save_tasks_to_json."""
    names = {m for m in _CODE_NAME.findall(purpose) if m not in _PURPOSE_STOPWORDS}
    return {n for n in names if "_" in n or n[0].isupper()}


def file_problems(workspace: Workspace, path: str, content: str, purpose: str, written: list[str]) -> list[str]:
    """Deterministic reasons a freshly generated file does not fit the files written before it."""
    if not path.endswith(".py"):
        return []
    modules = project_modules(workspace, {path: content})
    problems = import_problems(path, content, modules)
    defined = defined_names(content) or set()
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return problems
    imported_from_project: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module and node.module in modules and node.module != module_name(path):
            for alias in node.names:
                imported_from_project[alias.asname or alias.name] = node.module
    redefined = sorted(
        node.name for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in imported_from_project
    )
    if redefined:
        problems.append(
            f"It imports {', '.join(redefined)} from {imported_from_project[redefined[0]]} and also defines "
            f"{'it' if len(redefined) == 1 else 'them'} again. Use the imported version; do not copy code from other files."
        )
    if not _is_test(path):
        elsewhere = set().union(*[(defined_names(workspace.read_text(p)) or set()) for p in written if p.endswith(".py")])
        missing = sorted(n for n in purpose_names(purpose) if n not in defined and n not in elsewhere)
        if missing:
            problems.append(f"Its purpose says it defines {', '.join(missing)}, but the file does not define them.")
    return problems


def build_project(
    workspace: Workspace,
    gateway: LLMGateway,
    *,
    instruction: str,
    plan: list[dict],
    emit: Callable[..., None],
    is_cancelled: Callable[[], bool] = lambda: False,
) -> list[dict]:
    """Write every planned file once. Returns one result per file."""
    writer = CodeWriter(gateway, workspace)
    written: list[str] = []
    results: list[dict] = []
    entry_points = [
        item["path"] for item in plan
        if item["path"].endswith(".py") and not _is_test(item["path"]) and _order_key({**item, "index": 0})[0] == 2
    ]
    if any(item["path"].startswith("tests/") and item["path"].endswith(".py") for item in plan):
        if not (workspace.root / "tests" / "__init__.py").exists():
            workspace.write_file("tests/__init__.py", "")
    for index, item in enumerate(plan, start=1):
        if is_cancelled():
            raise Cancelled()
        path = item["path"]
        emit("step_start", index=index, total=len(plan), task=step_label(item))
        emit("action", step=1, tool="write_file", description=f"write_file(path={path!r})", thought=item["purpose"][:600])
        rules = _file_rules(path, entry_points, stdlib_only=not allows_dependencies(instruction))
        brief = f"PROJECT REQUEST:\n{instruction}\n\nRULES FOR {path}:\n{rules}"
        instruction_for_file = item["purpose"] or f"Write {path}."
        if path.endswith(".py"):
            brief += f"\nThis file is the module `{module_name(path)}`: never import from `{module_name(path)}` inside it."
        try:
            content, problem = writer.write_file(path, instruction_for_file, brief, _context(workspace, plan, written))
            for _ in range(2):  # regenerate with feedback when the file does not fit the project
                issues = [] if problem else file_problems(workspace, path, content, item["purpose"], written)
                if not issues:
                    break
                emit("log", message=f"{path} does not fit the project yet, writing it again: " + " ".join(issues))
                retry = (
                    f"{instruction_for_file}\n\nA PREVIOUS VERSION OF THIS FILE HAD THESE PROBLEMS:\n"
                    + "\n".join(f"- {issue}" for issue in issues)
                    + "\nWrite the whole file again without them."
                )
                content, problem = writer.write_file(path, retry, brief, _context(workspace, plan, written))
        except LLMGatewayError as error:
            text = f"ERROR: {path} could not be generated: {error}"
            emit("observation", step=1, tool="write_file", text=text)
            results.append({"task": step_label(item), "finished": False, "summary": text, "changed": []})
            emit("step_end", index=index, finished=False, summary=text, changed=[])
            continue
        if not content.strip():
            text = f"The model returned an empty {path}; it was not written."
            emit("observation", step=1, tool="write_file", text=text)
            results.append({"task": step_label(item), "finished": False, "summary": text, "changed": []})
            emit("step_end", index=index, finished=False, summary=text, changed=[])
            continue
        workspace.write_file(path, content if content.endswith("\n") else content + "\n")
        written.append(path)
        diff = "".join(difflib.unified_diff([], workspace.read_text(path).splitlines(keepends=True), fromfile="/dev/null", tofile=f"b/{path}"))
        emit("file_changed", path=path, diff=diff)
        note = f" It still has a syntax error ({problem}); the checks will catch it and the fix step will repair it." if problem else " Syntax check: OK."
        emit("observation", step=1, tool="write_file", text=f"Created {path} ({len(content.splitlines())} lines).{note}")
        summary = f"Wrote {path}" + (" (syntax error left for the fix step)" if problem else "")
        results.append({"task": step_label(item), "finished": not problem, "summary": summary, "changed": [path]})
        emit("step_end", index=index, finished=not problem, summary=summary, changed=[path])
    return results
