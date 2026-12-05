import { useEffect, useMemo, useRef, useState } from "react";
import { ACTIVE, api, followRun, type Change, type Check, type RunEvent, type RunMeta } from "../api";
import { DiffView, MODE_LABELS, StatusBadge } from "./common";

interface Props {
  runId: string;
  onChanged: () => void;
  onDeleted: () => void;
}

export default function RunView({ runId, onChanged, onDeleted }: Props) {
  const [meta, setMeta] = useState<RunMeta | null>(null);
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [error, setError] = useState("");
  const [tab, setTab] = useState<"activity" | "changes">("activity");
  const seqs = useRef(new Set<number>());

  // Load the run, then follow new events live.
  useEffect(() => {
    let stop: (() => void) | undefined;
    let cancelled = false;
    api
      .run(runId)
      .then((run) => {
        if (cancelled) return;
        const { events: initial, ...rest } = run;
        seqs.current = new Set(initial.map((e) => e.seq));
        setEvents(initial);
        setMeta(rest);
        if (ACTIVE.has(rest.status)) {
          stop = followRun(
            runId,
            initial.length,
            (event) => {
              if (seqs.current.has(event.seq)) return;
              seqs.current.add(event.seq);
              setEvents((prev) => [...prev, event]);
              if (event.type === "status") {
                setMeta((m) => (m ? { ...m, status: String(event.status), summary: String(event.summary ?? "") } : m));
                onChanged();
              }
            },
            () => onChanged(),
          );
        }
      })
      .catch((e: Error) => setError(e.message));
    return () => {
      cancelled = true;
      stop?.();
    };
  }, [runId, onChanged]);

  const status = meta?.status ?? "queued";
  useEffect(() => {
    if (status === "waiting_approval") setTab("changes");
  }, [status]);

  if (error) return <div className="panel"><div className="alert bad">{error}</div></div>;
  if (!meta) return <div className="panel muted">Loading…</div>;

  const hasChanges = events.some((e) => e.type === "changes" && Array.isArray(e.files) && e.files.length > 0);
  const answer = [...events].reverse().find((e) => e.type === "answer");

  return (
    <div className="panel">
      <div className="run-head">
        <div>
          <div className="muted small">
            {MODE_LABELS[meta.mode]} · <code>{meta.target}</code> · {meta.model}
          </div>
          <h2 className="instruction">{meta.instruction}</h2>
        </div>
        <div className="run-head-actions">
          <StatusBadge status={status} />
          {ACTIVE.has(status) ? (
            <button onClick={() => api.cancel(runId).catch((e: Error) => setError(e.message))}>Cancel</button>
          ) : (
            <button
              className="ghost"
              onClick={() => {
                if (confirm("Delete this run's history and its private working copy?"))
                  api.remove(runId).then(onDeleted).catch((e: Error) => setError(e.message));
              }}
            >
              Delete
            </button>
          )}
        </div>
      </div>

      {meta.summary && !ACTIVE.has(status) && (
        <div className={`alert ${status === "completed" ? "ok" : status === "failed" ? "bad" : "neutral"}`}>
          {meta.summary}
        </div>
      )}
      {answer && <div className="answer">{String(answer.text)}</div>}

      <Progress events={events} />

      {meta.mode !== "ask" && (
        <div className="tabs">
          <button className={tab === "activity" ? "active" : ""} onClick={() => setTab("activity")}>
            Activity
          </button>
          <button className={tab === "changes" ? "active" : ""} onClick={() => setTab("changes")} disabled={!hasChanges}>
            Changes {status === "waiting_approval" && <span className="dot" />}
          </button>
        </div>
      )}

      {tab === "changes" && hasChanges ? (
        <ChangesPanel runId={runId} status={status} events={events} onDecided={onChanged} />
      ) : (
        <Timeline events={events} live={ACTIVE.has(status)} />
      )}
    </div>
  );
}

