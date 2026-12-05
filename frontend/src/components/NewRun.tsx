import { useEffect, useState } from "react";
import { api, type FsListing, type Health, type Mode, type RunMeta } from "../api";
import { Icon, type IconName } from "./icons";

const MODES: { id: Mode; title: string; icon: IconName; hint: string; placeholder: string }[] = [
  {
    id: "create",
    title: "Create a project",
    icon: "create",
    hint: "Builds a new project with tests in a new folder.",
    placeholder: "A command-line to-do app in Python that saves tasks to a JSON file, with add, list and done commands.",
  },
  {
    id: "modify",
    title: "Change a project",
    icon: "modify",
    hint: "Edits an existing project and runs its tests.",
    placeholder: "Add a --verbose flag to main.py that prints each file as it is processed.",
  },
  {
    id: "run",
    title: "Run & fix",
    icon: "run",
    hint: "Runs the project and its tests, and fixes what fails.",
    placeholder: "Run the project and make the failing tests pass.",
  },
  {
    id: "ask",
    title: "Ask a question",
    icon: "ask",
    hint: "Reads the code and answers. Changes nothing.",
    placeholder: "Where is the configuration loaded, and which environment variables does it read?",
  },
];

interface Props {
  health: Health | null;
  healthError: string;
  onStarted: (run: RunMeta) => void;
}

export default function NewRun({ health, healthError, onStarted }: Props) {
  const [mode, setMode] = useState<Mode>(() => (localStorage.getItem("sae.mode") as Mode) || "modify");
  const [folder, setFolder] = useState(() => localStorage.getItem("sae.folder") || "");
  const [projectName, setProjectName] = useState("");
  const [instruction, setInstruction] = useState("");
  const [model, setModel] = useState("");
  const [fixRounds, setFixRounds] = useState(4);
  const [picking, setPicking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (health && !model) setModel(health.default_model);
  }, [health, model]);

  const current = MODES.find((m) => m.id === mode)!;
  const canStart = Boolean(instruction.trim() && folder.trim() && (mode !== "create" || projectName.trim()));

  const start = async () => {
    setBusy(true);
    setError("");
    try {
      localStorage.setItem("sae.mode", mode);
      localStorage.setItem("sae.folder", folder);
      const run = await api.start({
        mode,
        instruction,
        workspace: folder,
        project_name: mode === "create" ? projectName : "",
        model,
        max_fix_rounds: fixRounds,
      });
      onStarted(run);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const models = health?.chat_models.length ? health.chat_models : health ? [health.default_model] : [];
  const setupProblem = healthError
    ? `The API is not reachable (${healthError}). Is the server running?`
    : health && !health.ollama.ok
      ? "Ollama is not running. Start it, then reload this page."
      : health && !health.model_available
        ? `The model ${health.default_model} is not installed. Run: ollama pull ${health.default_model}`
        : "";

  return (
    <div className="page narrow">
      <header className="page-head">
        <div className="eyebrow">New task</div>
        <h1>What should the agent do?</h1>
        <p className="lead">
          It works in small, checked steps on a private copy of your project. Nothing in your folder changes until you
          review the diff and approve it.
        </p>
      </header>

      {setupProblem && (
        <div className="callout warn">
          <Icon name="alert" />
          <div>{setupProblem}</div>
        </div>
      )}

      <div className="mode-grid" role="radiogroup" aria-label="Task type">
        {MODES.map((m) => (
          <button
            key={m.id}
            role="radio"
            aria-checked={m.id === mode}
            className={`mode-card ${m.id === mode ? "active" : ""}`}
            onClick={() => setMode(m.id)}
          >
            <span className="mode-icon">
              <Icon name={m.icon} size={18} />
            </span>
            <strong>{m.title}</strong>
            <span className="mode-hint">{m.hint}</span>
          </button>
        ))}
      </div>

      <section className="card form-card">
        <div className="field">
          <label htmlFor="folder">{mode === "create" ? "Parent folder" : "Project folder"}</label>
          <div className="input-group">
            <span className="input-icon">
              <Icon name="folder" />
            </span>
            <input
              id="folder"
              className="mono"
              value={folder}
              onChange={(e) => setFolder(e.target.value)}
              placeholder="D:\code\my-project"
            />
            <button className="btn" onClick={() => setPicking(true)}>
              Browse
            </button>
          </div>
          {mode === "create" && <p className="help">The new project folder is created inside this one.</p>}
        </div>

        {mode === "create" && (
          <div className="field">
            <label htmlFor="name">New project folder name</label>
            <input
              id="name"
              className="mono"
              value={projectName}
              onChange={(e) => setProjectName(e.target.value)}
              placeholder="todo-cli"
            />
          </div>
        )}

        <div className="field">
          <label htmlFor="instruction">Instruction</label>
          <textarea
            id="instruction"
            rows={5}
            value={instruction}
            onChange={(e) => setInstruction(e.target.value)}
            placeholder={current.placeholder}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && canStart && !busy) start();
            }}
          />
          <p className="help">Be specific: name files, commands and the result you expect.</p>
        </div>

        <div className="field-row">
          <div className="field grow">
            <label htmlFor="model">Model</label>
            <select id="model" value={model} onChange={(e) => setModel(e.target.value)}>
              {models.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
          </div>
          {mode !== "ask" && (
            <div className="field">
              <label htmlFor="rounds">Fix attempts</label>
              <input
                id="rounds"
                className="number"
                type="number"
                min={0}
                max={10}
                value={fixRounds}
                onChange={(e) => setFixRounds(Number(e.target.value))}
              />
            </div>
          )}
        </div>

        {error && (
          <div className="callout bad">
            <Icon name="alert" />
            <div>{error}</div>
          </div>
        )}

        <footer className="form-foot">
          <span className="note">
            <Icon name="shield" size={15} />
            {mode === "ask" ? "Read-only: no files are changed." : "Runs on a private copy. You approve every change."}
          </span>
          <span className="kbd-hint">
            <kbd>Ctrl</kbd> + <kbd>Enter</kbd>
          </span>
          <button className="btn primary" disabled={!canStart || busy} onClick={start}>
            {busy ? <span className="spinner" /> : <Icon name={current.icon} />}
            {busy ? "Starting…" : "Start task"}
          </button>
        </footer>
      </section>

      {picking && (
        <FolderPicker
          start={folder}
          onCancel={() => setPicking(false)}
          onPick={(path) => {
            setFolder(path);
            setPicking(false);
          }}
        />
      )}
    </div>
  );
}

