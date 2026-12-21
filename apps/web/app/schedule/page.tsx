"use client";

// Prompt 4: schedule list for one month (no calendar grid until Prompt 7). Month = half-open interval
// between local month starts in the chosen display zone; changing the zone never moves a post.
// Prompt 5: operator view. Each row shows the server-rendered dispatch state (planned vs observed, reason,
// last safe error) and the panel shows backlog, pauses and component health. Simulation only.

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { inMode, isRealServer, modeBadge } from "@/lib/mode";
import AppShell, { useApp } from "@/components/AppShell";
import DispatchState from "@/components/DispatchState";
import { api, ApiError, newIdempotencyKey, type Draft } from "@/lib/api";
import { formatLabel, StatusPill } from "@/components/ui";
import { dayLabel, dispatcherHealth, statusInfo, timeLabel, todayIn } from "@/lib/posts";
import { describeWhen, reasonText, type DispatchStatus } from "@/lib/schedule";

type ListOut = {
  items: Draft[]; counts: Record<string, number>; range_start_utc: string; range_end_utc: string;
  display_timezone: string; limit: number; offset: number; total: number;
};
const STATUSES = ["", "AWAITING_APPROVAL", "PENDING", "QUEUED", "PREPARING", "PREPARED", "AWAITING_PUBLISHER",
  "PUBLISHING", "UNKNOWN_PUBLISH", "PUBLISHED_ID_PENDING", "PUBLISHED",
  "RETRY_WAIT", "BLOCKED_AUTH", "NEEDS_REVIEW", "MISSED", "CANCELLED"];

function OperatorPanel({ clientId, refresh }: { clientId: string; refresh: number }) {
  const [st, setSt] = useState<DispatchStatus | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const seq = useRef(0);
  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const d = await api<DispatchStatus>(`/clients/${clientId}/dispatch`);
      if (mine === seq.current) { setSt(d); setErr(null); }
    } catch (e) {
      if (mine === seq.current) setErr(e instanceof ApiError ? e.message : "Could not load dispatch status.");
    }
  }, [clientId]);
  useEffect(() => { void load(); return () => { seq.current++; }; }, [load, refresh]);

  async function toggle(paused: boolean) {
    setBusy(true);
    try {
      await api(`/clients/${clientId}/dispatch/${paused ? "resume" : "pause"}`, { method: "POST", body: { scope: "client" } });
      await load();
    } catch (e) {
      setErr(e instanceof ApiError ? e.message : "Could not change the pause.");
    } finally {
      setBusy(false);
    }
  }

  if (err) return <p role="alert" className="mt-3 text-sm text-red-700">{err}</p>;
  if (!st) return null;
  const health = dispatcherHealth(st);
  const clientPaused = st.pauses.some((p) => p.scope === "CLIENT");
  const globalPaused = st.pauses.some((p) => p.scope === "GLOBAL");
  return (
    <section className="card mt-4 p-4 text-xs" data-testid="dispatch-panel">
      <div className="flex flex-wrap items-center gap-2">
        <strong className="text-sm">Publishing service</strong>
        <span data-testid="dispatch-mode" className="rounded bg-zinc-100 px-1.5">
          {health.state === "off" ? `off · ${reasonText(health.problem ?? null) ?? "disabled"}` : health.state === "degraded" ? `not fully running${isRealServer() ? "" : " (simulation)"}` : `${health.state}${isRealServer() ? "" : " (simulation)"}`}
        </span>
        {globalPaused && <span className="rounded bg-amber-100 px-1.5 text-amber-900">paused by an administrator</span>}
        {clientPaused && <span data-testid="client-paused" className="rounded bg-amber-100 px-1.5 text-amber-900">paused for this client</span>}
        {st.can_pause && (
          <button disabled={busy} onClick={() => void toggle(clientPaused)} data-testid="pause-toggle"
            className="btn btn-sm">
            {clientPaused ? "Resume this client" : "Pause this client"}
          </button>
        )}
      </div>
      <p className="mt-1 text-zinc-600" data-testid="dispatch-backlog">
        Missed {st.missed} · blocked {st.blocked} · needs review {st.needs_review} · waiting to retry {st.retry_wait}
        {st.reconciliation_required > 0 && <> · <strong>outcome being checked {st.reconciliation_required}</strong></>}
        {st.oldest_due_age_s != null && <> · oldest due post waiting {Math.round(st.oldest_due_age_s)} s</>}
      </p>
      {st.components.length > 0 && (
        <details className="mt-1 text-zinc-500"><summary className="cursor-pointer">Technical details</summary>
          {st.components.map((c) => `${c.component} ${c.state}${c.age_s != null ? ` (${Math.round(c.age_s)} s ago)` : ""}`).join(" · ")}</details>
      )}
    </section>
  );
}
const PAGE = 25;

