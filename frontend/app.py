from __future__ import annotations

import difflib
import subprocess
import sys
import tkinter
from pathlib import Path
from tkinter import filedialog

import streamlit as st

# Streamlit may launch this script with only the frontend directory on sys.path.
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from agent.project_generator import DebugAgent, ProjectGenerator, ProjectSpec, RequestAnalyzer
from frontend.backend import (
    WORKFLOW_STAGES,
    ManagedProcess,
    ProjectWorkflow,
    detect_entry_points,
    get_project_preview,
    install_project_dependencies,
    list_project_files,
    read_project_file,
    resolve_existing_project_directory,
    start_detected_project_process,
    start_project_process,
    project_destination,
    validate_project_name,
    validate_workspace,
)

st.set_page_config(
    page_title="AI Software Engineer",
    page_icon="🛠️",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    .block-container { padding-top: 1.6rem; padding-bottom: 2rem; }
    [data-testid="stMetric"] { background: rgba(120, 140, 180, .08); padding: 12px; border-radius: 10px; }
    .stage-row { border-bottom: 1px solid rgba(128, 128, 128, .18); padding: 8px 0; }
    </style>
    """,
    unsafe_allow_html=True,
)


def _initialize_state() -> None:
    defaults = {
        "workspace_path": str(Path.home() / "AI-Software-Engineer-Projects"),
        "project_name": "",
        "project_mode": "Create new project",
        "stage_statuses": {stage: "Pending" for stage in WORKFLOW_STAGES},
        "stage_outputs": {},
        "project_state": {},
        "project_preview": [],
        "project_workflow": None,
        "managed_process": None,
        "last_run_status": None,
        "test_result": None,
        "debug_proposal": None,
        "debug_attempts": 0,
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def _pick_workspace() -> None:
    try:
        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        selected = filedialog.askdirectory(initialdir=st.session_state["workspace_path"])
        root.destroy()
        if selected:
            st.session_state["workspace_path"] = selected
    except (tkinter.TclError, OSError) as error:
        st.sidebar.error(f"Folder browsing is unavailable in this environment: {error}")


def _status_callback(stage: str, payload: dict) -> None:
    event = payload.get("_event")
    statuses = dict(st.session_state["stage_statuses"])
    outputs = dict(st.session_state["stage_outputs"])
    if stage in statuses and event == "running":
        statuses[stage] = "Running"
    elif stage in statuses and event == "completed":
        statuses[stage] = "Completed"
        outputs[stage] = payload
    st.session_state["stage_statuses"] = statuses
    st.session_state["stage_outputs"] = outputs


def _reset_stages() -> None:
    st.session_state["stage_statuses"] = {stage: "Pending" for stage in WORKFLOW_STAGES}
    st.session_state["stage_outputs"] = {}
    st.session_state["project_state"] = {}
    st.session_state["project_preview"] = []
    st.session_state["project_workflow"] = None
    st.session_state["test_result"] = None
    st.session_state["debug_proposal"] = None
    st.session_state["debug_attempts"] = 0


def _set_failed_stage() -> None:
    statuses = dict(st.session_state["stage_statuses"])
    running = [stage for stage, status in statuses.items() if status == "Running"]
    if running:
        statuses[running[-1]] = "Failed"
    else:
        pending = [stage for stage, status in statuses.items() if status == "Pending"]
        if pending:
            statuses[pending[0]] = "Failed"
    st.session_state["stage_statuses"] = statuses


def _render_dashboard() -> None:
    statuses = st.session_state["stage_statuses"]
    if st.session_state.get("project_mode") == "Run existing project":
        status = statuses["Project Execution"]
        progress = {"Pending": 0.0, "Running": 0.5, "Completed": 1.0, "Failed": 1.0}[status]
        st.progress(progress, text=f"Project execution: {status}")
        detected = st.session_state.get("project_state", {}).get("detected_run_command")
        if detected:
            st.caption(
                f"Command: `{detected['command']}` — detected from {detected['source']}"
            )
        return

    complete_count = sum(value == "Completed" for value in statuses.values())
    st.progress(complete_count / len(WORKFLOW_STAGES), text=f"{complete_count} of {len(WORKFLOW_STAGES)} stages completed")
    for index, stage in enumerate(WORKFLOW_STAGES, start=1):
        status = statuses[stage]
        icon = {"Pending": "◯", "Running": "◉", "Completed": "✓", "Failed": "!"}[status]
        st.markdown(f'<div class="stage-row"><strong>{index:02}. {stage}</strong> &nbsp; {icon} {status}</div>', unsafe_allow_html=True)
        output = st.session_state["stage_outputs"].get(stage)
        if output and stage in {"Planning", "Research", "Code Review", "Final Report", "Testing", "Debugging", "Project Execution"}:
            with st.expander(f"{stage} output", expanded=False):
                if stage == "Planning":
                    st.write(output.get("plan", []))
                elif stage == "Research":
                    st.markdown(output.get("research", "No research text returned."))
                elif stage == "Code Review":
                    st.markdown(output.get("review", "No review text returned."))
                elif stage == "Final Report":
                    st.code(output.get("final_report", ""))
                elif stage == "Testing":
                    st.code(output.get("stdout", "") + output.get("stderr", ""))
                elif stage == "Project Execution":
                    st.write(f"Command: `{output.get('command', '')}`")
                    st.caption(f"Detected from: {output.get('source', '')}")
                else:
                    st.json({key: value for key, value in output.items() if key != "changes"})


def _render_approval(dashboard_slot) -> None:
    state = st.session_state.get("project_state", {})
    workflow = st.session_state.get("project_workflow")
    approval_pending = bool(state.get("approval_required")) or bool(getattr(workflow, "awaiting_approval", False))
    if not approval_pending:
        return
    st.subheader("Review proposed changes")
    st.info(f"Approved files will be written under: `{state.get('target_project_dir', 'unknown destination')}`")
    st.warning("No project files have been written yet. Approve only after reviewing the planned files and diffs.")
    for change in st.session_state.get("project_preview", []):
        with st.expander(f"{change['action']}: {change['path']}", expanded=False):
            st.caption(change["summary"])
            st.code(change["diff"] or "No content changes.", language="diff")
    if state.get("review"):
        with st.expander("Reviewer findings", expanded=False):
            st.markdown(state["review"])
    approve_col, reject_col = st.columns(2)
    if approve_col.button("Approve and generate", type="primary", use_container_width=True):
        _resume_workflow(True, dashboard_slot)
    if reject_col.button("Reject proposal", use_container_width=True):
        _resume_workflow(False, dashboard_slot)


def _resume_workflow(approved: bool, dashboard_slot) -> None:
    workflow: ProjectWorkflow = st.session_state["project_workflow"]

    def update(stage: str, payload: dict) -> None:
        _status_callback(stage, payload)
        with dashboard_slot.container():
            _render_dashboard()

    try:
        workflow.resume(approved, on_update=update)
        st.session_state["project_state"] = workflow.state
        if approved:
            st.session_state["stage_statuses"]["Dependency Installation"] = "Pending"
            if workflow.state.get("status") == "completed":
                st.success("Approval recorded. Project generation and verification completed.")
            elif workflow.state.get("rollback_files"):
                st.error("Tests failed. Generated changes were rolled back; see the test and final-report stages.")
            else:
                st.warning("Approval recorded, but the project is not fully verified. See the final report.")
        else:
            st.session_state["stage_statuses"]["Approval"] = "Completed"
            st.info("Proposal rejected. No project files were written.")
    except Exception as error:
        _set_failed_stage()
        st.error(f"Could not resume the project workflow: {error}")


def _run_generation(request: str, workspace_text: str, project_name: str, project_mode: str, dashboard_slot) -> None:
    _reset_stages()

    def update(stage: str, payload: dict) -> None:
        _status_callback(stage, payload)
        with dashboard_slot.container():
            _render_dashboard()

    try:
        workspace = validate_workspace(workspace_text, create=True)
        name = validate_project_name(project_name)
        workflow = ProjectWorkflow()
        st.session_state["project_workflow"] = workflow
        with st.spinner("Running the actual LangGraph project workflow..."):
            result = workflow.prepare(
                request,
                workspace,
                name,
                project_mode=project_mode,
                on_update=update,
            )
        st.session_state["project_state"] = result
        if workflow.awaiting_approval:
            spec = ProjectSpec(**result["project_spec"])
            st.session_state["project_preview"] = get_project_preview(workspace, name, spec)
        elif result.get("status") == "incomplete":
            st.session_state["stage_statuses"]["Code Review"] = "Failed"
            st.session_state["stage_statuses"]["Final Report"] = "Completed"
            st.error("The implementation did not pass review. No project files were written.")
            st.code(result.get("final_report", ""))
        else:
            st.warning("Workflow ended without reaching the approval interrupt.")
    except Exception as error:
        _set_failed_stage()
        st.error(f"Project workflow failed: {error}")
        if "11434" in str(error).lower() or "ollama" in str(error).lower():
            st.info("Check that Ollama is running and that the configured model is available.")


def _run_existing_project(workspace_text: str, project_name: str) -> None:
    _reset_stages()
    try:
        workspace = validate_workspace(workspace_text, create=False)
        name = validate_project_name(project_name)
        root = resolve_existing_project_directory(workspace, name)

        detected, process = start_detected_project_process(
            root,
            timeout_seconds=3600,
        )
        st.session_state["project_state"] = {
            "project_root": str(root),
            "workspace_root": str(workspace),
            "project_name": name,
            "project_mode": "Run existing project",
            "detected_run_command": detected,
        }
        st.session_state["stage_outputs"]["Project Execution"] = detected
        st.session_state["stage_statuses"]["Project Execution"] = "Running"
        st.session_state["last_run_status"] = None
        st.session_state["managed_process"] = process
        st.success(
            f"Running `{detected['entry_point']}` from {detected['source']}. "
            "No project source files were changed."
        )
        st.rerun()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        st.session_state["stage_statuses"]["Project Execution"] = "Failed"
        st.error(f"Could not detect or run the existing project: {error}")


def _project_root() -> Path | None:
    state = st.session_state.get("project_state", {})
    generated = state.get("project_root")
    try:
        if generated and state.get("project_mode") == "Run existing project":
            root = Path(generated).resolve()
            workspace = Path(
                state.get("workspace_root") or st.session_state["workspace_path"]
            ).resolve()
            return root if root.is_relative_to(workspace) and root.is_dir() else None
        if generated and state.get("generated_files"):
            return Path(generated).resolve()
        workspace = Path(generated or st.session_state["workspace_path"]).expanduser().resolve()
        project_name = validate_project_name(state.get("project_name") or st.session_state["project_name"])
        root = (workspace / project_name).resolve()
        if not root.is_relative_to(workspace):
            return None
        if root.is_dir():
            return root
    except (OSError, ValueError):
        return None
    return None


def _render_project_explorer() -> None:
    root = _project_root()
    if root is None:
        st.info("Project files will appear here after generation.")
        return
    st.caption(f"Project directory: `{root}`")
    files = list_project_files(root)
    if not files:
        st.info("No project files found.")
        return
    relative_files = [path.relative_to(root).as_posix() for path in files]
    st.text("\n".join(relative_files))
    selected = st.selectbox("Open a project file", relative_files, key="explorer_file")
    try:
        content = read_project_file(root, selected)
        st.code(content, language=Path(selected).suffix.lstrip(".") or "text", line_numbers=True)
    except (OSError, UnicodeError, PermissionError) as error:
        st.error(f"Could not read the selected file: {error}")
    requirements = root / "requirements.txt"
    if requirements.is_file():
        with st.expander("Dependencies", expanded=False):
            st.code(read_project_file(root, "requirements.txt") or "(no external dependencies)")
    readme = root / "README.md"
    if readme.is_file():
        with st.expander("README instructions", expanded=False):
            st.markdown(read_project_file(root, "README.md"))
    test_result = st.session_state.get("test_result") or st.session_state.get("project_state", {})
    if test_result and ("tests_passed" in test_result or "passed" in test_result):
        passed = test_result.get("tests_passed", test_result.get("passed"))
        st.metric("Test result", "Passed" if passed else "Failed")
        log = test_result.get("stdout", "") + test_result.get("stderr", "")
        if log:
            st.code(log)


def _render_dependencies(root: Path) -> None:
    requirements = root / "requirements.txt"
    if not requirements.is_file():
        return
    st.subheader("Dependency installation")
    st.warning("Installing dependencies executes package build/install hooks. Review requirements.txt and approve explicitly.")
    consent = st.checkbox("I approve installing dependencies listed in this project's requirements.txt", key="dependency_consent")
    if st.button("Install dependencies", disabled=not consent, key="install_dependencies"):
        st.session_state["stage_statuses"]["Dependency Installation"] = "Running"
        try:
            with st.spinner("Installing approved dependencies..."):
                result = install_project_dependencies(root, approved=True, timeout_seconds=600)
            st.session_state["stage_statuses"]["Dependency Installation"] = (
                "Completed" if result.returncode == 0 else "Failed"
            )
            st.session_state["stage_outputs"]["Dependency Installation"] = {
                "stdout": result.stdout,
                "stderr": result.stderr,
                "exit_code": result.returncode,
            }
            if result.returncode == 0:
                st.success("Dependencies installed.")
            else:
                st.error(f"Dependency installation failed with exit code {result.returncode}.")
            st.code(result.stdout + result.stderr)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            st.session_state["stage_statuses"]["Dependency Installation"] = "Failed"
            st.error(f"Dependency installation failed: {error}")


def _render_run_project(root: Path) -> None:
    st.subheader("Run project")
    detected = st.session_state.get("project_state", {}).get("detected_run_command")
    if detected:
        st.info(
            f"Auto-detected `{detected['command']}` from {detected['source']}."
        )
    entry_points = detect_entry_points(root)
    if not entry_points:
        st.info("No Python entry-point scripts were found. Add a .py file outside tests to run this project.")
        return
    entry_point = st.selectbox("Entry-point file", entry_points, key="run_entry_point")
    command = st.text_input("Python command (script must stay inside the project)", value=f"python {entry_point}", key="run_command")
    timeout = st.slider("Execution timeout (seconds)", min_value=1, max_value=3600, value=300, key="run_timeout")
    running_process = st.session_state.get("managed_process")
    currently_running = isinstance(running_process, ManagedProcess) and running_process.status()["running"]
    if st.button("Run Project", type="primary", disabled=currently_running, key="run_project"):
        try:
            st.session_state["stage_statuses"]["Project Execution"] = "Running"
            st.session_state["last_run_status"] = None
            st.session_state["managed_process"] = start_project_process(root, command, timeout_seconds=timeout)
            st.rerun()
        except (OSError, ValueError, PermissionError) as error:
            st.session_state["stage_statuses"]["Project Execution"] = "Failed"
            st.error(f"Project could not be started: {error}")

    @st.fragment(run_every="1s" if currently_running else None)
    def process_monitor() -> None:
        process: ManagedProcess | None = st.session_state.get("managed_process")
        if not isinstance(process, ManagedProcess):
            return
        status = process.status()
        if status["running"]:
            if st.button("Stop Project", type="secondary", key="stop_project"):
                status = process.stop()
                st.session_state["stage_statuses"]["Project Execution"] = "Failed"
                st.session_state["last_run_status"] = "stopped"
                st.rerun()
        elif st.session_state.get("last_run_status") is None:
            st.session_state["stage_statuses"]["Project Execution"] = (
                "Failed" if status["timed_out"] or status["exit_code"] else "Completed"
            )
            st.session_state["last_run_status"] = "timed_out" if status["timed_out"] else "finished"
            st.rerun()

        stdout, stderr = process.logs()
        st.code(stdout or "(no stdout)", language="text")
        if stderr:
            st.error("stderr")
            st.code(stderr, language="text")
            if "No module named 'cv2'" in stderr:
                st.warning(
                    "OpenCV is missing from the Python environment running this "
                    "dashboard. Approve installation in the Dependency "
                    "installation panel, then run the project again."
                )
                requirements = root / "requirements.txt"
                if requirements.is_file():
                    st.code(
                        subprocess.list2cmdline(
                            [
                                sys.executable,
                                "-m",
                                "pip",
                                "install",
                                "-r",
                                str(requirements),
                            ]
                        ),
                        language="powershell",
                    )
        if not status["running"]:
            if status["timed_out"]:
                st.error("Project execution timed out and was terminated.")
            elif status["exit_code"] == 0:
                st.success("Project exited successfully (exit code 0).")
            else:
                st.error(f"Project exited with code {status['exit_code']}.")

    process_monitor()

    process = st.session_state.get("managed_process")
    if isinstance(process, ManagedProcess):
        status = process.status()
        if not status["running"] and status["exit_code"] not in (0, None):
            st.markdown("#### Debug a failed run")
            debug_request = st.text_area(
                "Describe what should be fixed (optional context for the debug agent)",
                key="debug_request",
            )
            if st.button(
                "Analyze failure with Debug Agent",
                disabled=st.session_state["debug_attempts"] >= 3,
                key="analyze_failure",
            ):
                stdout, stderr = process.logs()
                proposal = DebugAgent(max_attempts=3).repair(
                    root,
                    f"{debug_request}\n{stdout}\n{stderr}",
                    attempt=st.session_state["debug_attempts"] + 1,
                )
                st.session_state["debug_proposal"] = proposal
                st.session_state["debug_attempts"] += 1
                st.session_state["stage_statuses"]["Debugging"] = (
                    "Completed" if proposal["changes"] else "Failed"
                )
            proposal = st.session_state.get("debug_proposal")
            if proposal:
                st.write(proposal["fixes"] or "No safe automatic fix was identified.")
                for relative, content in proposal["changes"].items():
                    existing = read_project_file(root, relative)
                    diff = "".join(
                        difflib.unified_diff(
                            existing.splitlines(keepends=True),
                            content.splitlines(keepends=True),
                            fromfile=f"a/{relative}",
                            tofile=f"b/{relative}",
                        )
                    )
                    st.code(diff, language="diff")
                if proposal["changes"] and st.button("Approve and apply proposed fixes", key="approve_debug_fix"):
                    try:
                        written = DebugAgent.apply_repair(root, proposal["changes"])
                        with st.spinner("Re-running project tests..."):
                            test_result = ProjectGenerator().run_tests(root)
                        st.session_state["test_result"] = test_result
                        st.session_state["stage_statuses"]["Testing"] = (
                            "Completed" if test_result["passed"] else "Failed"
                        )
                        st.success(f"Approved and backed up fixes to: {', '.join(written)}")
                        st.code(test_result["stdout"] + test_result["stderr"])
                    except (OSError, ValueError, PermissionError) as error:
                        st.error(f"Could not apply the approved fix: {error}")


def _render_mcp_rag_panel() -> None:
    with st.expander("Agent MCP / RAG tools", expanded=False):
        st.caption("Queries the existing read-only MCP tools and indexed agent-project knowledge.")
        question = st.text_input("Ask the agent about its project knowledge", key="mcp_question")
        if st.button("Ask MCP / RAG", disabled=not question.strip(), key="ask_mcp"):
            try:
                import anyio

                from agent.software_engineer_agent import SoftwareEngineerAgent

                answer = anyio.run(SoftwareEngineerAgent().ask, question.strip())
                st.markdown(answer)
            except Exception as error:
                st.error(f"MCP / RAG request failed: {error}")
                st.info("Check Ollama availability, the indexed collection, and the MCP server dependencies.")


_initialize_state()
st.title("AI Software Engineer Agent")
st.caption("Generate, inspect, test, and run projects through the existing agent workflow.")

with st.sidebar:
    st.header("Project configuration")
    st.text_input("Workspace directory", key="workspace_path")
    if st.button("Browse...", use_container_width=True):
        _pick_workspace()
    st.text_input("Project name", key="project_name")
    st.selectbox(
        "Project mode",
        ["Create new project", "Modify existing project", "Run existing project"],
        key="project_mode",
    )
    workspace_value = st.session_state["workspace_path"]
    try:
        workspace_path = validate_workspace(workspace_value, create=False)
        st.success(f"Workspace selected: {workspace_path}")
        project_name = validate_project_name(st.session_state["project_name"])
        if st.session_state["project_mode"] == "Run existing project":
            destination = resolve_existing_project_directory(
                workspace_path,
                project_name,
            )
        else:
            destination = project_destination(workspace_path, project_name)
        st.caption(f"Project destination: {destination}")
    except (OSError, ValueError) as error:
        st.warning(f"Workspace will be validated on submit: {error}")
    st.caption("The workspace is the parent folder. A project folder is created inside it. A missing workspace can be created if its parent exists.")

prompt_col, progress_col = st.columns([1.45, 1])
should_start = False
should_run_existing = False
with prompt_col:
    if st.session_state["project_mode"] == "Run existing project":
        st.subheader("Run an existing project")
        st.info(
            "Select the project folder in the sidebar. The agent will inspect its "
            "README and Python entry points, then run it without generating or "
            "modifying source files."
        )
        current_process = st.session_state.get("managed_process")
        process_is_running = (
            isinstance(current_process, ManagedProcess)
            and current_process.status()["running"]
        )
        if process_is_running:
            st.warning("Stop the currently running project before starting another.")
        should_run_existing = st.button(
            "Detect run command and launch",
            type="primary",
            disabled=not st.session_state["project_name"].strip() or process_is_running,
            key="run_existing_project",
        )
    else:
        st.subheader("Describe your task")
        prompt = st.text_area(
            "Natural-language software request",
            height=180,
            placeholder="Create a Python computer vision project using OpenCV. Include webcam support, requirements.txt, README.md, and tests.",
            label_visibility="collapsed",
            key="task_prompt",
        )
        if prompt.strip():
            try:
                entered_name = st.session_state["project_name"].strip()
                effective_name = validate_project_name(entered_name) if entered_name else RequestAnalyzer().analyze(prompt).name
                destination = project_destination(st.session_state["workspace_path"], effective_name)
                st.caption(f"Exact output directory: `{destination}`")
            except (OSError, ValueError) as error:
                st.warning(f"Output directory is not valid yet: {error}")
        should_start = st.button("Analyze request and prepare changes", type="primary", disabled=not prompt.strip())
with progress_col:
    st.subheader("Agent workflow")
    dashboard_slot = st.empty()
    with dashboard_slot.container():
        _render_dashboard()

if should_run_existing:
    _run_existing_project(
        st.session_state["workspace_path"],
        st.session_state["project_name"],
    )
elif should_start:
    _run_generation(
        prompt,
        st.session_state["workspace_path"],
        st.session_state["project_name"],
        st.session_state["project_mode"],
        dashboard_slot,
    )

_render_approval(dashboard_slot)
project_root = _project_root()
if project_root is not None:
    st.divider()
    explorer_col, run_col = st.columns([1, 1.15])
    with explorer_col:
        st.subheader("Generated project explorer")
        _render_project_explorer()
    with run_col:
        _render_dependencies(project_root)
        _render_run_project(project_root)

_render_mcp_rag_panel()

state = st.session_state.get("project_state", {})
if state.get("final_report"):
    st.divider()
    st.subheader("Final report")
    st.code(state["final_report"])
