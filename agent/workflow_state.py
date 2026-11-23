from __future__ import annotations

from typing import TypedDict

WORKFLOW_STATUS_VALUES = {
    "pending",
    "running",
    "waiting_for_approval",
    "completed",
    "failed",
    "cancelled",
    "started",
    "planner_complete",
    "research_complete",
    "coding_complete",
    "review_complete",
    "project_plan_ready",
    "request_analyzed",
    "project_research_complete",
    "project_coding_complete",
    "project_review_complete",
    "project_repair_requested",
    "generation_incomplete",
    "project_approved",
    "project_rejected",
    "project_generated",
    "project_tests_complete",
    "debug_agent_complete",
    "rolled_back_after_failed_tests",
    "incomplete",
}


class WorkflowState(TypedDict, total=False):
    task: str
    project_root: str
    workspace_root: str
    target_project_dir: str
    project_name: str
    project_mode: str
    safe_mode: bool
    approved: bool
    approval_required: bool
    repair_attempts: int
    status: str
    plan: list[str]
    research: str
    review: str
    proposal: str
    project_spec: dict
    project_files: dict
    review_result: dict
    review_passed: bool
    final_report: str
    files_written: bool
    tests_passed: bool
    exit_code: int | None
    application_verified: bool | None


def validate_status(status: str) -> str:
    normalized = (status or "").strip()
    if normalized in WORKFLOW_STATUS_VALUES:
        return normalized
    return normalized or "pending"
