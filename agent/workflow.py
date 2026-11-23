from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph
from langgraph.types import interrupt

from agent.agents.coding_agent import CodingAgent, ProjectCodeGenerationError
from agent.agents.planner_agent import PlannerAgent
from agent.agents.research_agent import ResearchAgent
from agent.agents.reviewer_agent import ReviewerAgent
from agent.agents.file_editor import ALLOWED_FILE_TYPES
from agent.project_generator import (
    DebugAgent,
    FinalReport,
    ProjectGenerator,
    ProjectSpec,
    RequestAnalyzer,
    validate_generated_project,
)
from agent.workflow_state import WorkflowState, validate_status


def _read_source(project_root: str | Path, source_file: str) -> str:
    path = (Path(project_root) / source_file).resolve()
    return path.read_text(encoding="utf-8")


def _safe_review_text(review: str) -> str:
    return (review or "").upper()


def planner_node(state: dict) -> dict:
    plan = PlannerAgent().create_plan(state["task"])
    return {**state, "plan": plan, "status": validate_status("planner_complete")}


def research_node(state: dict) -> dict:
    existing_code = _read_source(state["project_root"], state["source_file"])
    research = ResearchAgent().research(
        state["task"],
        existing_code,
    )
    return {**state, "existing_code": existing_code, "research": research, "status": validate_status("research_complete")}


def coding_node(state: dict) -> dict:
    proposal = CodingAgent().generate_solution(
        state["task"],
        state["existing_code"],
        state["research"],
    )
    return {**state, "proposal": proposal, "status": validate_status("coding_complete")}


def reviewer_node(state: dict) -> dict:
    review = ReviewerAgent().review_solution(
        state["task"],
        state["existing_code"],
        state["research"],
        state["proposal"],
    )
    return {**state, "review": review, "status": validate_status("review_complete")}


def request_analyzer_node(state: dict) -> dict:
    spec = RequestAnalyzer().analyze(state["task"])
    if state.get("project_name"):
        spec.name = state["project_name"]
    existing_files: dict[str, str] = {}
    if state.get("project_mode") == "Modify existing project":
        target_project_dir = state.get("target_project_dir")
        if not target_project_dir:
            raise ValueError("Target project directory is required in modify mode.")
        project_dir = Path(target_project_dir).resolve()
        if not project_dir.is_dir():
            raise FileNotFoundError(f"Existing project directory does not exist: {project_dir}")
        ignored = {".git", ".venv", "venv", "__pycache__", "node_modules"}
        for path in sorted(project_dir.rglob("*")):
            if not path.is_file() or any(part in ignored for part in path.relative_to(project_dir).parts):
                continue
            resolved = path.resolve()
            if not resolved.is_relative_to(project_dir) or path.suffix.lower() not in ALLOWED_FILE_TYPES:
                continue
            relative_path = path.relative_to(project_dir).as_posix()
            existing_files[relative_path] = path.read_text(encoding="utf-8")
        if existing_files:
            spec.files = existing_files
            spec.required_files = sorted(set(spec.required_files) | set(existing_files))
    return {
        **state,
        "project_spec": spec.to_dict(),
        "existing_project_files": existing_files,
        "project_name": spec.name,
        "status": "request_analyzed",
    }


def project_planner_node(state: dict) -> dict:
    project_spec = state["project_spec"]
    plan = PlannerAgent().create_project_plan(
        state["task"],
        project_spec.get("required_files", []),
        project_spec.get("acceptance_criteria", []),
    )
    return {
        **state,
        "plan": plan,
        "file_plan": project_spec.get("required_files", []),
        "status": "project_plan_ready",
    }


def project_research_node(state: dict) -> dict:
    project_spec = state.get("project_spec") or RequestAnalyzer().analyze(state["task"]).to_dict()
    project_root = state.get("target_project_dir") or state.get("project_root") or "."
    source_file = state.get("source_file") or "README.md"
    source_path = (Path(project_root) / source_file).resolve()
    existing_files = state.get("existing_project_files") or project_spec.get("files", {})
    if existing_files:
        existing_code = "\n".join(
            f"{name}\n{content}" for name, content in existing_files.items()
        )
    elif source_path.is_file():
        existing_code = _read_source(project_root, source_file)
    else:
        existing_code = ""
    if not existing_code.strip():
        existing_code = (
            "New project requirements:\n"
            + json.dumps(
                {
                    "required_files": project_spec.get("required_files", []),
                    "acceptance_criteria": project_spec.get("acceptance_criteria", []),
                },
                indent=2,
            )
        )
    research = ResearchAgent().research(state["task"], existing_code)
    return {**state, "research": research, "existing_code": existing_code, "status": "project_research_complete"}


