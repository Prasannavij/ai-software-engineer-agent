import { useCallback, useEffect, useState } from "react";
import { api, type Health, type RunMeta } from "./api";
import { useTheme } from "./components/common";
import NewRun from "./components/NewRun";
import RunView from "./components/RunView";
import Sidebar from "./components/Sidebar";

export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [healthError, setHealthError] = useState("");
  const [runs, setRuns] = useState<RunMeta[]>([]);
  const [selected, setSelected] = useState<string | null>(() => new URLSearchParams(location.search).get("run"));
  const [theme, setTheme] = useTheme();

  const refreshRuns = useCallback(() => {
    api.runs().then(setRuns).catch(() => undefined);
  }, []);

  const refreshHealth = useCallback(() => {
    api
      .health()
      .then((h) => {
        setHealth(h);
        setHealthError("");
      })
      .catch((e: Error) => setHealthError(e.message));
  }, []);

  useEffect(() => {
    refreshHealth();
    refreshRuns();
  }, [refreshHealth, refreshRuns]);

  const select = (id: string | null) => {
    setSelected(id);
    const url = new URL(location.href);
    if (id) url.searchParams.set("run", id);
    else url.searchParams.delete("run");
    history.replaceState(null, "", url);
  };

  return (
    <div className="app">
      <Sidebar
        runs={runs}
        selected={selected}
        onSelect={select}
        health={health}
        healthError={healthError}
        onRetryHealth={refreshHealth}
        theme={theme}
        onTheme={setTheme}
      />
      <main className="main">
        {selected ? (
          <RunView
            key={selected}
            runId={selected}
            onChanged={refreshRuns}
            onDeleted={() => {
              select(null);
              refreshRuns();
            }}
          />
        ) : (
          <NewRun
            health={health}
            healthError={healthError}
            onStarted={(run) => {
              refreshRuns();
              select(run.id);
            }}
          />
        )}
      </main>
    </div>
  );
}