function FolderPicker({ start, onPick, onCancel }: { start: string; onPick: (p: string) => void; onCancel: () => void }) {
  const [listing, setListing] = useState<FsListing | null>(null);
  const [error, setError] = useState("");

  const open = (path: string) => {
    api
      .list(path)
      .then((l) => {
        setListing(l);
        setError("");
      })
      .catch((e: Error) => setError(e.message));
  };

  useEffect(() => {
    api
      .list(start)
      .then(setListing)
      .catch(() => open(""));
  }, [start]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onCancel();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onCancel]);

  const folders = listing?.entries.filter((e) => e.dir) ?? [];

  return (
    <div className="modal-backdrop" onClick={onCancel}>
      <div className="modal" role="dialog" aria-modal="true" aria-label="Choose a folder" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h3>Choose a folder</h3>
          <button className="btn icon ghost" onClick={onCancel} aria-label="Close">
            <Icon name="x" />
          </button>
        </div>
        <div className="crumb mono">{listing?.path || "This computer"}</div>
        {error && (
          <div className="callout bad">
            <Icon name="alert" />
            <div>{error}</div>
          </div>
        )}
        <ul className="fs-list">
          {listing?.parent !== null && listing?.parent !== undefined && (
            <li>
              <button onClick={() => open(listing.parent ?? "")}>
                <Icon name="up" />
                Up one level
              </button>
            </li>
          )}
          {folders.map((entry) => (
            <li key={entry.path}>
              <button onClick={() => open(entry.path)}>
                <Icon name="folder" />
                <span className="truncate">{entry.name}</span>
                <Icon name="chevronRight" className="trail" />
              </button>
            </li>
          ))}
          {listing && folders.length === 0 && <li className="empty-note">No sub-folders here.</li>}
        </ul>
        <div className="modal-foot">
          <button className="btn" onClick={onCancel}>
            Cancel
          </button>
          <button className="btn primary" disabled={!listing?.path} onClick={() => listing && onPick(listing.path)}>
            Use this folder
          </button>
        </div>
      </div>
    </div>
  );
}
