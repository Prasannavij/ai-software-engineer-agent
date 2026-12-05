"""Command-line entry point.

    python main.py serve [--reload]              start the web app (API + React UI); same as
                                                 uvicorn server.app:app --host 127.0.0.1 --port 8765
    python main.py run "fix the failing tests" --project PATH [--mode run|modify|create|ask] [--yes]
    python main.py mcp                           start the MCP server over stdio
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path


def _print_event(event: dict) -> None:
    kind = event["type"]
    if kind == "phase":
        print(f"\n== {event['message']}")
    elif kind == "project_info":
        print(f"   tests: {event['test_command'] or 'none'} | run: {event['run_command'] or 'none'}")
    elif kind == "plan":
        print("   plan:")
        for number, step in enumerate(event["steps"], 1):
            print(f"     {number}. {step}")
    elif kind == "step_start":
        print(f"\n-- task {event['index']}/{event['total']}: {event['task']}")
    elif kind == "action":
        print(f"   [{event['step']}] {event['description']}")
    elif kind == "observation":
        first = (event.get("text") or "").strip().splitlines()[:3]
        for line in first:
            print(f"        {line[:160]}")
    elif kind == "verification":
        print(f"   verification: {'PASSED' if event['passed'] else 'FAILED'}")
        for check in event["checks"]:
            print(f"     - {check['name']}: {'ok' if check['ok'] else 'FAILED'} ({check['command']})")
            if not check["ok"]:
                for line in check["output"].splitlines()[-8:]:
                    print(f"         {line[:160]}")
    elif kind == "changes":
        print("   changed files:")
        for item in event["files"]:
            print(f"     {item['status']:>8}  {item['path']}")
        if event.get("review"):
            print("   review notes:\n" + "\n".join(f"     {line}" for line in event["review"].splitlines()))
    elif kind == "answer":
        print("\n" + event["text"])
    elif kind in {"error", "log"}:
        print(f"   ! {event['message']}")
    elif kind == "done":
        print(f"\n== {event['status'].upper()}: {event['summary']}")


def _cmd_run(args: argparse.Namespace) -> int:
    from agent.engine.runs import RunManager

    manager = RunManager()
    project = Path(args.project).resolve()
    run = manager.start(
        mode=args.mode,
        instruction=args.instruction,
        workspace=str(project.parent if args.mode == "create" else project),
        project_name=project.name if args.mode == "create" else "",
        model=args.model or "",
        max_fix_rounds=args.fix_rounds,
    )
    print(f"Run {run.id} ({run.mode}) on {run.target} with {run.model}")
    seen = 0
    while True:
        events = manager.wait_for_events(run.id, seen, timeout=1.0)
        for event in events:
            _print_event(event)
        seen += len(events)
        if run.status == "waiting_approval" and seen == len(run.events):
            if args.show_diff:
                for change in manager.changes(run.id):
                    print(change["diff"])
            answer = "y" if args.yes else input("\nApply these changes to your project? [y/N] ").strip().lower()
            manager.decide(run.id, answer in {"y", "yes"})
            time.sleep(0.2)
            continue
        if run.status not in {"queued", "running", "waiting_approval"} and seen == len(run.events):
            break
    if args.json:
        print(json.dumps(run.meta(), indent=2))
    return 0 if run.status == "completed" else 1


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    # Same as: uvicorn server.app:app --host 127.0.0.1 --port 8765 [--reload --reload-dir agent --reload-dir server]
    print(f"Open http://{args.host}:{args.port} in your browser (API docs at /docs).")
    uvicorn.run(
        "server.app:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        reload_dirs=["agent", "server"] if args.reload else None,
    )
    return 0


def _cmd_mcp(_: argparse.Namespace) -> int:
    from mcp_server.server import run

    run()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI Software Engineer Agent")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="start the web app")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--reload", action="store_true", help="restart on code changes (interrupts runs in progress)")
    serve.set_defaults(func=_cmd_serve)

    run = sub.add_parser("run", help="run the agent headless")
    run.add_argument("instruction")
    run.add_argument("--project", required=True, help="project folder (for create: the new folder to make)")
    run.add_argument("--mode", default="modify", choices=["create", "modify", "run", "ask"])
    run.add_argument("--model", default="")
    run.add_argument("--fix-rounds", type=int, default=4)
    run.add_argument("--yes", action="store_true", help="apply the changes without asking")
    run.add_argument("--show-diff", action="store_true", help="print the full diff before approval")
    run.add_argument("--json", action="store_true", help="print the run summary as JSON at the end")
    run.set_defaults(func=_cmd_run)

    mcp = sub.add_parser("mcp", help="start the MCP server over stdio")
    mcp.set_defaults(func=_cmd_mcp)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
