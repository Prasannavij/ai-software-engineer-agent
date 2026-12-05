import { useEffect, useMemo, useRef, useState } from "react";
import { ACTIVE, api, followRun, type Change, type Check, type RunEvent, type RunMeta } from "../api";
import { DiffStat, DiffView, ModeChip, StatusBadge, parseDiff, statusTone } from "./common";
import { Icon } from "./icons";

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

  if (error)
    return (
      <div className="page">
        <div className="callout bad">
          <Icon name="alert" />
          <div>{error}</div>
        </div>
      </div>
    );
  if (!meta)
    return (
      <div className="page">
        <div className="loading">
          <span className="spinner" /> Loading run…
        </div>
      </div>
    );

  const changeEvent = [...events].reverse().find((e) => e.type === "changes");
  const changeCount = Array.isArray(changeEvent?.files) ? (changeEvent.files as unknown[]).length : 0;
  const answer = [...events].reverse().find((e) => e.type === "answer");
  const active = ACTIVE.has(status);
  const tone = statusTone(status);

  return (
    <div className="page">
      <header className="run-header">
        <div className="run-header-top">
          <ModeChip mode={meta.mode} />
          <StatusBadge status={status} />
          <div className="spacer" />
          {active ? (
            <button className="btn" onClick={() => api.cancel(runId).catch((e: Error) => setError(e.message))}>
              <Icon name="stop" size={14} />
              Cancel run
            </button>
          ) : (
            <button
              className="btn ghost"
              onClick={() => {
                if (confirm("Delete this run's history and its private working copy?"))
                  api.remove(runId).then(onDeleted).catch((e: Error) => setError(e.message));
              }}
            >
              <Icon name="trash" size={14} />
              Delete
            </button>
          )}
        </div>
        <h1 className="instruction">{meta.instruction}</h1>
        <dl className="run-meta">
          <div>
            <dt>
              <Icon name="folder" size={14} />
            </dt>
            <dd className="mono path">{meta.target}</dd>
          </div>
          <div>
            <dt>
              <Icon name="chip" size={14} />
            </dt>
            <dd className="mono">{meta.model}</dd>
          </div>
          <div>
            <dt>
              <Icon name="clock" size={14} />
            </dt>
            <dd>{new Date(meta.created * 1000).toLocaleString()}</dd>
          </div>
        </dl>
      </header>

      {meta.summary && !active && (
        <div className={`callout ${tone === "ok" ? "ok" : tone === "bad" ? "bad" : tone === "warn" ? "warn" : "neutral"}`}>
          <Icon name={tone === "ok" ? "check" : tone === "bad" ? "alert" : "info"} />
          <div>{meta.summary}</div>
        </div>
      )}

      {answer && (
        <section className="card answer-card">
          <div className="card-title">
            <Icon name="ask" />
            Answer
          </div>
          <div className="answer">{String(answer.text)}</div>
        </section>
      )}

      <div className="run-grid">
        <section className="card main-card">
          {meta.mode !== "ask" ? (
            <div className="card-tabs" role="tablist">
              <button
                role="tab"
                aria-selected={tab === "activity"}
                className={tab === "activity" ? "active" : ""}
                onClick={() => setTab("activity")}
              >
                <Icon name="activity" size={15} />
                Activity
              </button>
              <button
                role="tab"
                aria-selected={tab === "changes"}
                className={tab === "changes" ? "active" : ""}
                onClick={() => setTab("changes")}
                disabled={!changeCount}
              >
                <Icon name="diff" size={15} />
                Review changes
                {changeCount > 0 && <span className={`tab-count ${status === "waiting_approval" ? "attn" : ""}`}>{changeCount}</span>}
              </button>
            </div>
          ) : (
            <div className="card-title">
              <Icon name="activity" />
              Activity
            </div>
          )}
          {tab === "changes" && changeCount > 0 ? (
            <ChangesPanel runId={runId} status={status} events={events} onDecided={onChanged} />
          ) : (
            <Timeline events={events} live={active} />
          )}
        </section>
        <aside className="side-col">
          {(meta.mode === "create" || meta.mode === "modify") && <PlanCard events={events} active={active} />}
          <ChecksCard events={events} />
        </aside>
      </div>
    </div>
  );
}