def project_coding_node(state: dict) -> dict:
    project_spec = state.get("project_spec")
    if not project_spec:
        raise ValueError("Project spec is required before coding.")
    generation_error = ""
    try:
        files = CodingAgent().generate_project_files(
            state["task"],
            project_spec,
            state.get("plan", []),
            state.get("research", ""),
            existing_files=state.get("existing_project_files") or project_spec.get("files", {}),
            review_feedback=state.get("review_result"),
        )
    except ProjectCodeGenerationError as error:
        files = {}
        generation_error = str(error)
    updated_spec = {**project_spec, "files": files}
    return {
        **state,
        "project_files": files,
        "project_spec": updated_spec,
        "code_manifest": {"files": sorted(files)},
        "code_generated": bool(files),
        "code_generation_error": generation_error,
        "status": "project_coding_complete",
    }


def project_reviewer_node(state: dict) -> dict:
    project_spec = state.get("project_spec")
    files = state.get("project_files") or {}
    deterministic_review = validate_generated_project(state["task"], project_spec, files)
    if state.get("code_generation_error"):
        error = state["code_generation_error"]
        deterministic_review["missing_requirements"].append(error)
        deterministic_review["findings"].append(error)
    if files:
        review_result = ReviewerAgent().review_project(
            state["task"],
            project_spec,
            files,
            deterministic_review,
        )
    else:
        review_result = {
            "passed": False,
            "verdict": "NEEDS CHANGES",
            "missing_requirements": list(deterministic_review["missing_requirements"]),
            "findings": list(deterministic_review["findings"]),
        }
    if not deterministic_review["passed"]:
        review_result = {
            **review_result,
            "passed": False,
            "verdict": "NEEDS CHANGES",
            "missing_requirements": list(
                dict.fromkeys(
                    [
                        *review_result.get("missing_requirements", []),
                        *deterministic_review["missing_requirements"],
                    ]
                )
            ),
            "findings": list(
                dict.fromkeys(
                    [
                        *review_result.get("findings", []),
                        *deterministic_review["findings"],
                    ]
                )
            ),
        }
    review_text = "\n".join(
        [
            f"Verdict: {review_result['verdict']}",
            *(
                f"Missing requirement: {item}"
                for item in review_result.get("missing_requirements", [])
            ),
            *(f"Finding: {item}" for item in review_result.get("findings", [])),
        ]
    )
    return {
        **state,
        "review": review_text,
        "review_result": review_result,
        "review_passed": review_result["passed"],
        "status": "project_review_complete",
    }


def prepare_project_repair_node(state: dict) -> dict:
    attempt = int(state.get("repair_attempts", 0)) + 1
    return {
        **state,
        "repair_attempts": attempt,
        "status": "project_repair_requested",
    }


def project_generation_failed_node(state: dict) -> dict:
    return {
        **state,
        "files_written": False,
        "status": "generation_incomplete",
    }


def route_after_project_review(state: dict) -> str:
    if state.get("review_passed") is True:
        return "approve"
    if int(state.get("repair_attempts", 0)) < 3:
        return "repair"
    return "failed"


def project_approval_node(state: dict) -> dict:
    if state.get("review_passed") is not True:
        raise RuntimeError("Project approval is blocked until implementation review passes.")
    if state.get("approved"):
        return {**state, "status": "project_approved"}
    decision = interrupt(
        {
            "status": "waiting_for_project_approval",
            "project_spec": state.get("project_spec", {}),
            "review": state.get("review", ""),
        }
    )
    approved = bool(decision.get("approved")) if isinstance(decision, dict) else bool(decision)
    return {
        **state,
        "approved": approved,
        "approval_required": False,
        "status": "project_approved" if approved else "project_rejected",
    }


def project_generator_node(state: dict) -> dict:
    if not state.get("approved"):
        raise PermissionError("Project files cannot be written before approval.")
    if state.get("review_passed") is not True:
        raise PermissionError("Project files cannot be written before a passing review.")
    workspace_root = Path(state.get("workspace_root") or state.get("project_root") or ".").resolve()
    workspace_root.mkdir(parents=True, exist_ok=True)
    spec = state.get("project_spec") or RequestAnalyzer().analyze(state["task"]).to_dict()
    project_name = state.get("project_name") or spec.get("name") or Path(state.get("source_file", "project")).stem
    files = state.get("project_files")
    if not isinstance(files, dict) or not files:
        raise ValueError("Reviewed project file contents are missing.")
    validation = validate_generated_project(state["task"], spec, files)
    if not validation["passed"]:
        raise ValueError("Project validation failed after approval; refusing to write files.")
    expected_project_dir = (workspace_root / project_name).resolve()
    if not expected_project_dir.is_relative_to(workspace_root):
        raise PermissionError("Project directory is outside the configured workspace.")
    configured_project_dir = state.get("target_project_dir")
    if configured_project_dir and Path(configured_project_dir).resolve() != expected_project_dir:
        raise ValueError("Configured project destination no longer matches the approved destination.")
    result = ProjectGenerator(workspace_root=workspace_root).write_files(
        project_name,
        files,
        overwrite=state.get("project_mode") == "Modify existing project",
    )
    return {
        **state,
        "generated_files": result["files"],
        "file_backups": result["backups"],
        "project_root": result["project_root"],
        "files_written": True,
        "status": "project_generated",
    }


