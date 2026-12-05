# AI Software Engineer Agent

A local coding agent that runs on small Ollama models. Give it an instruction and a
project folder; it plans small steps, reads, searches, edits and runs code through
tools, checks its work with real commands, and shows you a diff to approve before
anything touches your files.

It is designed for **small local models** (default `qwen2.5:3b`): many small,
verified steps instead of one big answer. Speed is traded for reliability.

![Reviewing a change before it is applied](docs/screenshots/review-light.png)

<details>
<summary>More screenshots (dark theme, new task, activity)</summary>

![Review in the dark theme](docs/screenshots/review-dark.png)
![New task](docs/screenshots/new-task-light.png)
![Activity of a run with failing checks](docs/screenshots/activity-dark.png)

</details>

## Quick start

```powershell
# 1. Python dependencies (Python 3.11+)
python -m venv venv
venv\Scripts\python -m pip install -r requirements.txt

# 2. A local model
ollama pull qwen2.5:3b

# 3. Build the web UI once (Node 20+)
cd frontend; npm install; npm run build; cd ..

# 4. Start the FastAPI server and open http://127.0.0.1:8765
venv\Scripts\uvicorn server.app:app --host 127.0.0.1 --port 8765
```

`python main.py serve` does the same. The API is under `/api`, with interactive
docs at http://127.0.0.1:8765/docs.

### Development

```powershell
# Backend, restarting on code changes (a restart interrupts runs in progress)
venv\Scripts\uvicorn server.app:app --port 8765 --reload --reload-dir agent --reload-dir server

# Frontend with hot reload on http://localhost:5173 (forwards /api to :8765)
cd frontend; npm run dev
```

Keep the `--reload-dir` options: without them uvicorn also watches `.agent_store`,
where runs write their working copies, and would restart in the middle of a run.

### API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/health` | Ollama reachable, models, configured default |
| GET | `/api/runs` | Run history |
| POST | `/api/runs` | Start a run: `{mode, instruction, workspace, project_name, model, max_fix_rounds}` |
| GET | `/api/runs/{id}` | Run details with all events |
| GET | `/api/runs/{id}/events?after=N` | Live events (Server-Sent Events) |
| GET | `/api/runs/{id}/changes` | Per-file diffs of the working copy |
| POST | `/api/runs/{id}/decision` | `{approved, files}`: apply all or some files, or reject |
| POST | `/api/runs/{id}/cancel` | Stop after the current action |
| DELETE | `/api/runs/{id}` | Delete a finished run and its working copy |
| GET | `/api/fs/list?path=` | Browse folders (workspace picker) |

## What it can do

| Mode | What happens |
| --- | --- |
| **Create a project** | Plans one task per file (code, tests, README), writes each file, then runs syntax checks, the tests and the program, and fixes failures. |
| **Change a project** | Plans small tasks for your instruction, edits the project, runs its tests and fixes what broke. |
| **Run & fix** | Runs the project and its tests. If anything fails, it reads the failing code and fixes it, re-running the checks each round. |
| **Ask a question** | Reads the project with read-only tools and answers, naming the files it used. |

Every mode except *Ask* ends with a review: the changed files, a unified diff per
file, the check results and short reviewer notes. Apply all files, a subset, or
reject everything.

There is also a headless CLI:

```powershell
venv\Scripts\python main.py run "Make the failing tests pass" --project D:\code\myproj --mode run
venv\Scripts\python main.py run "A CLI to-do app with JSON storage" --project D:\code\todo --mode create --yes
```

## How it works

```
intake -> plan -> execute (agent loop per task) -> verify -> fix* -> review -> approval -> apply
```

* **Private working copy.** The project is copied to `.agent_store/runs/<id>/workspace`
  (skipping `venv`, `node_modules`, `.git` and caches). All edits and commands run
  there. Your folder changes only when you approve, and replaced files are backed up
  to `.agent_store/runs/<id>/backups`, outside your project.
* **One action per turn.** The model replies with one small JSON action
  (`read_file`, `search`, `edit_file`, `write_file`, `run_command`, `run_tests`,
  `finish`, ...), constrained by a JSON schema so it always parses.