/* -------------------------------------------------------------- side cards */
function PlanCard({ events, active }: { events: RunEvent[]; active: boolean }) {
  const plan = [...events].reverse().find((e) => e.type === "plan");
  const steps = (plan?.steps as string[] | undefined) ?? [];
  const started = new Set(events.filter((e) => e.type === "step_start").map((e) => Number(e.index)));
  const ended = new Map(events.filter((e) => e.type === "step_end" && Number(e.index) > 0).map((e) => [Number(e.index), e]));
  const done = steps.filter((_, i) => ended.has(i + 1)).length;
  return (
    <section className="card side-card">
      <div className="card-title">
        <Icon name="list" />
        Plan
        {steps.length > 0 && (
          <span className="card-title-aside">
            {done}/{steps.length}
          </span>
        )}
      </div>
      {steps.length === 0 ? (
        <p className="empty-note">{active ? "The plan appears here once it is ready." : "No plan for this run."}</p>
      ) : (
        <>
          <div className="meter" aria-hidden="true">
            <span style={{ width: `${(done / steps.length) * 100}%` }} />
          </div>
          <ol className="plan">
            {steps.map((step, i) => {
              const n = i + 1;
              const end = ended.get(n);
              const state = end ? (end.finished ? "done" : "partial") : started.has(n) ? (active ? "active" : "partial") : "todo";
              return (
                <li key={n} className={state}>
                  <span className="plan-mark">
                    {state === "done" ? (
                      <Icon name="check" size={12} />
                    ) : state === "active" ? (
                      <span className="spinner tiny" />
                    ) : state === "partial" ? (
                      "!"
                    ) : (
                      n
                    )}
                  </span>
                  <span className="plan-text">{step}</span>
                </li>
              );
            })}
          </ol>
        </>
      )}
    </section>
  );
}