function ScheduleList() {
  const { client } = useApp();
  const canApprove = client.role === "approver" || client.role === "admin";
  const [month, setMonth] = useState(() => todayIn(client.timezone).slice(0, 7));
  const [tz, setTz] = useState(client.timezone);
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<ListOut | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const seq = useRef(0);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const q = new URLSearchParams({ month, tz, limit: String(PAGE), offset: String(offset) });
      if (status) q.set("status", status);
      const d = await api<ListOut>(`/clients/${client.client_id}/schedule?${q}`);
      if (mine !== seq.current) return;  // a later request (or client switch) superseded this one
      setData(d);
      setErr(null);
    } catch (e) {
      if (mine !== seq.current) return;
      setErr(e instanceof ApiError ? e.message : "Could not load the schedule.");
    }
  }, [client.client_id, month, tz, status, offset]);

  useEffect(() => {
    void load();
    return () => { seq.current++; };
  }, [load]);

  async function approve(d: Draft) {
    const mine = seq.current;
    try {
      await api(`/clients/${client.client_id}/drafts/${d.id}/approve`, {
        method: "POST", body: { expected_version: d.version, revision_no: d.revision }, idempotencyKey: newIdempotencyKey(),
      });
      if (mine === seq.current) void load();
    } catch (e) {
      if (mine === seq.current) setErr(e instanceof ApiError ? e.message : "Could not approve.");
    }
  }

  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="text-2xl font-semibold tracking-tight">Schedule list</h1>
        <span data-testid="sim-only" className="pill bg-amber-50 text-amber-900">{modeBadge()}</span>
      </div>
      <p className="mt-1 max-w-3xl text-sm text-zinc-500">Every post planned for the month, with what happened to it.
        {isRealServer() ? " A post counts as published only after Instagram confirms it." : " Posts go to a simulator, not to Instagram."}</p>
      <OperatorPanel clientId={client.client_id} refresh={offset + (data?.total ?? 0)} />
      <div className="mt-3 flex flex-wrap gap-2 text-sm">
        <label className="field">Month
          <input type="month" aria-label="Month" value={month} onChange={(e) => { setMonth(e.target.value); setOffset(0); }}
            className="input" />
        </label>
        <label className="field">Time zone
          <input aria-label="Display zone" value={tz} onChange={(e) => { setTz(e.target.value); setOffset(0); }}
            className="input" />
        </label>
        <label className="field">Status
          <select aria-label="Status filter" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}
            className="input max-w-72">
            {STATUSES.map((s) => <option key={s} value={s}>{s ? inMode(statusInfo(s).label) : "All"}</option>)}
          </select>
        </label>
      </div>
      {err && <p role="alert" className="mt-3 text-sm text-red-700">{err}</p>}
      {data && (
        <>
          <p className="mt-3 text-sm" data-testid="schedule-counts">
            {Object.keys(data.counts).length === 0 ? "Nothing scheduled this month." :
              Object.entries(data.counts).map(([k, v]) => (isRealServer() ? `${statusInfo(k).label}: ${v}` : `${k}: ${v}`)).join(" · ")}
          </p>
          {data.items.length > 0 && <ul className="card mt-3 divide-y divide-zinc-100 text-sm" data-testid="schedule-list">
            {data.items.map((d) => (
              <li key={d.id} className="flex flex-wrap items-center gap-x-3 gap-y-1.5 px-4 py-3" data-testid="schedule-item" data-status={d.status}>
                <span className="w-44 text-sm font-medium tabular-nums">
                  {d.schedule?.display ? `${dayLabel(d.schedule.display.local_date)}, ${timeLabel(d.schedule.display.local_time)}` : "—"}
                </span>
                <StatusPill status={d.status} />
                <span className="text-xs text-zinc-500">{formatLabel(d)}</span>
                <Link href={`/drafts/${d.id}`} className="min-w-0 flex-1 truncate font-medium hover:underline">{d.caption || "(no caption)"}</Link>
                {d.dispatch && d.status !== "DRAFT" && (
                  <div className="w-full"><DispatchState extra={[d.schedule ? describeWhen(d.schedule) : "", d.external_id ? `import id ${d.external_id}` : ""].filter(Boolean).join(" · ")} view={d.dispatch} timeZone={tz} compact={d.status === "CANCELLED"}
                      reconcile={{ clientId: client.client_id, draftId: d.id, version: d.version, onDone: () => void load() }} /></div>
                )}
                {canApprove && d.status === "AWAITING_APPROVAL" && (
                  <button onClick={() => void approve(d)} className="btn btn-primary btn-sm">
                    Approve
                  </button>
                )}
              </li>
            ))}
          </ul>}
          {data.total > PAGE && <div className="mt-3 flex gap-2 text-sm">
            <button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))} className="btn btn-sm">Previous</button>
            <button disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)} className="btn btn-sm">Next</button>
          </div>}
        </>
      )}
    </>
  );
}

function Keyed() {
  const { client } = useApp();
  return <ScheduleList key={client.client_id} />;  // client switch: fresh state
}

export default function SchedulePage() {
  return <AppShell><Keyed /></AppShell>;
}