* **Code is written as plain text.** For `write_file`/`edit_file` the model only names
  the file and describes the change; a second request produces the code as plain
  text. Small models write much better code that way than escaped inside JSON.
* **Guardrails for small models.** An edit is refused until the file was read;
  changes that would leave a syntax error or silently drop functions are not written;
  the project's own test files are read-only while fixing (unless you ask to change
  tests); repeated failing edits trigger a change of approach; tests re-run after each
  edit and the fix loop stops as soon as they pass.
* **Deterministic verification.** Passing means real commands passed: every `.py`
  file parses, the detected test command (pytest or unittest, or `npm test`) passes,
  and the program starts (a program still running after 15 s, like a GUI or server,
  counts as started). Failures are fed back with the code around each traceback line.
* **No fake success.** If Ollama is down or the model cannot produce a usable answer,
  the run reports it. There are no canned fallbacks.

Commands the agent may run are limited to `python`, `pytest`, `node` and `npm test/run/start`,
run without a shell, one at a time, with timeouts. `python -c`, `pip install` and
shell operators are refused. The run uses the project's own `venv`/`.venv` Python
when it has one.

## Configuration

Environment variables (or a `.env` file next to `main.py`):

| Variable | Default | Meaning |
| --- | --- | --- |
| `SAE_MODEL` | `qwen2.5:3b` | Default chat model (each run can pick another in the UI) |
| `OLLAMA_HOST` | `http://127.0.0.1:11434` | Ollama server |
| `SAE_NUM_CTX` | `8192` | Context window passed to Ollama |
| `SAE_LLM_TIMEOUT` | `600` | Seconds per model call |
| `SAE_LLM_RETRIES` | `2` | Extra attempts after a failed call |
| `SAE_EMBED_MODEL` | `nomic-embed-text` | Embeddings for RAG search (MCP `ask_project_question`) |
| `SAE_DATA_DIR` | `.agent_store` | Runs, logs, working copies, indexes |

## Project layout

```text
agent/
  config.py            settings from environment variables
  llm_gateway.py       Ollama access: retries, JSON validation, fence stripping
  rag_agent.py         per-project semantic search (Chroma, incremental indexing)
  engine/
    workspace.py       staging copy, file tools, command runner, diff and apply
    project_info.py    stack, test/run command detection, repo map
    agent_loop.py      the one-action-per-turn tool loop and code writer
    verify.py          syntax, tests and launch checks; failure snippets
    pipeline.py        LangGraph graph: intake -> plan -> execute -> verify/fix -> review -> approve
    runs.py            background runs, event log, approval, cancel
server/
  app.py               FastAPI app factory, lifespan, localhost-only guard, serves frontend/dist
  routers/             health, runs (incl. Server-Sent Events), fs (folder picker)
  schemas.py           request/response models
  deps.py              shared RunManager dependency
frontend/              React + Vite + TypeScript UI
mcp_server/server.py   MCP tools over the project in SAE_PROJECT_ROOT
rag/                   loader, chunker, embeddings, Chroma store, retriever
tests/                 offline tests (a scripted fake model; no Ollama needed)
main.py                serve | run | mcp
```

Each run's events are stored as JSONL in `.agent_store/runs/<id>/events.jsonl`,
so you can replay what the agent did.

## Tests

```powershell
venv\Scripts\python -m unittest discover -s tests -v
```

The tests use a scripted fake model, so they run without Ollama.

## Safety notes

* The server binds to `127.0.0.1` and rejects state-changing requests from other web
  origins. Do not expose it to a network: runs execute code on your machine.
* The agent runs project code (tests, entry points) in the working copy with your
  user's permissions. Review instructions and diffs as you would a colleague's.
* Dependency installation is not automatic; if a project needs packages, install
  them into its venv yourself.

## Limits

* A 3B model handles small projects and focused changes well; large refactors across
  many files are beyond it. Try `gemma3:4b` or a larger coder model if you have one.
* Verification is strongest for Python. JavaScript projects run `npm test` when a
  test script exists, but need `node_modules` installed in the project.
