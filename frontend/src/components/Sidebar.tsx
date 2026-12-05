import { useMemo, useState } from "react";
import type { Health, RunMeta } from "../api";
import { MODES, StatusBadge, ThemeSwitch, baseName, timeAgo, type ThemeChoice } from "./common";
import { Icon } from "./icons";

interface Props {
  runs: RunMeta[];
  selected: string | null;
  onSelect: (id: string | null) => void;
  health: Health | null;
  healthError: string;
  onRetryHealth: () => void;
  theme: ThemeChoice;
  onTheme: (t: ThemeChoice) => void;
}

export default function Sidebar({ runs, selected, onSelect, health, healthError, onRetryHealth, theme, onTheme }: Props) {
  const [query, setQuery] = useState("");
  const shown = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return runs;
    return runs.filter((r) => `${r.instruction} ${r.target} ${r.model}`.toLowerCase().includes(q));
  }, [runs, query]);

  return (
    <aside className="sidebar">
      <div className="brand">
        <span className="brand-mark">
          <Icon name="logo" size={18} />
        </span>
        <div>
          <div className="brand-name">Software Engineer Agent</div>
          <div className="brand-sub">Local · Ollama</div>
        </div>
      </div>

      <button className={`btn primary block ${selected === null ? "is-current" : ""}`} onClick={() => onSelect(null)}>
        <Icon name="plus" />
        New task
      </button>

      <div className="sidebar-section">
        <div className="section-label">
          History <span className="count">{runs.length}</span>
        </div>
        {runs.length > 4 && (
          <label className="search">
            <Icon name="search" size={14} />
            <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search runs" />
          </label>
        )}
      </div>

      <nav className="run-list" aria-label="Run history">
        {runs.length === 0 && <p className="empty-note">No runs yet. Start one with New task.</p>}
        {runs.length > 0 && shown.length === 0 && <p className="empty-note">Nothing matches “{query}”.</p>}
        {shown.map((run) => (
          <button
            key={run.id}
            className={`run-item ${run.id === selected ? "active" : ""}`}
            onClick={() => onSelect(run.id)}
            aria-current={run.id === selected ? "page" : undefined}
          >
            <span className="run-item-icon">
              <Icon name={MODES[run.mode]?.icon ?? "terminal"} size={14} />
            </span>
            <span className="run-item-body">
              <span className="run-item-text">{run.instruction}</span>
              <span className="run-item-meta">
                <span className="truncate">{baseName(run.target)}</span>
                <span>·</span>
                <span className="nowrap">{timeAgo(run.created)}</span>
              </span>
              <StatusBadge status={run.status} compact />
            </span>
          </button>
        ))}
      </nav>

      <div className="sidebar-foot">
        <HealthLine health={health} error={healthError} onRetry={onRetryHealth} />
        <ThemeSwitch value={theme} onChange={onTheme} />
      </div>
    </aside>
  );
}

function HealthLine({ health, error, onRetry }: { health: Health | null; error: string; onRetry: () => void }) {
  let tone = "neutral";
  let text = "Checking Ollama…";
  let title = "";
  if (error) {
    tone = "bad";
    text = "API unreachable";
    title = error;
  } else if (health && !health.ollama.ok) {
    tone = "bad";
    text = "Ollama not running";
    title = health.ollama.error ?? "";
  } else if (health && !health.model_available) {
    tone = "warn";
    text = `${health.default_model} not pulled`;
  } else if (health) {
    tone = "ok";
    text = health.default_model;
    title = "Ollama is ready";
  }
  return (
    <button className={`health ${tone}`} onClick={onRetry} title={title ? `${title} (click to re-check)` : "Click to re-check"}>
      <span className="health-dot" />
      <span className="truncate">{text}</span>
    </button>
  );
}
