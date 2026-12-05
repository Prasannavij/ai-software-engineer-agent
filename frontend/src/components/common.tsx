import { useEffect, useState } from "react";
import type { Mode, RunStatus } from "../api";
import { Icon, type IconName } from "./icons";

export const MODES: Record<Mode, { label: string; icon: IconName }> = {
  create: { label: "Create project", icon: "create" },
  modify: { label: "Change project", icon: "modify" },
  run: { label: "Run & fix", icon: "run" },
  ask: { label: "Ask a question", icon: "ask" },
};

export const MODE_LABELS: Record<Mode, string> = {
  create: MODES.create.label,
  modify: MODES.modify.label,
  run: MODES.run.label,
  ask: MODES.ask.label,
};

const STATUS: Record<string, { label: string; tone: string }> = {
  queued: { label: "Queued", tone: "neutral" },
  running: { label: "Working", tone: "info" },
  waiting_approval: { label: "Needs review", tone: "warn" },
  completed: { label: "Done", tone: "ok" },
  completed_with_failures: { label: "Applied, checks failing", tone: "warn" },
  failed: { label: "Failed", tone: "bad" },
  rejected: { label: "Rejected", tone: "neutral" },
  cancelled: { label: "Cancelled", tone: "neutral" },
  interrupted: { label: "Interrupted", tone: "neutral" },
};

export function statusTone(status: RunStatus): string {
  return STATUS[status]?.tone ?? "neutral";
}

export function StatusBadge({ status, compact }: { status: RunStatus; compact?: boolean }) {
  const info = STATUS[status] ?? { label: status, tone: "neutral" };
  return (
    <span className={`badge ${info.tone} ${compact ? "compact" : ""}`}>
      {status === "running" ? <span className="spinner" /> : <span className="badge-dot" />}
      {info.label}
    </span>
  );
}

export function ModeChip({ mode }: { mode: Mode }) {
  const info = MODES[mode] ?? { label: mode, icon: "terminal" as IconName };
  return (
    <span className="chip">
      <Icon name={info.icon} size={13} />
      {info.label}
    </span>
  );
}

export function timeAgo(seconds: number): string {
  const diff = Date.now() / 1000 - seconds;
  if (diff < 60) return "just now";
  if (diff < 3600) return `${Math.floor(diff / 60)} min ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} h ago`;
  return new Date(seconds * 1000).toLocaleDateString();
}

export function baseName(path: string): string {
  return path.split(/[\\/]/).filter(Boolean).pop() ?? path;
}

/* ------------------------------------------------------------------ theme */
export type ThemeChoice = "light" | "dark" | "system";

export function useTheme(): [ThemeChoice, (t: ThemeChoice) => void] {
  const [choice, setChoice] = useState<ThemeChoice>(
    () => (localStorage.getItem("sae.theme") as ThemeChoice) || "system",
  );
  useEffect(() => {
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const apply = () => {
      const dark = choice === "dark" || (choice === "system" && media.matches);
      document.documentElement.dataset.theme = dark ? "dark" : "light";
    };
    apply();
    localStorage.setItem("sae.theme", choice);
    media.addEventListener("change", apply);
    return () => media.removeEventListener("change", apply);
  }, [choice]);
  return [choice, setChoice];
}

export function ThemeSwitch({ value, onChange }: { value: ThemeChoice; onChange: (t: ThemeChoice) => void }) {
  const options: { id: ThemeChoice; icon: IconName; label: string }[] = [
    { id: "light", icon: "sun", label: "Light" },
    { id: "dark", icon: "moon", label: "Dark" },
    { id: "system", icon: "monitor", label: "System" },
  ];
  return (
    <div className="segmented small" role="radiogroup" aria-label="Theme">
      {options.map((o) => (
        <button
          key={o.id}
          role="radio"
          aria-checked={value === o.id}
          className={value === o.id ? "active" : ""}
          onClick={() => onChange(o.id)}
          title={`${o.label} theme`}
        >
          <Icon name={o.icon} size={14} />
        </button>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------------- diff */
type DiffLine = { kind: "add" | "del" | "ctx" | "hunk"; text: string; old?: number; new?: number };

export function parseDiff(diff: string): { lines: DiffLine[]; added: number; removed: number } {
  const lines: DiffLine[] = [];
  let oldNo = 0;
  let newNo = 0;
  let added = 0;
  let removed = 0;
  for (const raw of diff.split("\n")) {
    if (raw.startsWith("+++") || raw.startsWith("---")) continue;
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/.exec(raw);
    if (hunk) {
      oldNo = Number(hunk[1]);
      newNo = Number(hunk[2]);
      lines.push({ kind: "hunk", text: raw });
    } else if (raw.startsWith("+")) {
      lines.push({ kind: "add", text: raw.slice(1), new: newNo++ });
      added++;
    } else if (raw.startsWith("-")) {
      lines.push({ kind: "del", text: raw.slice(1), old: oldNo++ });
      removed++;
    } else if (raw.startsWith("\\")) {
      lines.push({ kind: "hunk", text: raw });
    } else if (lines.length) {
      lines.push({ kind: "ctx", text: raw.slice(1), old: oldNo++, new: newNo++ });
    }
  }
  while (lines.length && lines[lines.length - 1].kind === "ctx" && !lines[lines.length - 1].text) lines.pop();
  return { lines, added, removed };
}

export function DiffStat({ added, removed }: { added: number; removed: number }) {
  return (
    <span className="diffstat">
      {added > 0 && <span className="plus">+{added}</span>}
      {removed > 0 && <span className="minus">−{removed}</span>}
    </span>
  );
}

export function DiffView({ diff }: { diff: string }) {
  if (!diff.trim()) return <p className="empty-note">No textual difference.</p>;
  const { lines } = parseDiff(diff);
  return (
    <div className="diff" role="table">
      {lines.map((line, index) =>
        line.kind === "hunk" ? (
          <div key={index} className="diff-line hunk">
            <span className="gutter" />
            <span className="gutter" />
            <span className="code">{line.text}</span>
          </div>
        ) : (
          <div key={index} className={`diff-line ${line.kind}`}>
            <span className="gutter">{line.old ?? ""}</span>
            <span className="gutter">{line.new ?? ""}</span>
            <span className="code">
              <span className="sign">{line.kind === "add" ? "+" : line.kind === "del" ? "−" : " "}</span>
              {line.text || " "}
            </span>
          </div>
        ),
      )}
    </div>
  );
}