/* ---------------------------------------------------------------- progress */
function Progress({ events }: { events: RunEvent[] }) {
  const plan = [...events].reverse().find((e) => e.type === "plan");
  const steps = (plan?.steps as string[] | undefined) ?? [];
  const started = new Set(events.filter((e) => e.type === "step_start").map((e) => Number(e.index)));
  const ended = new Map(events.filter((e) => e.type === "step_end" && Number(e.index) > 0).map((e) => [Number(e.index), e]));
  const verifications = events.filter((e) => e.type === "verification");
  const last = verifications[verifications.length - 1];
  if (!steps.length && !last) return null;
  return (
    <div className="progress">
      {steps.length > 0 && (
        <div className="progress-block">
          <div className="label">Plan</div>
          <ol className="plan">
            {steps.map((step, i) => {
              const n = i + 1;
              const end = ended.get(n);
              const state = end ? (end.finished ? "done" : "partial") : started.has(n) ? "active" : "todo";
              return (
                <li key={n} className={state}>
                  <span className="mark">{state === "done" ? "✓" : state === "partial" ? "!" : state === "active" ? "●" : "○"}</span>
                  {step}
                </li>
              );
            })}
          </ol>
        </div>
      )}
      {last && (
        <div className="progress-block">
          <div className="label">
            Checks {verifications.length > 1 && <span className="muted">(run {verifications.length})</span>}
          </div>
          <ul className="checks">
            {(last.checks as Check[]).map((c) => (
              <li key={c.name} className={c.ok ? "ok" : "bad"}>
                {c.ok ? "✓" : "✗"} {c.name} <code>{c.command}</code>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/* ---------------------------------------------------------------- timeline */
function Timeline({ events, live }: { events: RunEvent[]; live: boolean }) {
  const end = useRef<HTMLDivElement>(null);
  const [follow, setFollow] = useState(true);
  useEffect(() => {
    if (live && follow) end.current?.scrollIntoView({ block: "end" });
  }, [events.length, live, follow]);

  const items = useMemo(() => buildItems(events), [events]);
  return (
    <div className="timeline" onWheel={(e) => e.deltaY < 0 && setFollow(false)}>
      {items.map((item) => (
        <TimelineItem key={item.key} item={item} />
      ))}
      {live && (
        <div className="muted small working">
          <span className="spinner" /> working… small local models are slow; this can take a while.
          {!follow && (
            <button className="link" onClick={() => setFollow(true)}>
              follow
            </button>
          )}
        </div>
      )}
      <div ref={end} />
    </div>
  );
}

type Item =
  | { key: string; kind: "event"; event: RunEvent }
  | { key: string; kind: "action"; action: RunEvent; observation?: RunEvent; diff?: RunEvent };

function buildItems(events: RunEvent[]): Item[] {
  const items: Item[] = [];
  let open: Extract<Item, { kind: "action" }> | null = null;
  for (const event of events) {
    if (event.type === "action") {
      open = { key: `a${event.seq}`, kind: "action", action: event };
      items.push(open);
    } else if (event.type === "observation" && open) {
      open.observation = event;
      open = null;
    } else if (event.type === "file_changed" && open) {
      open.diff = event;
    } else if (!["status", "decision"].includes(event.type)) {
      items.push({ key: `e${event.seq}`, kind: "event", event });
    }
  }
  return items;
}

function TimelineItem({ item }: { item: Item }) {
  const [open, setOpen] = useState(false);
  if (item.kind === "action") {
    const text = String(item.observation?.text ?? "");
    const failed = text.startsWith("ERROR");
    return (
      <div className={`tl action ${failed ? "failed" : ""}`}>
        <button className="tl-row" onClick={() => setOpen(!open)}>
          <span className="tool">{String(item.action.tool)}</span>
          <span className="desc">{String(item.action.description).replace(/^\w+\(/, "(")}</span>
          {!item.observation && <span className="spinner" />}
          <span className="chev">{open ? "▾" : "▸"}</span>
        </button>
        {item.action.thought ? <div className="thought">{String(item.action.thought)}</div> : null}
        {open && (
          <div className="tl-detail">
            {item.diff ? <DiffView diff={String(item.diff.diff)} /> : <pre className="output">{text || "…"}</pre>}
            {item.diff && <pre className="output">{text.split("\nDiff:")[0]}</pre>}
          </div>
        )}
      </div>
    );
  }
  const e = item.event;
  switch (e.type) {
    case "started":
      return <div className="tl note">Started on <code>{String(e.target)}</code> with {String(e.model)}</div>;
    case "phase":
      return <div className="tl phase">{String(e.message)}</div>;
    case "project_info":
      return (
        <div className="tl note">
          {String(e.files)} files · tests: <code>{String(e.test_command || "none")}</code> · run:{" "}
          <code>{String(e.run_command || "none")}</code>
          {(e.notes as string[]).map((n) => (
            <div key={n} className="muted">{n}</div>
          ))}
        </div>
      );
    case "plan":
      return null; // shown in the progress card
    case "step_start":
      return (
        <div className="tl step">
          Task {String(e.index)} of {String(e.total)}: {String(e.task)}
        </div>
      );
    case "step_end":
      return e.summary ? <div className="tl note">↳ {String(e.summary)}</div> : null;
    case "verification":
      return <VerificationCard event={e} />;
    case "changes":
      return (
        <div className="tl note">
          {(e.files as unknown[]).length} file(s) changed in the working copy.
        </div>
      );
    case "approval_required":
      return <div className="tl warn">Waiting for your review in the Changes tab.</div>;
    case "applied":
      return (
        <div className="tl ok">
          Applied {(e.files as string[]).length} file(s). Backups of replaced files: <code>{String(e.backup_dir)}</code>
        </div>
      );
    case "error":
      return <div className="tl bad">{String(e.message)}</div>;
    case "log":
      return <div className="tl note">{String(e.message)}</div>;
    case "done":
      return <div className={`tl ${e.status === "completed" ? "ok" : "note"}`}>{String(e.summary)}</div>;
    default:
      return null;
  }
}

function VerificationCard({ event }: { event: RunEvent }) {
  const checks = event.checks as Check[];
  return (
    <div className={`tl verify ${event.passed ? "ok" : "bad"}`}>
      <strong>{event.passed ? "All checks passed" : "Checks failed"}</strong>
      {checks.map((check) => (
        <details key={check.name} open={!check.ok}>
          <summary>
            {check.ok ? "✓" : "✗"} {check.name} <code>{check.command}</code>
          </summary>
          <pre className="output">{check.output}</pre>
        </details>
      ))}
    </div>
  );
}

/* ----------------------------------------------------------------- changes */
function ChangesPanel({
  runId,
  status,
  events,
  onDecided,
}: {
  runId: string;
  status: string;
  events: RunEvent[];
  onDecided: () => void;
}) {
  const [changes, setChanges] = useState<Change[] | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [openFile, setOpenFile] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const review = [...events].reverse().find((e) => e.type === "changes")?.review as string | undefined;
  const lastVerify = [...events].reverse().find((e) => e.type === "verification");
  const waiting = status === "waiting_approval";

  useEffect(() => {
    api
      .changes(runId)
      .then((c) => {
        setChanges(c);
        setSelected(new Set(c.map((x) => x.path)));
        setOpenFile(c[0]?.path ?? null);
      })
      .catch((e: Error) => setError(e.message));
  }, [runId, status]);

  const decide = async (approved: boolean) => {
    setBusy(true);
    setError("");
    try {
      await api.decide(runId, approved, approved ? [...selected] : null);
      onDecided();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (error) return <div className="alert bad">{error}</div>;
  if (!changes) return <p className="muted">Loading changes…</p>;
  if (!changes.length)
    return <p className="muted">{waiting ? "No differences." : "The working copy now matches your project."}</p>;

  const current = changes.find((c) => c.path === openFile);
  return (
    <div className="changes">
      {waiting && (
        <div className={`alert ${lastVerify?.passed ? "ok" : "warn"}`}>
          {lastVerify?.passed
            ? "All checks passed in the working copy. Review the diff, then apply the files you want."
            : "Some checks were still failing after the fix attempts. You can still apply the changes, or reject them."}
        </div>
      )}
      {review && (
        <details className="review" open>
          <summary>Reviewer notes (model-written, advisory)</summary>
          <pre>{review}</pre>
        </details>
      )}
      <div className="changes-grid">
        <ul className="file-list">
          {changes.map((change) => (
            <li key={change.path} className={change.path === openFile ? "active" : ""}>
              {waiting && (
                <input
                  type="checkbox"
                  checked={selected.has(change.path)}
                  onChange={(e) => {
                    const next = new Set(selected);
                    if (e.target.checked) next.add(change.path);
                    else next.delete(change.path);
                    setSelected(next);
                  }}
                />
              )}
              <button onClick={() => setOpenFile(change.path)}>
                <span className={`st ${change.status}`}>{change.status[0].toUpperCase()}</span>
                {change.path}
              </button>
            </li>
          ))}
        </ul>
        <div className="diff-pane">{current && <DiffView diff={current.diff} />}</div>
      </div>
      {waiting && (
        <div className="row end sticky">
          <button className="danger" disabled={busy} onClick={() => decide(false)}>
            Reject all
          </button>
          <button className="primary" disabled={busy || selected.size === 0} onClick={() => decide(true)}>
            Apply {selected.size} of {changes.length} file(s)
          </button>
        </div>
      )}
    </div>
  );
}
