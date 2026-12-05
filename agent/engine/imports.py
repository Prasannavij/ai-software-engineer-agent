"""Static checks of imports between a project's own Python modules.

Small models often write `from tasks import Task` inside tasks.py itself, or
import a function the other module never defines. Python reports these as
confusing ImportErrors deep in a traceback; checking them statically gives the
model a direct, actionable message.
"""

from __future__ import annotations

import ast
from pathlib import PurePosixPath

from agent.engine.workspace import Workspace


def module_name(path: str) -> str:
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def defined_names(source: str) -> set[str] | None:
    """Names a module defines at top level (functions, classes, assignments, imports). None if it does not parse."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                for sub in ast.walk(target):
                    if isinstance(sub, ast.Name):
                        names.add(sub.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                names.add((alias.asname or alias.name).split(".")[0])
        elif isinstance(node, (ast.If, ast.Try)):
            for sub in ast.walk(node):
                if isinstance(sub, (ast.FunctionDef, ast.ClassDef)):
                    names.add(sub.name)
                elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                    names.add(sub.id)
    return names


def project_modules(workspace: Workspace, overrides: dict[str, str] | None = None) -> dict[str, str]:
    """module name -> source for every project .py file (with unsaved content in overrides)."""
    modules = {module_name(path): workspace.read_text(path) for path in workspace.files() if path.endswith(".py")}
    for path, source in (overrides or {}).items():
        modules[module_name(path)] = source
    return modules


def import_problems(path: str, source: str, modules: dict[str, str]) -> list[str]:
    """Problems with this file's imports of other project modules."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    own = module_name(path)
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            target = node.module
            if target == own:
                problems.append(
                    f"{path} line {node.lineno} imports from itself (`from {target} import ...`). "
                    f"Define those names in {path} instead, or import them from the module that defines them."
                )
                continue
            if target not in modules:
                continue
            available = defined_names(modules[target])
            if available is None:
                continue
            missing = [alias.name for alias in node.names if alias.name != "*" and alias.name not in available]
            if missing:
                shown = ", ".join(sorted(n for n in available if not n.startswith("_"))) or "nothing"
                problems.append(
                    f"{path} line {node.lineno} imports {', '.join(missing)} from {target}, but {target} does not "
                    f"define {'it' if len(missing) == 1 else 'them'}. {target} defines: {shown}."
                )
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == own:
                    problems.append(f"{path} line {node.lineno} imports itself (`import {own}`). Remove that import.")
    return problems


def project_import_problems(workspace: Workspace) -> list[str]:
    modules = project_modules(workspace)
    problems: list[str] = []
    for path in workspace.files():
        if path.endswith(".py"):
            problems.extend(import_problems(path, workspace.read_text(path), modules))
    return problems
