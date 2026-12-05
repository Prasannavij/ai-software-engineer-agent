"""The tool-using loop, tuned for small local models.

Each turn the model picks exactly one action, as a small JSON object that
Ollama constrains with a schema. Code is never sent inside that JSON: when the
model wants to write or edit a file it only says *which* file and *what* should
change, and a second, plain-text request produces the code. Small models are
far better at writing code as plain text than at escaping it inside JSON.

After every change the tool reports a diff and a syntax check, so the model
sees the effect of what it did before deciding the next step.
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from agent.engine.workspace import Workspace, WorkspaceError, truncate
from agent.llm_gateway import LLMGateway, LLMGatewayError

Emit = Callable[..., None]

TOOLS = [
    "list_files", "read_file", "search", "write_file", "edit_file", "delete_file",
    "run_command", "run_tests", "finish",
]
READ_ONLY_TOOLS = ["list_files", "read_file", "search", "run_command", "run_tests", "finish"]

TOOL_DOCS = {
    "list_files": 'list_files {"path": "folder or empty"}: list project files.',
    "read_file": 'read_file {"path", "start_line"?, "end_line"?}: read a file, with line numbers.',
    "search": 'search {"query"}: find text (or a regex) in every file; shows file:line matches.',
    "write_file": (
        'write_file {"path", "instruction"}: create a new file, or rewrite a small file completely. '
        "Describe in instruction exactly what the file must contain; the code is written for you next."
    ),
    "edit_file": (
        'edit_file {"path", "start_line", "end_line", "instruction"}: change lines start_line..end_line of a file '
        "you have read. Say in instruction what the new code must do. For a small file you may leave out the "
        "line numbers to rewrite the whole file."
    ),
    "delete_file": 'delete_file {"path"}: delete a file.',
    "run_command": 'run_command {"command"}: run one command such as "python main.py" or "python -m pytest -q".',
    "run_tests": "run_tests {}: run the project's tests.",
    "finish": 'finish {"summary"}: the current task is complete. Say what you did and how you checked it.',
}

REQUIRED_ARGS = {
    "read_file": ["path"],
    "search": ["query"],
    "write_file": ["path", "instruction"],
    "edit_file": ["path", "instruction"],
    "delete_file": ["path"],
    "run_command": ["command"],
    "finish": ["summary"],
}

WHOLE_FILE_LIMIT = 220  # lines; above this an edit must name a line range


def action_schema(tools: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "thought": {"type": "string"},
            "tool": {"type": "string", "enum": tools},
            "path": {"type": "string"},
            "start_line": {"type": "integer"},
            "end_line": {"type": "integer"},
            "query": {"type": "string"},
            "command": {"type": "string"},
            "instruction": {"type": "string"},
            "summary": {"type": "string"},
        },
        "required": ["thought", "tool"],
    }


class Cancelled(Exception):
    """Raised inside the loop when the user cancels the run."""


@dataclass
class LoopResult:
    finished: bool
    summary: str
    steps: int
    changed_files: list[str] = field(default_factory=list)
    error: str = ""


def _strip_line_numbers(text: str) -> str:
    lines = text.split("\n")
    numbered = [line for line in lines if line.strip()]
    pattern = re.compile(r"^\s*\d+\s?\|\s?")
    if numbered and all(pattern.match(line) for line in numbered):
        return "\n".join(pattern.sub("", line, count=1) for line in lines)
    return text


def syntax_problem(path: str, content: str) -> str:
    """Return a description of a syntax error, or an empty string."""
    if path.endswith(".py"):
        try:
            ast.parse(content)
        except SyntaxError as error:
            return f"line {error.lineno}: {error.msg}"
    elif path.endswith(".json"):
        try:
            json.loads(content)
        except json.JSONDecodeError as error:
            return f"line {error.lineno}: {error.msg}"
    return ""


class CodeWriter:
    """Produces file contents with a plain-text model request, retrying on syntax errors."""

    SYSTEM_FILE = (
        "You write complete source files for a software project. Output ONLY the full file content. "
        "No explanations, no Markdown fences, no line numbers. Use only the standard library and the "
        "project's declared dependencies. Write working code, not placeholders or TODOs."
    )
    SYSTEM_EDIT = (
        "You change part of a source file. Output ONLY the new lines that replace the selected lines. "
        "No explanations, no Markdown fences, no line numbers. Keep the surrounding indentation style."
    )

    def __init__(self, gateway: LLMGateway, workspace: Workspace) -> None:
        self.gateway = gateway
        self.workspace = workspace

    def _with_retry(
        self,
        system: str,
        prompt: str,
        path: str,
        validate_full: Callable[[str], str],
        repair: Callable[[str], str] | None = None,
    ) -> tuple[str, str]:
        text = _strip_line_numbers(self.gateway.complete_code(system, prompt))
        problem = validate_full(text)
        if problem and repair:
            repaired = repair(text)
            if repaired != text and not validate_full(repaired):
                return repaired, ""
        if problem:
            retry = (
                prompt
                + f"\n\nYOUR PREVIOUS ANSWER:\n{text}\n\nIt has a syntax error ({problem}). "
                "Output the corrected text only."
            )
            try:
                second = _strip_line_numbers(self.gateway.complete_code(system, retry))
            except LLMGatewayError:
                return text, problem
            second_problem = validate_full(second)
            if not second_problem or len(second_problem) < len(problem):
                text, problem = second, second_problem
        return text, problem

    def write_file(self, path: str, instruction: str, goal: str, context: str) -> tuple[str, str]:
        existing = self.workspace.read_text(path) if (self.workspace.root / path).is_file() else ""
        prompt = (
            f"OVERALL GOAL:\n{goal}\n\nFILE TO WRITE: {path}\n\nWHAT THIS FILE MUST CONTAIN:\n{instruction}\n\n"
            f"{context}"
        )
        if existing:
            prompt += f"\n\nCURRENT CONTENT OF {path} (rewrite it completely):\n{existing}"
        prompt += f"\n\nNow output the complete content of {path}."
        return self._with_retry(self.SYSTEM_FILE, prompt, path, lambda text: syntax_problem(path, text))

    def edit_range(self, path: str, start: int, end: int, instruction: str, goal: str) -> tuple[str, str]:
        source = self.workspace.read_text(path)
        lines = source.split("\n")
        if source.endswith("\n"):
            lines = lines[:-1]
        window_start = max(1, start - 30)
        window_end = min(len(lines), end + 30)
        numbered = "\n".join(f"{n:>4}| {lines[n - 1]}" for n in range(window_start, window_end + 1))
        selected = "\n".join(lines[start - 1 : end])
        prompt = (
            f"OVERALL GOAL:\n{goal}\n\nFILE: {path} (lines {window_start}-{window_end} shown for context)\n{numbered}\n\n"
            f"SELECTED LINES {start}-{end}:\n{selected}\n\nCHANGE TO MAKE:\n{instruction}\n\n"
            f"Output the new text that replaces lines {start}-{end}. Output only those lines."
        )

        def check(replacement: str) -> str:
            updated = lines[: start - 1] + replacement.rstrip("\n").split("\n") + lines[end:]
            return syntax_problem(path, "\n".join(updated) + "\n")

        def reindent(replacement: str) -> str:
            """Small models often drop the block's indentation; restore it."""

            def indent_of(block: list[str]) -> int:
                widths = [len(line) - len(line.lstrip(" ")) for line in block if line.strip()]
                return min(widths) if widths else 0

            wanted = indent_of(lines[start - 1 : end])
            new_lines = replacement.rstrip("\n").split("\n")
            have = indent_of(new_lines)
            if have >= wanted:
                return replacement
            pad = " " * (wanted - have)
            return "\n".join(pad + line if line.strip() else line for line in new_lines) + "\n"

        return self._with_retry(self.SYSTEM_EDIT, prompt, path, check, reindent)


