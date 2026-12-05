"""The tool-using loop, tuned for small local models.

Each turn the model picks exactly one action, as a small JSON object that
Ollama constrains with a schema. Code is never sent inside that JSON: when the
model wants to write or edit a file it only says *which* file and *what* should
change, and a second, plain-text request produces the code. Small models are
far better at writing code as plain text than at escaping it inside JSON.

Guardrails, each added after watching a 3B model fail live:

* An edit is refused until the file has been read in this loop.
* A change that would leave a syntax error is not written; the file stays as
  it was and the model is told why.
* Small files are always rewritten whole, with the target lines named, which
  avoids line-number and indentation mistakes. A rewrite that silently drops
  existing functions or classes is refused.
* Test files that came with the user's project can be protected, so a fix
  cannot "pass" by weakening the tests.
* Repeating a failed edit triggers a hint to change approach.
* Optionally the tests run after each successful edit, and the loop stops as
  soon as they pass.
"""

from __future__ import annotations

import ast
import difflib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from agent.engine.workspace import CommandResult, Workspace, WorkspaceError, truncate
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
        'write_file {"path", "instruction"}: create a new file, or rewrite a file completely. '
        "In instruction, describe exactly what the file must contain (functions, behaviour, error cases); "
        "the code is written for you in the next step."
    ),
    "edit_file": (
        'edit_file {"path", "start_line", "end_line", "instruction"}: change part of a file you have read. '
        "Give the line range to change and describe in plain words what the new code must do."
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

WHOLE_FILE_LIMIT = 160  # lines; files up to this size are always rewritten whole
REMOVAL_WORDS = ("remove", "delete", "rename", "drop", "replace", "merge", "move")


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


class EditRejected(WorkspaceError):
    """A proposed change was refused; the file was left unchanged."""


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


def top_level_names(path: str, content: str) -> set[str]:
    if not path.endswith(".py"):
        return set()
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return set()
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
            if isinstance(node, ast.ClassDef):
                names.update(
                    f"{node.name}.{item.name}"
                    for item in node.body
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                )
    return names


class CodeWriter:
    """Produces file contents with a plain-text model request, retrying on syntax errors."""

    SYSTEM_FILE = (
        "You write complete source files for a software project. Output ONLY the full file content: no "
        "explanations, no Markdown fences, no line numbers. The instruction describes the change in words and "
        "may contain rough code; turn it into correct, properly formatted, multi-line code. Use only the "
        "standard library and the project's declared dependencies. Write working code, not placeholders."
    )
    SYSTEM_EDIT = (
        "You change part of a source file. Output ONLY the new lines that replace the selected lines: no "
        "explanations, no Markdown fences, no line numbers. Keep the surrounding indentation."
    )

    def __init__(self, gateway: LLMGateway, workspace: Workspace) -> None:
        self.gateway = gateway
        self.workspace = workspace

    def _with_retry(
        self,
        system: str,
        prompt: str,
        validate_full: Callable[[str], str],
        repair: Callable[[str], str] | None = None,
    ) -> tuple[str, str]:
        text = _strip_line_numbers(self.gateway.complete_code(system, prompt))
        problem = validate_full(text)
        if problem and repair:
            repaired = repair(text)
            if repaired != text and not validate_full(repaired):
                return repaired, ""
        for _ in range(2):
            if not problem:
                break
            retry = (
                prompt
                + f"\n\nYOUR PREVIOUS ANSWER:\n{text}\n\nIt has a syntax error ({problem}). "
                "Output the corrected text only."
            )
            try:
                second = _strip_line_numbers(self.gateway.complete_code(system, retry))
            except LLMGatewayError:
                break
            second_problem = validate_full(second)
            if repair and second_problem:
                repaired = repair(second)
                if not validate_full(repaired):
                    second, second_problem = repaired, ""
            text, problem = second, second_problem
        return text, problem

    def write_file(self, path: str, instruction: str, brief: str, context: str) -> tuple[str, str]:
        existing = self.workspace.read_text(path) if (self.workspace.root / path).is_file() else ""
        prompt = f"{brief}\n\nFILE TO WRITE: {path}\n\nINSTRUCTION FOR THIS FILE:\n{instruction}\n\n{context}"
        if existing:
            prompt += (
                f"\n\nCURRENT CONTENT OF {path}:\n{existing}\n\nOutput the complete new content of {path}: "
                "apply the instruction and keep every other part of the file unchanged."
            )
        else:
            prompt += f"\n\nNow output the complete content of {path}."
        return self._with_retry(self.SYSTEM_FILE, prompt, lambda text: syntax_problem(path, text))

    def edit_range(self, path: str, start: int, end: int, instruction: str, brief: str) -> tuple[str, str]:
        source = self.workspace.read_text(path)
        lines = source.split("\n")
        if source.endswith("\n"):
            lines = lines[:-1]
        window_start = max(1, start - 30)
        window_end = min(len(lines), end + 30)
        numbered = "\n".join(f"{n:>4}| {lines[n - 1]}" for n in range(window_start, window_end + 1))
        selected = "\n".join(lines[start - 1 : end])
        prompt = (
            f"{brief}\n\nFILE: {path} (lines {window_start}-{window_end} shown for context)\n{numbered}\n\n"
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

        return self._with_retry(self.SYSTEM_EDIT, prompt, check, reindent)


class AgentLoop:
    SYSTEM = (
        "You are a careful software engineer working inside a project folder. You act through tools, one "
        "tool per reply. Reply with ONE JSON object: {\"thought\": \"short reasoning\", \"tool\": \"name\", "
        "plus that tool's arguments}.\n\nTOOLS:\n{tools}\n\nRULES:\n"
        "- Read a file before editing it.\n"
        "- Make small, focused changes; one file per action.\n"
        "- Describe changes in plain words in instruction; you do not need to write the code yourself.\n"
        "- After changing code, run the tests or the program to check the result.\n"
        "- If a result shows an error, read the code at the error and fix the cause, not the symptom.\n"
        "- If the same change keeps failing, try a different approach.\n"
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
        protected_paths: set[str] | None = None,
        check_after_edit: bool = False,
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
        self.protected = protected_paths or set()
        self.check_after_edit = check_after_edit and bool(self.test_command)
        self.is_cancelled = is_cancelled
        self.writer = CodeWriter(gateway, workspace)
        self.history: list[tuple[str, str]] = []
        self.recently_read: list[str] = []
        self.changed: list[str] = []
        self.failed_edits: dict[str, int] = {}
        self.task = ""
        self.tests_now_pass = False

    # ---------------------------------------------------------------- prompt
    def _system(self) -> str:
        docs = "\n".join(f"- {TOOL_DOCS[name]}" for name in self.tools)
        return self.SYSTEM.replace("{tools}", docs)

    def _user(self) -> str:
        parts = [f"OVERALL GOAL:\n{self.goal}", f"CURRENT TASK:\n{self.task}", self.context]
        if self.protected:
            parts.append("PROTECTED (read-only) FILES: " + ", ".join(sorted(self.protected)))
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
            parts.append("No actions yet. Start by reading the relevant files.")
        steps_left = self.max_steps - len(self.history)
        parts.append(f"You have {steps_left} actions left for this task. Reply with the next action as JSON.")
        return "\n\n".join(parts)

    def _brief(self) -> str:
        """What the code writer needs to know about the bigger picture."""
        return f"OVERALL GOAL:\n{self.goal}\n\nCURRENT TASK:\n{truncate(self.task, 3500)}"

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
            self._mark_read(ws.rel(ws.resolve(path)))
            return result
        if tool == "search":
            return ws.search(str(action["query"]))
        if tool == "run_command":
            return ws.run(str(action["command"]), timeout=90).describe()
        if tool == "run_tests":
            result = ws.run(self.test_command, timeout=300)
            if result.ok:
                self.tests_now_pass = True
            return result.describe()
        if tool == "delete_file":
            self._guard(path)
            message = ws.delete_file(path)
            self._mark_changed(path)
            return message
        if tool == "write_file":
            return self._write(path, str(action["instruction"]))
        if tool == "edit_file":
            return self._edit(path, int(action.get("start_line") or 0), int(action.get("end_line") or 0), str(action["instruction"]))
        raise WorkspaceError(f"Unknown tool {tool}")

    def _mark_read(self, relative: str) -> None:
        if relative in self.recently_read:
            self.recently_read.remove(relative)
        self.recently_read.append(relative)

    def _mark_changed(self, path: str) -> None:
        relative = self.workspace.rel(self.workspace.resolve(path))
        if relative not in self.changed:
            self.changed.append(relative)
        self._mark_read(relative)  # the model saw the diff; it may edit again

    def _guard(self, path: str) -> str:
        relative = self.workspace.rel(self.workspace.resolve(path))
        if relative in self.protected:
            raise EditRejected(
                f"{relative} is a protected test file from your project. The tests define the expected behaviour: "
                "change the code under test so they pass."
            )
        return relative

    def _related_context(self, path: str, instruction: str) -> str:
        """Contents of files the model just read or named, so new code fits the old."""
        wanted: list[str] = []
        for name in self.workspace.files():
            stem = name.rsplit("/", 1)[-1]
            if name != path and (name in instruction or stem in instruction or name in self.task):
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

    def _commit_change(self, relative: str, before: str, after: str, problem: str, message: str) -> str:
        """Write a proposed new content if it is safe, else explain why not."""
        if not after.strip():
            raise EditRejected("The generated content was empty, so nothing was written.")
        if problem:
            raise EditRejected(
                f"The change was NOT applied: it would leave a syntax error ({problem}). {relative} is unchanged. "
                "Describe the change more precisely, or rewrite the whole file with write_file."
            )
        if before and relative.endswith(".py"):
            lost = top_level_names(relative, before) - top_level_names(relative, after)
            asked = any(word in self.task.lower() + message.lower() for word in REMOVAL_WORDS)
            if lost and not asked:
                raise EditRejected(
                    f"The change was NOT applied: it would remove {', '.join(sorted(lost))} from {relative}. "
                    "Keep the existing code, or say explicitly in instruction that it must be removed."
                )
        if before and not relative.endswith(".py"):
            old_lines, new_lines = len(before.splitlines()), len(after.splitlines())
            asked = any(word in self.task.lower() + message.lower() for word in REMOVAL_WORDS)
            if old_lines >= 6 and new_lines < old_lines // 2 and not asked:
                raise EditRejected(
                    f"The change was NOT applied: it would shrink {relative} from {old_lines} to {new_lines} lines. "
                    "Keep the existing content and add to it, or say explicitly what must be removed."
                )
        if after == before:
            raise EditRejected(f"The generated content is identical to the current {relative}; nothing changed.")
        self.workspace.write_file(relative, after)
        self._mark_changed(relative)
        diff = "".join(
            difflib.unified_diff(
                before.splitlines(keepends=True), after.splitlines(keepends=True), fromfile=f"a/{relative}", tofile=f"b/{relative}"
            )
        )
        self.emit("file_changed", path=relative, diff=diff)
        self.failed_edits.pop(relative, None)
        observation = f"{'Updated' if before else 'Created'} {relative}. Syntax check: OK.\nDiff:\n{truncate(diff, 3000)}"
        if self.check_after_edit:
            result: CommandResult = self.workspace.run(self.test_command, timeout=300)
            self.tests_now_pass = result.ok
            verdict = "ALL TESTS PASS" if result.ok else "Tests still fail"
            observation += f"\n\nTests after this change: {verdict}.\n{truncate(result.output, 2500)}"
        return observation

    def _write(self, path: str, instruction: str) -> str:
        relative = self._guard(path)
        target = self.workspace.resolve(path)
        if target.is_file() and relative not in self.recently_read and relative not in self.changed:
            raise EditRejected(f"Read {relative} before rewriting it, so the existing code is kept.")
        before = target.read_text(encoding="utf-8") if target.is_file() else ""
        content, problem = self.writer.write_file(relative, instruction, self._brief(), self._related_context(relative, instruction))
        return self._commit_change(relative, before, content, problem, instruction)

    def _edit(self, path: str, start: int, end: int, instruction: str) -> str:
        relative = self._guard(path)
        target = self.workspace.resolve(path)
        if not target.is_file():
            raise WorkspaceError(f"File not found: {path}. Use write_file to create it.")
        if relative not in self.recently_read and relative not in self.changed:
            raise EditRejected(f"Read {relative} first (read_file), so the edit is based on its real content.")
        before = target.read_text(encoding="utf-8")
        total = len(before.splitlines())
        if total <= WHOLE_FILE_LIMIT:
            where = f" (the change is at lines {start}-{end or start})" if start else ""
            content, problem = self.writer.write_file(
                relative, f"{instruction}{where}", self._brief(), self._related_context(relative, instruction)
            )
            return self._commit_change(relative, before, content, problem, instruction)
        if not start and not end:
            raise WorkspaceError(f"{relative} has {total} lines; give start_line and end_line for the part to change.")
        start = start or end
        end = max(end, start)
        if start > total:
            raise WorkspaceError(f"{relative} has only {total} lines; read it again to get the right line numbers.")
        end = min(end, total)
        replacement, problem = self.writer.edit_range(relative, start, end, instruction, self._brief())
        lines = before.split("\n")[:total]
        new_lines = replacement.rstrip("\n").split("\n") if replacement.strip() else []
        after = "\n".join(lines[: start - 1] + new_lines + lines[end:]) + "\n"
        return self._commit_change(relative, before, after, problem, instruction)

    # ------------------------------------------------------------------ run
    def run(self, task: str, *, stop_when_tests_pass: bool = False) -> LoopResult:
        self.task = task
        repeated: dict[str, int] = {}
        unchanged: dict[str, int] = {}
        for step in range(1, self.max_steps + 1):
            if self.is_cancelled():
                raise Cancelled()
            try:
                action = self.gateway.complete_json(
                    self._system(), self._user(), schema=action_schema(self.tools), validate=self._validate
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
            except EditRejected as error:
                path = str(action.get("path") or "")
                if "is identical to the current" in str(error):
                    # Regenerating the file gives back what is already there: the change is in place.
                    unchanged[path] = unchanged.get(path, 0) + 1
                    if unchanged[path] >= 2:
                        summary = f"{path} already contains this change (regenerating it twice gave identical content)."
                        self.emit("observation", step=step, tool=action["tool"], text=f"REJECTED: {error}")
                        self.emit("log", message=summary)
                        return LoopResult(True, summary, step, list(self.changed))
                self.failed_edits[path] = self.failed_edits.get(path, 0) + 1
                observation = f"REJECTED: {error}"
                if self.failed_edits[path] >= 2:
                    observation += (
                        "\nThis has failed more than once. Change approach: re-read the file, then describe the "
                        "complete intended behaviour in one write_file instruction."
                    )
            except WorkspaceError as error:
                observation = f"ERROR: {error}"
            except LLMGatewayError as error:
                observation = f"ERROR: the code could not be generated: {error}"
            except Exception as error:  # a tool bug must not kill the run
                observation = f"ERROR: {type(error).__name__}: {error}"
            self.emit("observation", step=step, tool=action["tool"], text=truncate(observation, 4000))
            self.history.append((description, observation))

            if stop_when_tests_pass and self.tests_now_pass and action["tool"] in {"write_file", "edit_file", "run_tests"}:
                summary = "The tests pass after the last change."
                self.emit("log", message=summary)
                return LoopResult(True, summary, step, list(self.changed))

        return LoopResult(False, "Stopped: used all actions for this task.", self.max_steps, list(self.changed))
