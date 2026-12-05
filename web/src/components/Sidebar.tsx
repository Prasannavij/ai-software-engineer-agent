import type { RunMeta } from "../api";
import { MODE_LABELS, StatusBadge, timeAgo } from "./common";

interface Props {
  runs: RunMeta[];
  selected: string | null;
  onSelect: (id: string | null) => void;
}

export default function Sidebar({ runs, selected, onSelect }: Props) {
  return (
    <aside className="sidebar">
      <button className="primary wide" onClick={() => onSelect(null)}>
        + New task
      </button>
      <div className="sidebar-title">History</div>
      {runs.length === 0 && <p className="muted small">No runs yet.</p>}
      <ul className="run-list">
        {runs.map((run) => (
          <li key={run.id}>
            <button className={`run-item ${run.id === selected ? "active" : ""}`} onClick={() => onSelect(run.id)}>
              <div className="run-item-top">
                <span className="muted small">{MODE_LABELS[run.mode] ?? run.mode}</span>
                <StatusBadge status={run.status} compact />
              </div>
              <div className="run-item-text">{run.instruction}</div>
              <div className="muted small">
                {run.target.split(/[\\/]/).pop()} · {timeAgo(run.created)}
              </div>
            </button>
          </li>
        ))}
      </ul>
    </aside>
  );
}
