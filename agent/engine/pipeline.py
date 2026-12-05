"""The run pipeline as a LangGraph graph.

    intake -> plan -> execute -> verify -> (fix -> verify)* -> review -> approval -> apply -> finalize

Modes:
    create  build a new project in an empty folder
    modify  change an existing project as instructed
    run     run an existing project and fix it until it runs and its tests pass
    ask     answer a question about a project (read-only, no approval)

Graph state holds only plain data so it can be checkpointed. Live objects (the
event emitter, the cancel flag, the model gateway) live in a ``RunContext`` that
nodes look up by run id.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph
from langgraph.types import interrupt

from agent.engine.agent_loop import AgentLoop, Cancelled
from agent.engine.builder import build_project, plan_files, step_label
from agent.engine.project_info import ProjectInfo, detect, repo_map
from agent.engine.verify import failure_report, verify
from agent.engine.workspace import Workspace, truncate
from agent.llm_gateway import LLMGateway, LLMGatewayError

MODES = ("create", "modify", "run", "ask")


class RunState(TypedDict, total=False):
    run_id: str
    mode: str
    instruction: str
    target: str
    staging: str
    backup_dir: str
    max_fix_rounds: int
    info: dict
    plan: list[str]
    file_plan: list[dict]
    step_results: list[dict]
    verification: dict
    fix_rounds: int
    review: str
    changes: list[dict]
    decision: dict
    applied: dict
    answer: str
    status: str
    summary: str


@dataclass
class RunContext:
    emit: Callable[..., None]
    gateway: LLMGateway
    cancel_event: threading.Event = field(default_factory=threading.Event)

    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()


_CONTEXTS: dict[str, RunContext] = {}


def register_context(run_id: str, context: RunContext) -> None:
    _CONTEXTS[run_id] = context


def release_context(run_id: str) -> None:
    _CONTEXTS.pop(run_id, None)


def _ctx(state: RunState) -> RunContext:
    return _CONTEXTS[state["run_id"]]


def _workspace(state: RunState) -> Workspace:
    return Workspace(state["target"], state["staging"])


def _check_cancel(state: RunState) -> None:
    if _ctx(state).is_cancelled():
        raise Cancelled()


def _context_block(workspace: Workspace, info: ProjectInfo) -> str:
    lines = [f"PROJECT FILES:\n{repo_map(workspace)}"]
    if info.test_command:
        lines.append(f"TEST COMMAND: {' '.join(info.test_command)}")
    if info.run_command:
        lines.append(f"RUN COMMAND: {' '.join(info.run_command)}")
    lines.extend(f"NOTE: {note}" for note in info.notes)
    return "\n".join(lines)


# --------------------------------------------------------------------- nodes
def intake_node(state: RunState) -> RunState:
    ctx = _ctx(state)
    ctx.emit("phase", phase="intake", message="Copying the project into a private working folder")
    target = Path(state["target"])
    if state["mode"] in {"modify", "run", "ask"} and not target.is_dir():
        raise FileNotFoundError(f"Project folder does not exist: {target}")
    workspace = Workspace.create(target, state["staging"])
    info = detect(workspace)
    ctx.emit(
        "project_info",
        files=info.file_count,
        languages=info.languages,
        test_command=" ".join(info.test_command),
        run_command=" ".join(info.run_command),
        python=workspace.python,
        notes=info.notes,
    )
    return {"info": info.to_dict(), "fix_rounds": 0, "step_results": []}


PLAN_SYSTEM = (
    "You plan work for a junior engineer who can do one small task at a time. Break the request into 1 to 6 "
    "short, concrete tasks in execution order. Each task should touch one or two files and say which. "
    "Do not include tasks for installing tools or asking questions. Reply with JSON: {\"steps\": [\"...\"]}."
)


def _validate_plan(value: Any) -> list[str]:
    steps = value.get("steps") if isinstance(value, dict) else None
    if not isinstance(steps, list):
        raise ValueError('expected {"steps": [list of strings]}')
    cleaned = [str(step).strip() for step in steps if str(step).strip()]
    if not cleaned:
        raise ValueError("the steps list is empty")
    return cleaned[:8]


def plan_node(state: RunState) -> RunState:
    _check_cancel(state)
    ctx = _ctx(state)
    ctx.emit("phase", phase="plan", message="Planning small steps")
    workspace = _workspace(state)
    info = ProjectInfo(**state["info"])
    if state["mode"] == "create":
        try:
            files = plan_files(ctx.gateway, state["instruction"])
        except LLMGatewayError as error:
            ctx.emit("error", message=f"Planning the files failed, working from the request as one task: {error}")
            ctx.emit("plan", steps=[state["instruction"]])
            return {"plan": [state["instruction"]], "file_plan": []}
        steps = [step_label(item) for item in files]
        ctx.emit("plan", steps=steps, files=files)
        return {"plan": steps, "file_plan": files}
    extra = "This is an EXISTING project. Change only what the request needs; reuse existing code."
    user = f"REQUEST:\n{state['instruction']}\n\n{extra}\n\n{_context_block(workspace, info)}"
    try:
        steps = ctx.gateway.complete_json(
            PLAN_SYSTEM,
            user,
            schema={
                "type": "object",
                "properties": {"steps": {"type": "array", "items": {"type": "string"}}},
                "required": ["steps"],
            },
            validate=_validate_plan,
        )
    except LLMGatewayError as error:
        ctx.emit("error", message=f"Planning failed, working from the request as one task: {error}")
        steps = [state["instruction"]]
    ctx.emit("plan", steps=steps)
    return {"plan": steps}


def execute_node(state: RunState) -> RunState:
    ctx = _ctx(state)
    workspace = _workspace(state)
    info = ProjectInfo(**state["info"])
    if state["mode"] == "create" and state.get("file_plan"):
        ctx.emit("phase", phase="execute", message="Writing the project, one file at a time")
        results = build_project(
            workspace,
            ctx.gateway,
            instruction=state["instruction"],
            plan=state["file_plan"],
            emit=ctx.emit,
            is_cancelled=ctx.is_cancelled,
        )
        return {"step_results": results, "info": detect(workspace).to_dict()}
    results: list[dict] = []
    for index, step in enumerate(state.get("plan", []), start=1):
        _check_cancel(state)
        ctx.emit("step_start", index=index, total=len(state["plan"]), task=step)
        done = "\n".join(f"- {r['task']}: {r['summary'] or 'not finished'}" for r in results)
        context = _context_block(workspace, info)
        if done:
            context += f"\n\nTASKS ALREADY DONE:\n{done}"
        loop = AgentLoop(
            workspace,
            ctx.gateway,
            emit=ctx.emit,
            goal=state["instruction"],
            context=context,
            test_command=info.test_command,
            max_steps=14,
            is_cancelled=ctx.is_cancelled,
        )
        outcome = loop.run(step)
        results.append(
            {"task": step, "finished": outcome.finished, "summary": outcome.summary, "changed": outcome.changed_files}
        )
        ctx.emit("step_end", index=index, finished=outcome.finished, summary=outcome.summary, changed=outcome.changed_files)
        # Re-detect: the step may have created tests or an entry point.
        info = detect(workspace)
    return {"step_results": results, "info": info.to_dict()}


def verify_node(state: RunState) -> RunState:
    _check_cancel(state)
    ctx = _ctx(state)
    ctx.emit("phase", phase="verify", message="Running checks")
    workspace = _workspace(state)
    info = detect(workspace)
    result = verify(workspace, info)
    ctx.emit("verification", passed=result["passed"], checks=result["checks"], round=state.get("fix_rounds", 0))
    return {"verification": result, "info": info.to_dict()}


_TEST_FILE = re.compile(r"(^|/)(tests?/|test_[^/]*\.py$|[^/]*_test\.py$|[^/]*\.(test|spec)\.[jt]sx?$)")
_EDIT_TESTS = re.compile(r"\b(update|change|edit|rewrite|modify|correct|adjust)\b[^.]{0,30}\btests?\b|\btests?\b[^.]{0,20}\b(is|are) wrong\b", re.I)


def protected_tests(state: RunState) -> set[str]:
    """Test files that came with the user's project, unless the request is about changing tests.

    A fix must not "pass" by weakening the user's tests. Tests the agent wrote
    during this run are not protected.
    """
    target = Path(state["target"])
    if not target.is_dir() or _EDIT_TESTS.search(state["instruction"]):
        return set()
    original = Workspace(target, target)
    return {path for path in original.files() if _TEST_FILE.search(path)}


def fix_node(state: RunState) -> RunState:
    _check_cancel(state)
    ctx = _ctx(state)
    rounds = state.get("fix_rounds", 0) + 1
    ctx.emit("phase", phase="fix", message=f"Fixing failed checks (round {rounds} of {state.get('max_fix_rounds', 4)})")
    workspace = _workspace(state)
    info = ProjectInfo(**state["info"])
    report = failure_report(workspace, state["verification"])
    protected = protected_tests(state)
    task = (
        "The checks below FAILED. Read the failing code, find the cause and fix it with small edits. "
        "Fix the code under test so the tests pass"
        + (" (the project's own test files are read-only)." if protected else ".")
        + "\n\n"
        + report
    )
    loop = AgentLoop(
        workspace,
        ctx.gateway,
        emit=ctx.emit,
        goal=state["instruction"],
        context=_context_block(workspace, info),
        test_command=info.test_command,
        max_steps=16,
        protected_paths=protected,
        check_after_edit=True,
        is_cancelled=ctx.is_cancelled,
    )
    outcome = loop.run(task, stop_when_tests_pass=True)
    ctx.emit("step_end", index=0, finished=outcome.finished, summary=outcome.summary, changed=outcome.changed_files)
    return {"fix_rounds": rounds}


def route_after_verify(state: RunState) -> str:
    if state["verification"]["passed"]:
        return "review"
    if state.get("fix_rounds", 0) < state.get("max_fix_rounds", 4):
        return "fix"
    return "review"


def answer_node(state: RunState) -> RunState:
    ctx = _ctx(state)
    ctx.emit("phase", phase="answer", message="Reading the project to answer")
    workspace = _workspace(state)
    info = ProjectInfo(**state["info"])
    loop = AgentLoop(
        workspace,
        ctx.gateway,
        emit=ctx.emit,
        goal=state["instruction"],
        context=_context_block(workspace, info),
        test_command=info.test_command,
        read_only=True,
        max_steps=12,
        is_cancelled=ctx.is_cancelled,
    )
    outcome = loop.run(
        "Answer the question. Read the relevant files first. Put the full answer in finish.summary and "
        "name the files it is based on."
    )
    answer = outcome.summary or "I could not reach an answer within the step budget."
    ctx.emit("answer", text=answer)
    return {"answer": answer}


REVIEW_SYSTEM = (
    "You review a code change. In 3 to 6 short bullet points, say what changed and point out anything that "
    "looks wrong, risky or unrelated to the request. Base every point on the diff. Plain text only."
)


def review_node(state: RunState) -> RunState:
    _check_cancel(state)
    ctx = _ctx(state)
    ctx.emit("phase", phase="review", message="Preparing the change set for your review")
    workspace = _workspace(state)
    changes = workspace.changes()
    summary = [{"path": c["path"], "status": c["status"]} for c in changes]
    review = ""
    if changes:
        diff_text = truncate("".join(c["diff"] for c in changes), 12000)
        try:
            review = ctx.gateway.complete_text(
                REVIEW_SYSTEM, f"REQUEST:\n{state['instruction']}\n\nDIFF:\n{diff_text}", num_predict=600
            ).strip()
        except LLMGatewayError as error:
            review = f"(The automatic review could not run: {error})"
    ctx.emit("changes", files=summary, review=review)
    return {"changes": summary, "review": review}


def route_after_review(state: RunState) -> str:
    return "approval" if state.get("changes") else "finalize"


def approval_node(state: RunState) -> RunState:
    decision = interrupt(
        {
            "files": state.get("changes", []),
            "verification_passed": state.get("verification", {}).get("passed"),
        }
    )
    if not isinstance(decision, dict):
        decision = {"approved": bool(decision)}
    return {"decision": decision}


def route_after_approval(state: RunState) -> str:
    return "apply" if state.get("decision", {}).get("approved") else "finalize"


def apply_node(state: RunState) -> RunState:
    ctx = _ctx(state)
    workspace = _workspace(state)
    files = state["decision"].get("files")
    applied = workspace.apply(files, state["backup_dir"])
    ctx.emit(
        "applied",
        files=applied["applied"],
        backups=applied["backups"],
        conflicts=applied["conflicts"],
        backup_dir=applied["backup_dir"],
    )
    return {"applied": applied}


def finalize_node(state: RunState) -> RunState:
    ctx = _ctx(state)
    mode = state["mode"]
    verification = state.get("verification") or {}
    passed = verification.get("passed")
    if mode == "ask":
        status, summary = "completed", state.get("answer", "")
    elif not state.get("changes"):
        if passed:
            status, summary = "completed", "All checks pass. No changes were needed."
        else:
            status, summary = "failed", "The checks still fail and the agent made no changes."
    elif not state.get("decision", {}).get("approved"):
        status, summary = "rejected", "You rejected the changes; your project was not modified."
    else:
        applied = state.get("applied", {}).get("applied", [])
        status = "completed" if passed else "completed_with_failures"
        conflicts = state.get("applied", {}).get("conflicts", [])
        summary = f"Applied {len(applied)} file(s) to {state['target']}." + (
            "" if passed else " Some checks were still failing when you approved."
        )
        if conflicts:
            status = "completed_with_failures"
            summary += (
                f" Skipped {len(conflicts)} file(s) that changed in your folder while the agent worked: "
                + ", ".join(conflicts)
                + ". Their new versions are still in the run's working copy."
            )
    ctx.emit("done", status=status, summary=summary)
    return {"status": status, "summary": summary}


# --------------------------------------------------------------------- graph
def _route_after_intake(state: RunState) -> str:
    return {"ask": "answer", "run": "verify"}.get(state["mode"], "plan")


def build_graph():
    graph = StateGraph(RunState)
    for name, node in [
        ("intake", intake_node),
        ("plan", plan_node),
        ("execute", execute_node),
        ("verify", verify_node),
        ("fix", fix_node),
        ("answer", answer_node),
        ("review", review_node),
        ("approval", approval_node),
        ("apply", apply_node),
        ("finalize", finalize_node),
    ]:
        graph.add_node(name, node)
    graph.set_entry_point("intake")
    graph.add_conditional_edges("intake", _route_after_intake, {"plan": "plan", "verify": "verify", "answer": "answer"})
    graph.add_edge("plan", "execute")
    graph.add_edge("execute", "verify")
    graph.add_conditional_edges("verify", route_after_verify, {"fix": "fix", "review": "review"})
    graph.add_edge("fix", "verify")
    graph.add_edge("answer", "finalize")
    graph.add_conditional_edges("review", route_after_review, {"approval": "approval", "finalize": "finalize"})
    graph.add_conditional_edges("approval", route_after_approval, {"apply": "apply", "finalize": "finalize"})
    graph.add_edge("apply", "finalize")
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=MemorySaver())
