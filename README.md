# AI Software Engineer Agent

An Ollama-powered software engineering assistant with a retrieval-augmented
generation (RAG) pipeline backed by ChromaDB.

## Project structure

```text
agent/
  __init__.py
  llm_client.py
  tools.py
  harness.py
mcp_server/
  __init__.py
  server.py
rag/
  __init__.py
  document_loader.py
  chunker.py
  embeddings.py
  vector_store.py
  retriever.py
chroma_db/             Persistent ChromaDB data
main.py                MCP server entry point
test_rag.py            RAG indexing and search example
tests/                 Automated tests
requirements.txt       Python dependencies
```

## MCP server

Start the server over stdio with:

```powershell
python main.py
```

The server provides `ask_project_question`, `list_project_files`, and
`read_project_file` tools. The question tool uses the indexed ChromaDB documents
and Ollama models; file tools are available independently.

## RAG pipeline

`load_documents` reads UTF-8 Markdown, Python, and text files. `chunk_documents`
splits them into overlapping chunks, `embed_texts` creates embeddings with the
locally served Ollama `nomic-embed-text` model, and `Retriever` indexes and
searches those chunks in the persistent `chroma_db/` collection.

Start Ollama and ensure the embedding model is available before calling the
default embedding function. RAG components can also be given a custom embedding
function and vector store for testing or alternate backends.

Run the RAG tests with:

```powershell
python -m unittest test_rag
```

## Natural-language project generation

The agent can turn a plain-English request into a multi-file Python project in a
selected workspace. Requests for Tkinter applications are translated into GUI
acceptance criteria and a required file list, and modify mode reads the selected
project's supported text files as implementation context. The generator accepts
prompts such as:

```text
Create a simple Python computer vision project using OpenCV. Include webcam
object detection, requirements.txt, README.md, and tests.
```

To launch the interactive generator CLI:

```powershell
python main.py
```

Then enter a request and choose the workspace directory. The workflow performs the following stages:

1. Extract requirements, acceptance criteria, and required paths.
2. Plan each required file and research the request or existing project.
3. Generate complete file contents, then run deterministic checks and project review.
4. Repair missing or invalid requirements with at most three coding attempts.
5. Show the exact proposed file contents and diffs for user approval.
6. Write only the approved file map with path validation, atomic writes, and backups.
7. Run tests and report code generation, review, file writes, test results, and
   application launch verification as separate outcomes.

Tkinter projects also receive deterministic source checks and a post-approval
smoke launch that verifies a visible window. The report remains incomplete if the
window cannot be opened; generated code or passing unit tests alone are not
reported as a verified application.

The generated project is produced under a project-specific directory inside the
selected workspace (for example `workspace/simple_cv_project/`).

## Project generation architecture

The core implementation is split into small modules:

- `agent/project_generator.py` – request parsing, project-spec generation, safe file writes, test execution, and repair logic.
- `agent/agents/file_editor.py` – workspace-aware file writing with path guardrails, atomic writes, and backups.
- `agent/workflow.py` – LangGraph orchestration, bounded review-to-coding repair, checkpointed approval, file application, test rollback, and final status.
- `main.py` – interactive CLI entry point plus optional MCP server mode.

## Safety and rollback behavior

The project generator enforces the following safeguards:

- Paths are always resolved against the configured workspace root.
- Path traversal attempts outside the workspace are rejected.
- Existing files are never overwritten without approval.
- Backups are created before approved updates.
- Writes are atomic and executed in the target folder.
- Project generation and testing can be resumed after approval using the workflow checkpointer.
- Failed project tests restore backups and remove newly generated files.

## Limitations

- Project coding requires a valid local Ollama response; unavailable or malformed
  model output is reported as an incomplete generation rather than success.
- Tkinter launch verification requires a working desktop display; a headless
  environment can pass unit tests while the final application status stays unverified.
- Dependency installation is not performed automatically unless the environment permits it and the user approves the action.

## Validation

Run the repository test suite with:

```powershell
python -m unittest discover -s tests -v
```

The suite validates both the legacy agent functionality and the project-generation workflow in temporary workspace directories without changing the repository itself.

## Streamlit dashboard

Install the project dependencies and start the local web interface:

```powershell
python -m pip install -r requirements.txt
streamlit run frontend/app.py
```

In the sidebar, enter or browse to a workspace, choose a project folder name,
and select either **Create new project** or **Modify existing project**. Enter a
natural-language request and start the LangGraph workflow. The dashboard streams
node status events, then pauses at a checkpointed approval interrupt. Review the
file list, change summaries, unified diffs, and reviewer notes before approving
or rejecting the proposal. Rejection resumes the workflow without writing files;
approval resumes generation, testing, and the final report.

Select **Run existing project** to launch a project already inside the chosen
workspace. The dashboard checks its README for a Python run command and otherwise
looks for a common Python entry point such as `main.py` or `app.py`. This mode
does not invoke project generation or edit project source files. For this mode,
the workspace may be either the parent directory or the project directory
itself; if you select the project directory, keep the project name equal to its
folder name.

After generation, the explorer displays the project tree and UTF-8 file contents.
Dependency installation requires a separate explicit checkbox approval.
Project execution is limited to Python script entry points resolved inside the
selected project, uses argument-list subprocess execution with `shell=False`, and
has a configurable timeout plus live stdout/stderr and a stop control. Failed
runs can be sent to the existing debug helper; proposed changes are shown before
explicit approval, and approved fixes are backed up before being written.

The **Agent MCP / RAG tools** panel invokes the existing read-only MCP tools and
the configured agent knowledge index. Research during project generation uses
the existing RAG agent; it does not index or write hidden files into the selected
workspace before approval.

### Dashboard safety and limitations

- Workspaces must be existing directories or have an existing parent directory
  so the selected directory can be created.
- Project names and generated paths are checked against the selected workspace.
- Existing project files are only overwritten after approval and are backed up
  by the existing file editor.
- Tests run only after approval and are limited to the project’s unittest suite,
  with a timeout. Test code is still executable project code; review the proposal
  before approving it.
- Dependency installation is never automatic. Inspect `requirements.txt` before
  granting installation approval.
- The Run Project control only launches Python `.py` entry points; shell commands,
  `python -c`, and `python -m` commands are rejected.
- Run existing project mode currently supports Python projects with README run
  instructions or a discoverable `.py` entry point.
- Workflow checkpoints use an in-memory checkpointer scoped to the current
  Streamlit session. They survive reruns in that session but not server restarts
  or a new browser session.
- Streamlit is configured to bind to `127.0.0.1`; do not expose this execution
  dashboard to an untrusted network.
- Ollama must be running with the configured model available. RAG queries may
  also require the configured embedding model and a populated local index.

Dashboard and integration tests run as part of:

```powershell
python -m unittest discover -s tests -v
```
