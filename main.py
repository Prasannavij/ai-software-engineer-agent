from __future__ import annotations

import argparse
from pathlib import Path

from agent.project_generator import FinalReport, ProjectGenerator, RequestAnalyzer


def _run_mcp_server() -> None:
    from mcp_server.server import run

    run()


def _run_generator_cli(workspace: Path, request: str, *, overwrite: bool = False) -> None:
    generator = ProjectGenerator(workspace_root=workspace)
    spec = RequestAnalyzer().analyze(request)
    print(f"Project plan for: {spec.name}")
    print("Features:")
    for feature in spec.features:
        print(f"  - {feature}")
    print("\nFiles to create:")
    for relative_path in sorted(spec.files):
        print(f"  - {relative_path}")

    approved = input("Approve generation and write files to the workspace? [y/N]: ").strip().lower() in {"y", "yes"}
    if not approved:
        print("Project generation cancelled.")
        return

    result = generator.generate(request, project_name=spec.name, overwrite=overwrite)
    project_root = Path(result["project_root"]).resolve()
    test_result = generator.run_tests(project_root)
    report = FinalReport().render(project_root, spec, test_result)
    print("\n" + report)


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Software Engineer Agent CLI")
    parser.add_argument("--mcp", action="store_true", help="Run the MCP server instead of the project generator CLI")
    parser.add_argument("--workspace", type=str, default=".", help="Workspace directory for generated projects")
    parser.add_argument("--request", type=str, default="", help="Natural-language project request")
    parser.add_argument("--overwrite", action="store_true", help="Allow overwriting existing files")
    args = parser.parse_args()

    if args.mcp:
        _run_mcp_server()
        return

    workspace = Path(args.workspace).resolve()
    workspace.mkdir(parents=True, exist_ok=True)

    if args.request:
        _run_generator_cli(workspace, args.request, overwrite=args.overwrite)
        return

    print("AI Software Engineer Agent - Project Generator")
    print(f"Workspace: {workspace}")
    request = input("Describe the project you want to create: ").strip()
    if not request:
        print("No request supplied; exiting.")
        return
    _run_generator_cli(workspace, request, overwrite=args.overwrite)


if __name__ == "__main__":
    main()
