export type Mode = "create" | "modify" | "run" | "ask";

export type RunStatus =
  | "queued"
  | "running"
  | "waiting_approval"
  | "completed"
  | "completed_with_failures"
  | "failed"
  | "rejected"
  | "cancelled"
  | "interrupted"
  | string;

export interface RunMeta {
  id: string;
  mode: Mode;
  instruction: string;
  target: string;
  model: string;
  created: number;
  status: RunStatus;
  summary: string;
  event_count: number;
}

export interface Check {
  name: string;
  ok: boolean;
  command: string;
  output: string;
}

// Events are a tagged union on `type`; extra fields vary by type.
export interface RunEvent {
  seq: number;
  time: number;
  type: string;
  [key: string]: unknown;
}

export interface Change {
  path: string;
  status: "added" | "modified" | "deleted";
  diff: string;
}

export interface Health {
  ollama: { ok: boolean; models: string[]; error?: string };
  chat_models: string[];
  default_model: string;
  model_available: boolean;
  embed_model: string;
  home: string;
}

export interface FsListing {
  path: string;
  parent: string | null;
  entries: { name: string; path: string; dir: boolean }[];
}

export interface StartRunBody {
  mode: Mode;
  instruction: string;
  workspace: string;
  project_name: string;
  model: string;
  max_fix_rounds: number;
}

export const ACTIVE = new Set(["queued", "running", "waiting_approval"]);

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      if (typeof body.detail === "string") detail = body.detail;
      else if (Array.isArray(body.detail)) detail = body.detail.map((d: { msg: string }) => d.msg).join("; ");
    } catch {
      /* keep the status text */
    }
    throw new Error(detail);
  }
  return response.status === 204 ? (undefined as T) : ((await response.json()) as T);
}

export const api = {
  health: () => request<Health>("/api/health"),
  runs: () => request<RunMeta[]>("/api/runs"),
  run: (id: string) => request<RunMeta & { events: RunEvent[] }>(`/api/runs/${id}`),
  start: (body: StartRunBody) => request<RunMeta>("/api/runs", { method: "POST", body: JSON.stringify(body) }),
  changes: (id: string) => request<Change[]>(`/api/runs/${id}/changes`),
  decide: (id: string, approved: boolean, files: string[] | null) =>
    request<RunMeta>(`/api/runs/${id}/decision`, { method: "POST", body: JSON.stringify({ approved, files }) }),
  cancel: (id: string) => request<RunMeta>(`/api/runs/${id}/cancel`, { method: "POST" }),
  remove: (id: string) => request<void>(`/api/runs/${id}`, { method: "DELETE" }),
  list: (path: string) => request<FsListing>(`/api/fs/list?path=${encodeURIComponent(path)}`),
};

/** Follow a run's events with Server-Sent Events, resuming after `after`. */
export function followRun(id: string, after: number, onEvent: (e: RunEvent) => void, onEnd: () => void): () => void {
  const source = new EventSource(`/api/runs/${id}/events?after=${after}`);
  source.addEventListener("run", (message) => onEvent(JSON.parse((message as MessageEvent).data)));
  source.addEventListener("end", () => {
    source.close();
    onEnd();
  });
  return () => source.close();
}
