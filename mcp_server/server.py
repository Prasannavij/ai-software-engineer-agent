"""MCP server exposing read-only project tools to other MCP clients.

The tools operate on the project in SAE_PROJECT_ROOT (default: the current
working directory) and share their path guards with the agent's own tools.
"""

import os
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from agent.engine.workspace import Workspace, WorkspaceError
from agent.rag_agent import RAGAgent

mcp = MCPServer("AI Software Engineer Tools")
server = mcp

PROJECT_ROOT = Path(os.environ.get("SAE_PROJECT_ROOT") or os.getcwd()).resolve()


def _workspace() -> Workspace:
    # Read-only tools work on the real folder directly; nothing is written.
    return Workspace(PROJECT_ROOT, PROJECT_ROOT)


@mcp.tool()
def ask_project_question(question: str) -> str:
    """Answer a question about the project using semantic search over its files."""
    if not question or not question.strip():
        raise ValueError("question must not be empty")
    return RAGAgent(project_root=PROJECT_ROOT).ask(question)


@mcp.tool()
def list_project_files() -> list[str]:
    """List the project's files (dependency, cache and VCS folders are skipped)."""
    return _workspace().files()


@mcp.tool()
def read_project_file(filename: str, start_line: int = 0, end_line: int = 0) -> str:
    """Read a text file from the project, with line numbers."""
    try:
        return _workspace().read_file(filename, start_line, end_line)
    except WorkspaceError as error:
        return f"Error: {error}"


@mcp.tool()
def search_project(query: str) -> str:
    """Search every project file for a regex or plain text; returns file:line matches."""
    try:
        return _workspace().search(query)
    except WorkspaceError as error:
        return f"Error: {error}"


def run() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    run()