function ChecksCard({ events }: { events: RunEvent[] }) {
  const verifications = events.filter((e) => e.type === "verification");
  const last = verifications[verifications.length - 1];
  return (
    <section className="card side-card">
      <div className="card-title">
        <Icon name="shield" />
        Checks
        {verifications.length > 1 && <span className="card-title-aside">round {verifications.length}</span>}
      </div>
      {!last ? (
        <p className="empty-note">Syntax, tests and a run check appear here after the work is done.</p>
      ) : (
        <ul className="checks">
          {(last.checks as Check[]).map((c) => (
            <li key={c.name} className={c.ok ? "ok" : "bad"}>
              <span className="check-icon">
                <Icon name={c.ok ? "check" : "x"} size={12} />
              </span>
              <span className="check-body">
                <span className="check-name">{c.name}</span>
                <code>{c.command}</code>
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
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
        <div className="working">
          <span className="spinner" />
          <span>Working. Small local models are slow, so this can take a while.</span>
          {!follow && (
            <button className="btn link" onClick={() => setFollow(true)}>
              Follow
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
    const pending = !item.observation;
    return (
      <div className={`tl-action ${failed ? "failed" : ""} ${open ? "open" : ""}`}>
        <button className="tl-row" onClick={() => setOpen(!open)} aria-expanded={open}>
          <Icon name={open ? "chevronDown" : "chevronRight"} size={14} className="chev" />
          <span className="tool">{String(item.action.tool)}</span>
          <span className="desc">{String(item.action.description).replace(/^\w+\(/, "(")}</span>
          {pending ? <span className="spinner" /> : failed ? <span className="tag bad">error</span> : null}
        </button>
        {item.action.thought ? <div className="thought">{String(item.action.thought)}</div> : null}
        {open && (
          <div className="tl-detail">
            {item.diff && <DiffView diff={String(item.diff.diff)} />}
            <pre className="output">{(item.diff ? text.split("\nDiff:")[0] : text) || "…"}</pre>
          </div>
        )}
      </div>
    );
  }
  const e = item.event;
  switch (e.type) {
    case "started":
      return (
        <div className="tl-note">
          Started on <code>{String(e.target)}</code> with {String(e.model)}
        </div>
      );
    case "phase":
      return <div className="tl-phase">{String(e.message)}</div>;
    case "project_info":
      return (
        <div className="tl-note">
          {String(e.files)} files · tests <code>{String(e.test_command || "none")}</code> · run{" "}
          <code>{String(e.run_command || "none")}</code>
          {(e.notes as string[]).map((n) => (
            <div key={n}>{n}</div>
          ))}
        </div>
      );
    case "plan":
      return null; // shown in the plan card
    case "step_start":
      return (
        <div className="tl-step">
          <span className="step-num">
            {String(e.index)}/{String(e.total)}
          </span>
          <span>{String(e.task)}</span>
        </div>
      );
    case "step_end":
      return e.summary ? <div className="tl-note indent">{String(e.summary)}</div> : null;
    case "verification":
      return <VerificationCard event={e} />;
    case "changes":
      return <div className="tl-note">{(e.files as unknown[]).length} file(s) changed in the working copy.</div>;
    case "approval_required":
      return (
        <div className="tl-banner warn">
          <Icon name="diff" />
          Waiting for your review in Review changes.
        </div>
      );
    case "applied":
      return (
        <div className="tl-banner ok">
          <Icon name="check" />
          <span>
            Applied {(e.files as string[]).length} file(s). Backups of replaced files: <code>{String(e.backup_dir)}</code>
          </span>
        </div>
      );
    case "error":
      return (
        <div className="tl-banner bad">
          <Icon name="alert" />
          <span>{String(e.message)}</span>
        </div>
      );
    case "log":
      return <div className="tl-note">{String(e.message)}</div>;
    case "done":
      return (
        <div className={`tl-banner ${e.status === "completed" ? "ok" : "neutral"}`}>
          <Icon name={e.status === "completed" ? "check" : "info"} />
          <span>{String(e.summary)}</span>
        </div>
      );
    default:
      return null;
  }
}

function VerificationCard({ event }: { event: RunEvent }) {
  const checks = event.checks as Check[];
  return (
    <div className={`tl-verify ${event.passed ? "ok" : "bad"}`}>
      <div className="tl-verify-head">
        <Icon name={event.passed ? "check" : "x"} />
        {event.passed ? "All checks passed" : "Checks failed"}
      </div>
      {checks.map((check) => (
        <details key={check.name} open={!check.ok}>
          <summary>
            <span className={`check-dot ${check.ok ? "ok" : "bad"}`} />
            <span className="check-name">{check.name}</span>
            <code>{check.command}</code>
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

  const stats = useMemo(() => new Map((changes ?? []).map((c) => [c.path, parseDiff(c.diff)])), [changes]);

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

  if (error)
    return (
      <div className="changes">
        <div className="callout bad">
          <Icon name="alert" />
          <div>{error}</div>
        </div>
      </div>
    );
  if (!changes)
    return (
      <div className="changes">
        <div className="loading">
          <span className="spinner" /> Loading changes…
        </div>
      </div>
    );
  if (!changes.length)
    return (
      <div className="changes">
        <div className="empty-state">
          <Icon name={waiting ? "info" : "check"} size={20} />
          <strong>{waiting ? "No differences" : "Nothing left to review"}</strong>
          <span>
            {waiting
              ? "The working copy is identical to your project."
              : "The approved changes are in your project, so the working copy now matches it. See Activity for what was done."}
          </span>
        </div>
      </div>
    );

  const current = changes.find((c) => c.path === openFile);
  const currentStats = current ? stats.get(current.path) : undefined;
  const allSelected = selected.size === changes.length;

  return (
    <div className="changes">
      {waiting && (
        <div className={`review-bar ${lastVerify?.passed ? "ok" : "warn"}`}>
          <div className="review-bar-text">
            <Icon name={lastVerify?.passed ? "check" : "alert"} />
            <span>
              {lastVerify?.passed
                ? "All checks passed in the working copy. Review the diff, then apply the files you want."
                : "Some checks still fail after the fix attempts. You can apply the changes anyway, or reject them."}
            </span>
          </div>
          <div className="review-bar-actions">
            <button className="btn danger" disabled={busy} onClick={() => decide(false)}>
              Reject all
            </button>
            <button className="btn primary" disabled={busy || selected.size === 0} onClick={() => decide(true)}>
              {busy ? <span className="spinner" /> : <Icon name="check" />}
              Apply {selected.size} of {changes.length}
            </button>
          </div>
        </div>
      )}
      {review && (
        <details className="review-notes">
          <summary>Reviewer notes (written by the model, advisory)</summary>
          <pre>{review}</pre>
        </details>
      )}
      <div className="changes-grid">
        <div className="file-list">
          <div className="file-list-head">
            {waiting && (
              <input
                type="checkbox"
                aria-label="Select all files"
                checked={allSelected}
                onChange={(e) => setSelected(e.target.checked ? new Set(changes.map((c) => c.path)) : new Set())}
              />
            )}
            <span>
              {changes.length} file{changes.length === 1 ? "" : "s"}
            </span>
          </div>
          {changes.map((change) => {
            const s = stats.get(change.path);
            return (
              <div key={change.path} className={`file-row ${change.path === openFile ? "active" : ""}`}>
                {waiting && (
                  <input
                    type="checkbox"
                    aria-label={`Apply ${change.path}`}
                    checked={selected.has(change.path)}
                    onChange={(e) => {
                      const next = new Set(selected);
                      if (e.target.checked) next.add(change.path);
                      else next.delete(change.path);
                      setSelected(next);
                    }}
                  />
                )}
                <button onClick={() => setOpenFile(change.path)} title={change.path}>
                  <span className={`file-status ${change.status}`}>{change.status[0].toUpperCase()}</span>
                  <span className="file-path">{change.path}</span>
                  {s && <DiffStat added={s.added} removed={s.removed} />}
                </button>
              </div>
            );
          })}
        </div>
        <div className="diff-pane">
          {current && (
            <>
              <div className="diff-head">
                <Icon name="file" size={14} />
                <span className="mono truncate">{current.path}</span>
                <span className={`tag ${current.status === "added" ? "ok" : current.status === "deleted" ? "bad" : "warn"}`}>
                  {current.status}
                </span>
                {currentStats && <DiffStat added={currentStats.added} removed={currentStats.removed} />}
              </div>
              <DiffView diff={current.diff} />
            </>
          )}
        </div>
      </div>
    </div>
  );
}
