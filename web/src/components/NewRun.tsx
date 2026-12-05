import { useEffect, useState } from "react";
import { api, type FsListing, type Health, type Mode, type RunMeta } from "../api";

const MODES: { id: Mode; title: string; hint: string; placeholder: string }[] = [
  {
    id: "create",
    title: "Create a project",
    hint: "Builds a new project in an empty folder, with tests, then shows you every file before writing it.",
    placeholder: "A command-line to-do app in Python that saves tasks to a JSON file, with add, list and done commands.",
  },
  {
    id: "modify",
    title: "Change a project",
    hint: "Edits an existing project step by step, runs its tests, and shows you the diff before applying it.",
    placeholder: "Add a --verbose flag to main.py that prints each file as it is processed.",
  },
  {
    id: "run",
    title: "Run & fix",
    hint: "Runs the project and its tests. If anything fails, it fixes the cause and runs them again.",
    placeholder: "Run the project and make the failing tests pass.",
  },
  {
    id: "ask",
    title: "Ask a question",
    hint: "Reads the project and answers. Never changes files.",
    placeholder: "Where is the configuration loaded, and which environment variables does it read?",
  },
];

interface Props {
  health: Health | null;
  onStarted: (run: RunMeta) => void;
}

export default function NewRun({ health, onStarted }: Props) {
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
  const canStart = instruction.trim() && folder.trim() && (mode !== "create" || projectName.trim());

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

  return (
    <div className="panel narrow">
      <h1>What should the agent do?</h1>
      <div className="mode-grid">
        {MODES.map((m) => (
          <button key={m.id} className={`mode-card ${m.id === mode ? "active" : ""}`} onClick={() => setMode(m.id)}>
            <strong>{m.title}</strong>
            <span>{m.hint}</span>
          </button>
        ))}
      </div>

      <label className="field">
        <span>{mode === "create" ? "Parent folder (the new project goes inside it)" : "Project folder"}</span>
        <div className="row">
          <input value={folder} onChange={(e) => setFolder(e.target.value)} placeholder="D:\\code\\my-project" />
          <button onClick={() => setPicking(true)}>Browse…</button>
        </div>
      </label>

      {mode === "create" && (
        <label className="field">
          <span>New project folder name</span>
          <input value={projectName} onChange={(e) => setProjectName(e.target.value)} placeholder="todo-cli" />
        </label>
      )}

      <label className="field">
        <span>Instruction</span>
        <textarea
          rows={5}
          value={instruction}
          onChange={(e) => setInstruction(e.target.value)}
          placeholder={current.placeholder}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && canStart && !busy) start();
          }}
        />
      </label>

      <div className="row gap">
        <label className="field grow">
          <span>Model</span>
          <select value={model} onChange={(e) => setModel(e.target.value)}>
            {models.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </select>
        </label>
        {mode !== "ask" && (
          <label className="field">
            <span>Fix attempts</span>
            <input
              type="number"
              min={0}
              max={10}
              value={fixRounds}
              onChange={(e) => setFixRounds(Number(e.target.value))}
            />
          </label>
        )}
      </div>

      {error && <div className="alert bad">{error}</div>}
      <div className="row end">
        <span className="muted small">
          {mode === "ask" ? "Read-only." : "Works on a private copy; nothing touches your folder until you approve."}
        </span>
        <button className="primary" disabled={!canStart || busy} onClick={start}>
          {busy ? "Starting…" : "Start"}
        </button>
      </div>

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

  return (
    <div className="modal-backdrop" onClick={onCancel}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <strong>Choose a folder</strong>
          <code className="path">{listing?.path || "This computer"}</code>
        </div>
        {error && <div className="alert bad">{error}</div>}
        <ul className="fs-list">
          {listing?.parent !== null && listing?.parent !== undefined && (
            <li>
              <button onClick={() => open(listing.parent ?? "")}>⬑ ..</button>
            </li>
          )}
          {listing?.entries
            .filter((e) => e.dir)
            .map((entry) => (
              <li key={entry.path}>
                <button onClick={() => open(entry.path)}>📁 {entry.name}</button>
              </li>
            ))}
        </ul>
        <div className="row end">
          <button onClick={onCancel}>Cancel</button>
          <button className="primary" disabled={!listing?.path} onClick={() => listing && onPick(listing.path)}>
            Use this folder
          </button>
        </div>
      </div>
    </div>
  );
}
