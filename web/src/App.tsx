import { useCallback, useEffect, useState } from "react";
import { api, type Health, type RunMeta } from "./api";
import NewRun from "./components/NewRun";
import RunView from "./components/RunView";
import Sidebar from "./components/Sidebar";

export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [healthError, setHealthError] = useState("");
  const [runs, setRuns] = useState<RunMeta[]>([]);
  const [selected, setSelected] = useState<string | null>(() => new URLSearchParams(location.search).get("run"));

  const refreshRuns = useCallback(() => {
    api.runs().then(setRuns).catch(() => undefined);
  }, []);

  useEffect(() => {
    api
      .health()
      .then((h) => {
        setHealth(h);
        setHealthError("");
      })
      .catch((e: Error) => setHealthError(e.message));
    refreshRuns();
  }, [refreshRuns]);

  const select = (id: string | null) => {
    setSelected(id);
    const url = new URL(location.href);
    if (id) url.searchParams.set("run", id);
    else url.searchParams.delete("run");
    history.replaceState(null, "", url);
  };

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="logo">{"</>"}</span>
          AI Software Engineer
        </div>
        <OllamaStatus health={health} error={healthError} />
      </header>
      <div className="body">
        <Sidebar runs={runs} selected={selected} onSelect={select} />
        <main className="main">
          {selected ? (
            <RunView key={selected} runId={selected} onChanged={refreshRuns} onDeleted={() => { select(null); refreshRuns(); }} />
          ) : (
            <NewRun
              health={health}
              onStarted={(run) => {
                refreshRuns();
                select(run.id);
              }}
            />
          )}
        </main>
      </div>
    </div>
  );
}

function OllamaStatus({ health, error }: { health: Health | null; error: string }) {
  if (error) return <span className="pill bad">API unreachable: {error}</span>;
  if (!health) return <span className="pill">Checking Ollama…</span>;
  if (!health.ollama.ok) return <span className="pill bad" title={health.ollama.error}>Ollama is not running</span>;
  if (!health.model_available)
    return (
      <span className="pill warn">
        Model {health.default_model} not pulled: run <code>ollama pull {health.default_model}</code>
      </span>
    );
  return <span className="pill ok">Ollama ready · {health.default_model}</span>;
}
