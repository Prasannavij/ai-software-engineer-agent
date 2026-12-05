
import os
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from agent.rag_agent import RAGAgent

# Initialize MCP server
mcp = MCPServer("AI Software Engineer Tools")
server = mcp

# The project these tools operate on. Set SAE_PROJECT_ROOT to point the server at
# the project you are working on; it defaults to the current working directory.
PROJECT_ROOT = Path(os.environ.get("SAE_PROJECT_ROOT") or os.getcwd()).resolve()

IGNORED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "chroma_db",
    "node_modules",
}


@mcp.tool()
def ask_project_question(question: str) -> str:
    """Answer a project question using the project knowledge index."""
    if not question or not question.strip():
        raise ValueError("question must not be empty")
    return RAGAgent(project_root=PROJECT_ROOT).ask(question)


@mcp.tool()
def list_project_files() -> list[str]:
    """List files available in the project workspace."""

    files = []

    for path in PROJECT_ROOT.rglob("*"):
        if any(part in IGNORED_DIRS for part in path.parts):
            continue

        if path.is_file():
            files.append(str(path.relative_to(PROJECT_ROOT)))

    return files


@mcp.tool()
def read_project_file(filename: str) -> str:
    """Read a text file from the project workspace."""

    root = PROJECT_ROOT.resolve()
    try:
        file_path = (root / filename).resolve().relative_to(root)
    except ValueError:
        return "Error: Access outside the project workspace is forbidden."

    file_path = (root / filename).resolve()

    if not file_path.is_file():
        return f"Error: File not found: {filename}"

    allowed_extensions = {
        ".py", ".txt", ".md", ".json",
        ".yaml", ".yml", ".toml", ".sql",
    }

    if file_path.suffix.lower() not in allowed_extensions:
        return "Error: Unsupported file type."

    if file_path.stat().st_size > 200_000:
        return "Error: File exceeds 200 KB limit."

    try:
        return file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return "Error: File is not valid UTF-8 text."


def run() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    run()