class AgentLoop:
    SYSTEM = (
        "You are a careful software engineer working inside a project folder. You act through tools, one "
        "tool per reply. Reply with ONE JSON object: {\"thought\": \"short reasoning\", \"tool\": \"name\", "
        "plus that tool's arguments}.\n\nTOOLS:\n{tools}\n\nRULES:\n"
        "- Look before you change: read a file before editing it.\n"
        "- Make small, focused changes; one file per action.\n"
        "- After changing code, run the tests or the program to check the result.\n"
        "- If a result shows an error, read the code around the error and fix the cause.\n"
        "- Never claim something works unless a tool result showed it.\n"
        "- Call finish when the current task is done."
    )

    def __init__(
        self,
        workspace: Workspace,
        gateway: LLMGateway,
        *,
        emit: Emit,
        goal: str,
        context: str,
        test_command: list[str] | None = None,
        read_only: bool = False,
        max_steps: int = 14,
        is_cancelled: Callable[[], bool] = lambda: False,
    ) -> None:
        self.workspace = workspace
        self.gateway = gateway
        self.emit = emit
        self.goal = goal
        self.context = context
        self.test_command = test_command or []
        self.tools = READ_ONLY_TOOLS if read_only else TOOLS
        if not self.test_command:
            self.tools = [t for t in self.tools if t != "run_tests"]
        self.max_steps = max_steps
        self.is_cancelled = is_cancelled
        self.writer = CodeWriter(gateway, workspace)
        self.history: list[tuple[str, str]] = []
        self.recently_read: list[str] = []
        self.changed: list[str] = []

    # ---------------------------------------------------------------- prompt
    def _system(self) -> str:
        docs = "\n".join(f"- {TOOL_DOCS[name]}" for name in self.tools)
        return self.SYSTEM.replace("{tools}", docs)

    def _user(self, task: str) -> str:
        parts = [f"OVERALL GOAL:\n{self.goal}", f"CURRENT TASK:\n{task}", self.context]
        if self.history:
            older = self.history[:-1][-10:]
            if older:
                parts.append(
                    "EARLIER ACTIONS:\n"
                    + "\n".join(f"- {action} -> {truncate(result, 240).replace(chr(10), ' ')}" for action, result in older)
                )
            action, result = self.history[-1]
            parts.append(f"LAST ACTION: {action}\nRESULT:\n{truncate(result, 5000)}")
        else:
            parts.append("No actions yet. Start by looking at the relevant files.")
        steps_left = self.max_steps - len(self.history)
        parts.append(f"You have {steps_left} actions left for this task. Reply with the next action as JSON.")
        return "\n\n".join(parts)

    # ------------------------------------------------------------ validation
    def _validate(self, value: Any) -> dict:
        if not isinstance(value, dict):
            raise ValueError("the reply must be a JSON object")
        tool = str(value.get("tool", "")).strip()
        if tool not in self.tools:
            raise ValueError(f"tool must be one of {', '.join(self.tools)}")
        missing = [arg for arg in REQUIRED_ARGS.get(tool, []) if not str(value.get(arg, "") or "").strip()]
        if missing:
            raise ValueError(f"{tool} needs: {', '.join(missing)}")
        value["tool"] = tool
        return value

    @staticmethod
    def describe(action: dict) -> str:
        tool = action["tool"]
        args = []
        for key in ("path", "start_line", "end_line", "query", "command"):
            if action.get(key) not in (None, "", 0):
                args.append(f"{key}={action[key]!r}")
        if tool in {"write_file", "edit_file"} and action.get("instruction"):
            args.append(f"instruction={truncate(str(action['instruction']), 160)!r}")
        return f"{tool}({', '.join(args)})"

    # -------------------------------------------------------------- execute
    def _execute(self, action: dict) -> str:
        tool = action["tool"]
        ws = self.workspace
        path = str(action.get("path") or "").strip()
        if tool == "list_files":
            return ws.list_files(path)
        if tool == "read_file":
            result = ws.read_file(path, int(action.get("start_line") or 0), int(action.get("end_line") or 0))
            resolved = ws.rel(ws.resolve(path))
            if resolved in self.recently_read:
                self.recently_read.remove(resolved)
            self.recently_read.append(resolved)
            return result
        if tool == "search":
            return ws.search(str(action["query"]))
        if tool == "run_command":
            return ws.run(str(action["command"]), timeout=90).describe()
        if tool == "run_tests":
            return ws.run(self.test_command, timeout=300).describe()
        if tool == "delete_file":
            message = ws.delete_file(path)
            self._mark_changed(path)
            return message
        if tool == "write_file":
            return self._write(path, str(action["instruction"]))
        if tool == "edit_file":
            return self._edit(path, int(action.get("start_line") or 0), int(action.get("end_line") or 0), str(action["instruction"]))
        raise WorkspaceError(f"Unknown tool {tool}")

    def _mark_changed(self, path: str) -> None:
        relative = self.workspace.rel(self.workspace.resolve(path))
        if relative not in self.changed:
            self.changed.append(relative)

    def _related_context(self, path: str, instruction: str) -> str:
        """Contents of files the model just read or named, so new code fits the old."""
        wanted: list[str] = []
        files = self.workspace.files()
        for name in files:
            stem = name.rsplit("/", 1)[-1]
            if name != path and (name in instruction or stem in instruction):
                wanted.append(name)
        for name in reversed(self.recently_read):
            if name != path and name not in wanted:
                wanted.append(name)
        blocks, budget = [], 9000
        for name in wanted[:4]:
            text = self.workspace.read_text(name)
            if not text:
                continue
            snippet = truncate(text, min(budget, 4000))
            blocks.append(f"--- {name} ---\n{snippet}")
            budget -= len(snippet)
            if budget <= 500:
                break
        context = self.context
        if blocks:
            context += "\n\nRELATED FILES:\n" + "\n\n".join(blocks)
        return context

    def _report_change(self, path: str, before: str, message: str, problem: str) -> str:
        import difflib

        after = self.workspace.read_text(path)
        diff = "".join(
            difflib.unified_diff(
                before.splitlines(keepends=True), after.splitlines(keepends=True), fromfile=f"a/{path}", tofile=f"b/{path}"
            )
        )
        self.emit("file_changed", path=self.workspace.rel(self.workspace.resolve(path)), diff=diff)
        check = f"WARNING: syntax error remains at {problem}. Fix it next." if problem else "Syntax check: OK."
        return f"{message}\n{check}\nDiff:\n{truncate(diff, 3000) or '(no change)'}"

    def _write(self, path: str, instruction: str) -> str:
        target = self.workspace.resolve(path)
        before = target.read_text(encoding="utf-8") if target.is_file() else ""
        content, problem = self.writer.write_file(
            self.workspace.rel(target), instruction, self.goal, self._related_context(self.workspace.rel(target), instruction)
        )
        if not content.strip():
            raise WorkspaceError("The model produced an empty file; nothing was written.")
        message = self.workspace.write_file(path, content)
        self._mark_changed(path)
        return self._report_change(path, before, message, problem)

    def _edit(self, path: str, start: int, end: int, instruction: str) -> str:
        target = self.workspace.resolve(path)
        if not target.is_file():
            raise WorkspaceError(f"File not found: {path}. Use write_file to create it.")
        before = target.read_text(encoding="utf-8")
        total = len(before.splitlines())
        if not start and not end:
            if total > WHOLE_FILE_LIMIT:
                raise WorkspaceError(
                    f"{path} has {total} lines; give start_line and end_line for the part to change (read it first)."
                )
            return self._write(path, f"Apply this change and keep everything else as it is: {instruction}")
        if not start:
            start = end
        if not end or end < start:
            end = start
        if start > total + 1:
            raise WorkspaceError(f"{path} has only {total} lines; read it again to get the right line numbers.")
        end = min(end, total)
        replacement, problem = self.writer.edit_range(self.workspace.rel(target), start, end, instruction, self.goal)
        message = self.workspace.replace_lines(path, start, end, replacement)
        self._mark_changed(path)
        return self._report_change(path, before, message, problem)

    # ------------------------------------------------------------------ run
    def run(self, task: str) -> LoopResult:
        repeated: dict[str, int] = {}
        for step in range(1, self.max_steps + 1):
            if self.is_cancelled():
                raise Cancelled()
            try:
                action = self.gateway.complete_json(
                    self._system(), self._user(task), schema=action_schema(self.tools), validate=self._validate
                )
            except LLMGatewayError as error:
                self.emit("error", message=f"The model could not choose an action: {error}")
                return LoopResult(False, "", step - 1, list(self.changed), str(error))

            description = self.describe(action)
            self.emit("action", step=step, tool=action["tool"], description=description, thought=str(action.get("thought", ""))[:600])

            if action["tool"] == "finish":
                summary = str(action.get("summary", "")).strip()
                self.emit("observation", step=step, tool="finish", text=summary)
                return LoopResult(True, summary, step, list(self.changed))

            repeated[description] = repeated.get(description, 0) + 1
            try:
                observation = self._execute(action)
                if repeated[description] >= 3 and action["tool"] in {"read_file", "list_files", "search"}:
                    observation += (
                        "\nNOTE: you have run this exact action several times. Use what you already know: "
                        "change the code, run it, or finish."
                    )
            except WorkspaceError as error:
                observation = f"ERROR: {error}"
            except LLMGatewayError as error:
                observation = f"ERROR: the code could not be generated: {error}"
            except Exception as error:  # a tool bug must not kill the run
                observation = f"ERROR: {type(error).__name__}: {error}"
            self.emit("observation", step=step, tool=action["tool"], text=truncate(observation, 4000))
            self.history.append((description, observation))

        return LoopResult(False, "Stopped: used all actions for this task.", self.max_steps, list(self.changed))