def project_test_node(state: dict) -> dict:
    project_root = Path(state.get("project_root") or ".").resolve()
    result = ProjectGenerator().run_tests(project_root)
    application_verified = None
    application_stderr = ""
    application_stdout = ""
    if result["passed"] and state.get("project_spec", {}).get("gui_framework") == "tkinter":
        launch_result = ProjectGenerator().verify_tkinter_application(project_root)
        application_verified = launch_result["verified"]
        application_stdout = launch_result["stdout"]
        application_stderr = launch_result["stderr"]
    return {
        **state,
        **result,
        "tests_passed": result["passed"],
        "application_verified": application_verified,
        "application_stdout": application_stdout,
        "application_stderr": application_stderr,
        "status": "project_tests_complete",
    }


def debug_agent_node(state: dict) -> dict:
    project_root = Path(state.get("project_root") or ".").resolve()
    failure_output = (state.get("stdout", "") or "") + "\n" + (state.get("stderr", "") or "")
    attempt = int(state.get("debug_attempts", 0)) + 1
    result = DebugAgent(max_attempts=3).repair(project_root, failure_output, attempt=attempt)
    return {**state, **result, "debug_attempts": attempt, "retry_allowed": False, "status": "debug_agent_complete"}


def project_rollback_node(state: dict) -> dict:
    restored = ProjectGenerator.rollback_files(
        state["project_root"],
        state.get("generated_files", []),
        state.get("file_backups", {}),
    )
    return {
        **state,
        "rollback_files": restored,
        "files_written": False,
        "status": "rolled_back_after_failed_tests",
    }


def final_report_node(state: dict) -> dict:
    project_spec = RequestAnalyzer().analyze(state["task"]) if "project_spec" not in state else ProjectSpec(**state["project_spec"])
    rendered = FinalReport().render(
        state.get("project_root") or ".",
        project_spec,
        {
            "passed": state.get("tests_passed", False),
            "exit_code": state.get("exit_code", 0),
            "application_verified": state.get("application_verified"),
            "application_stderr": state.get("application_stderr", ""),
        },
        code_generated=bool(state.get("code_generated")),
        review_passed=bool(state.get("review_passed")),
        files_written=bool(state.get("files_written")),
    )
    complete = "Project status: COMPLETE" in rendered
    return {**state, "final_report": rendered, "status": "completed" if complete else "incomplete"}


def apply_changes_node(state: dict) -> dict:
    project_root = Path(state["project_root"]).resolve()
    file_path = (project_root / state["source_file"]).resolve()
    backup_path = file_path.with_suffix(file_path.suffix + ".bak")
    if not backup_path.exists():
        shutil.copy2(file_path, backup_path)

    CodingAgent().apply_solution(
        state["source_file"],
        state["proposal"],
        project_root=str(project_root),
    )
    return {
        **state,
        "backup_path": str(backup_path),
        "modified_file": str(file_path),
        "status": "source_modified",
    }


