import type { Mode, RunStatus } from "../api";

export const MODE_LABELS: Record<Mode, string> = {
  create: "Create project",
  modify: "Change project",
  run: "Run & fix",
  ask: "Ask a question",
};

const STATUS: Record<string, { label: string; tone: string }> = {
  queued: { label: "Queued", tone: "neutral" },
  running: { label: "Working", tone: "info" },
  waiting_approval: { label: "Needs your review", tone: "warn" },
  completed: { label: "Done", tone: "ok" },
  completed_with_failures: { label: "Applied, checks failing", tone: "warn" },
  failed: { label: "Failed", tone: "bad" },
  rejected: { label: "Rejected", tone: "neutral" },
  cancelled: { label: "Cancelled", tone: "neutral" },
  interrupted: { label: "Interrupted", tone: "neutral" },
};

export function StatusBadge({ status, compact }: { status: RunStatus; compact?: boolean }) {
  const info = STATUS[status] ?? { label: status, tone: "neutral" };
  return (
    <span className={`badge ${info.tone} ${compact ? "compact" : ""}`}>
      {status === "running" && <span className="spinner" />}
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

export function DiffView({ diff }: { diff: string }) {
  if (!diff.trim()) return <p className="muted small">No textual difference.</p>;
  return (
    <pre className="diff">
      {diff.split("\n").map((line, index) => {
        let cls = "";
        if (line.startsWith("+++") || line.startsWith("---")) cls = "meta";
        else if (line.startsWith("@@")) cls = "hunk";
        else if (line.startsWith("+")) cls = "add";
        else if (line.startsWith("-")) cls = "del";
        return (
          <div key={index} className={cls}>
            {line || " "}
          </div>
        );
      })}
    </pre>
  );
}