def run_tests_node(state: dict) -> dict:
    project_root = Path(state["project_root"]).resolve()
    result = subprocess.run(
        ["python", "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=str(project_root),
        capture_output=True,
        text=True,
    )
    tests_passed = result.returncode == 0
    return {
        **state,
        "tests_passed": tests_passed,
        "test_output": result.stdout + result.stderr,
        "status": "tests_complete",
    }


def approval_gate_node(state: dict) -> dict:
    if state.get("approved"):
        return {**state, "status": "approved_and_resuming"}
    return {**state, "status": "waiting_for_approval", "approval_required": True}


def finalize_node(state: dict) -> dict:
    return {**state, "status": "completed"}


def rollback_node(state: dict) -> dict:
    project_root = Path(state["project_root"]).resolve()
    file_path = (project_root / state["source_file"]).resolve()
    backup_path = Path(state.get("backup_path", ""))
    if backup_path.exists():
        shutil.copy2(backup_path, file_path)
    return {**state, "status": "rolled_back"}


def should_apply_change(state: dict) -> str:
    review = state.get("review", "") or ""
    verdict_block = review
    if "Final Verdict" in review:
        verdict_block = review.split("Final Verdict", 1)[1]
    verdict = _safe_review_text(verdict_block)
    if "REJECT" in verdict or "NEEDS CHANGES" in verdict:
        return "safe_mode"
    return "apply"


def should_run_next(state: dict) -> str:
    if state.get("tests_passed"):
        return "finalize" if not state.get("safe_mode") else "safe_mode"
    return "safe_mode"


def should_resume_after_approval(state: dict) -> str:
    return "resume" if state.get("approved") else "wait"


def build_workflow():
    workflow = StateGraph(dict)
    workflow.add_node("planner", planner_node)
    workflow.add_node("research", research_node)
    workflow.add_node("coding", coding_node)
    workflow.add_node("reviewer", reviewer_node)
    workflow.add_node("apply_changes", apply_changes_node)
    workflow.add_node("run_tests", run_tests_node)
    workflow.add_node("approval_gate", approval_gate_node)
    workflow.add_node("finalize", finalize_node)
    workflow.add_node("rollback", rollback_node)

    workflow.set_entry_point("planner")
    workflow.add_edge("planner", "research")
    workflow.add_edge("research", "coding")
    workflow.add_edge("coding", "reviewer")
    workflow.add_conditional_edges(
        "reviewer",
        should_apply_change,
        {
            "apply": "apply_changes",
            "safe_mode": "approval_gate",
        },
    )
    workflow.add_edge("apply_changes", "run_tests")
    workflow.add_conditional_edges(
        "run_tests",
        should_run_next,
        {
            "finalize": "finalize",
            "safe_mode": "approval_gate",
        },
    )
    workflow.add_conditional_edges(
        "approval_gate",
        should_resume_after_approval,
        {
            "resume": "finalize",
            "wait": END,
        },
    )
    workflow.add_edge("finalize", END)
    workflow.add_edge("rollback", END)

    return workflow.compile(checkpointer=MemorySaver())


def build_project_generation_workflow():
    workflow = StateGraph(dict)
    workflow.add_node("request_analyzer", request_analyzer_node)
    workflow.add_node("project_planner", project_planner_node)
    workflow.add_node("project_research", project_research_node)
    workflow.add_node("project_coding", project_coding_node)
    workflow.add_node("project_reviewer", project_reviewer_node)
    workflow.add_node("project_repair", prepare_project_repair_node)
    workflow.add_node("project_generation_failed", project_generation_failed_node)
    workflow.add_node("project_approval", project_approval_node)
    workflow.add_node("project_generator", project_generator_node)
    workflow.add_node("project_test", project_test_node)
    workflow.add_node("debug_agent", debug_agent_node)
    workflow.add_node("project_rollback", project_rollback_node)
    workflow.add_node("final_report", final_report_node)

    workflow.set_entry_point("request_analyzer")
    workflow.add_edge("request_analyzer", "project_planner")
    workflow.add_edge("project_planner", "project_research")
    workflow.add_edge("project_research", "project_coding")
    workflow.add_edge("project_coding", "project_reviewer")
    workflow.add_conditional_edges(
        "project_reviewer",
        route_after_project_review,
        {
            "approve": "project_approval",
            "repair": "project_repair",
            "failed": "project_generation_failed",
        },
    )
    workflow.add_edge("project_repair", "project_coding")
    workflow.add_edge("project_generation_failed", "final_report")
    workflow.add_conditional_edges(
        "project_approval",
        lambda state: "generate" if state.get("approved") else "reject",
        {
            "generate": "project_generator",
            "reject": END,
        },
    )
    workflow.add_edge("project_generator", "project_test")
    workflow.add_conditional_edges(
        "project_test",
        lambda state: "final_report" if state.get("tests_passed") else "debug_agent",
        {
            "final_report": "final_report",
            "debug_agent": "debug_agent",
        },
    )
    workflow.add_edge("debug_agent", "project_rollback")
    workflow.add_edge("project_rollback", "final_report")
    workflow.add_edge("final_report", END)

    return workflow.compile(checkpointer=MemorySaver())


def start_workflow(task: str, project_root: str | Path, source_file: str, safe_mode: bool = True):
    initial_state = {
        "task": task,
        "project_root": str(Path(project_root).resolve()),
        "source_file": source_file,
        "safe_mode": safe_mode,
        "approved": False,
        "approval_required": False,
        "status": "started",
    }
    app = build_workflow()
    result = app.invoke(initial_state, config={"configurable": {"thread_id": f"workflow-{Path(project_root).name}"}})
    return app, result


def resume_workflow(state: dict, approved: bool = True):
    next_state = {**state, "approved": approved, "safe_mode": True}
    if not approved:
        return approval_gate_node(next_state)

    applied = apply_changes_node(next_state)
    tested = run_tests_node(applied)

    if tested.get("tests_passed"):
        return finalize_node(tested)

    rolled_back = rollback_node({**tested, "backup_path": applied.get("backup_path")})
    return {**rolled_back, "tests_passed": False, "status": "rolled_back_after_failed_tests"}
