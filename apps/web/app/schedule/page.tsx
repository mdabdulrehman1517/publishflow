"use client";

// Prompt 4: schedule list for one month (no calendar grid until Prompt 7). Month = half-open interval
// between local month starts in the chosen display zone; changing the zone never moves a post.
// Prompt 5: operator view. Each row shows the server-rendered dispatch state (planned vs observed, reason,
// last safe error) and the panel shows backlog, pauses and component health. Simulation only.

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import AppShell, { useApp } from "@/components/AppShell";
import DispatchState from "@/components/DispatchState";
import { api, ApiError, newIdempotencyKey, type Draft } from "@/lib/api";
import { describeWhen, nextMonth, SIM_BADGE, type DispatchStatus } from "@/lib/schedule";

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
  const clientPaused = st.pauses.some((p) => p.scope === "CLIENT");
  const globalPaused = st.pauses.some((p) => p.scope === "GLOBAL");
  return (
    <section className="mt-3 rounded border border-stone-200 bg-white p-2 text-xs" data-testid="dispatch-panel">
      <div className="flex flex-wrap items-center gap-2">
        <strong>Background dispatch</strong>
        <span data-testid="dispatch-mode" className="rounded bg-stone-100 px-1.5">
          {st.dispatch_enabled && !st.config_problem ? "running (simulation)" : `off: ${st.config_problem ?? "disabled"}`}
        </span>
        {globalPaused && <span className="rounded bg-amber-100 px-1.5 text-amber-900">paused globally by an operator</span>}
        {clientPaused && <span data-testid="client-paused" className="rounded bg-amber-100 px-1.5 text-amber-900">paused for this client</span>}
        {st.can_pause && (
          <button disabled={busy} onClick={() => void toggle(clientPaused)} data-testid="pause-toggle"
            className="rounded border border-stone-400 px-2 py-0.5 disabled:opacity-40">
            {clientPaused ? "Resume this client" : "Pause this client"}
          </button>
        )}
      </div>
      <p className="mt-1 text-stone-600" data-testid="dispatch-backlog">
        Missed {st.missed} · blocked {st.blocked} · needs review {st.needs_review} · retry wait {st.retry_wait}
        {st.reconciliation_required > 0 && <> · <strong>reconciliation required {st.reconciliation_required}</strong></>}
        {st.oldest_due_age_s != null && <> · oldest due work {Math.round(st.oldest_due_age_s)} s</>}
      </p>
      {st.components.length > 0 && (
        <p className="mt-1 text-stone-500">Components: {st.components.map((c) => `${c.component} ${c.state}${c.age_s != null ? ` (${Math.round(c.age_s)} s ago)` : ""}`).join(" · ")}</p>
      )}
    </section>
  );
}
const PAGE = 25;

function ScheduleList() {
  const { client } = useApp();
  const canApprove = client.role === "approver" || client.role === "admin";
  const [month, setMonth] = useState(() => nextMonth(new Date(), client.timezone));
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
        <h1 className="text-lg font-semibold">Schedule</h1>
        <span data-testid="sim-only" className="rounded bg-violet-100 px-2 py-0.5 text-xs font-medium text-violet-900">{SIM_BADGE}</span>
      </div>
      <p className="mt-1 text-xs text-stone-500">A list for one month. PENDING means a saved schedule only; nothing is sent.
        Preparation is a local simulation; &ldquo;waiting for publisher&rdquo; is never &ldquo;published&rdquo;.</p>
      <OperatorPanel clientId={client.client_id} refresh={offset + (data?.total ?? 0)} />
      <div className="mt-3 flex flex-wrap gap-2 text-sm">
        <label className="flex flex-col text-xs">Month
          <input type="month" aria-label="Month" value={month} onChange={(e) => { setMonth(e.target.value); setOffset(0); }}
            className="rounded border border-stone-300 px-2 py-1 text-sm" />
        </label>
        <label className="flex flex-col text-xs">Display zone
          <input aria-label="Display zone" value={tz} onChange={(e) => { setTz(e.target.value); setOffset(0); }}
            className="rounded border border-stone-300 px-2 py-1 text-sm" />
        </label>
        <label className="flex flex-col text-xs">Status
          <select aria-label="Status filter" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }}
            className="rounded border border-stone-300 px-2 py-1 text-sm">
            {STATUSES.map((s) => <option key={s} value={s}>{s || "All"}</option>)}
          </select>
        </label>
      </div>
      {err && <p role="alert" className="mt-3 text-sm text-red-700">{err}</p>}
      {data && (
        <>
          <p className="mt-3 text-sm" data-testid="schedule-counts">
            {Object.keys(data.counts).length === 0 ? "Nothing scheduled this month." :
              Object.entries(data.counts).map(([k, v]) => `${k}: ${v}`).join(" · ")}
            <span className="text-stone-500"> — showing {data.total} ({data.range_start_utc} to {data.range_end_utc}, UTC)</span>
          </p>
          <ul className="mt-2 divide-y divide-stone-200 rounded border border-stone-200 bg-white text-sm" data-testid="schedule-list">
            {data.items.map((d) => (
              <li key={d.id} className="flex flex-wrap items-center gap-2 p-2" data-testid="schedule-item" data-status={d.status}>
                <span className="w-40 font-mono text-xs">
                  {d.schedule?.display ? `${d.schedule.display.local_date} ${d.schedule.display.local_time}` : "—"}
                </span>
                <span className="rounded bg-stone-100 px-1.5 text-xs">{d.status}</span>
                <span className="text-xs text-stone-500">{d.format ?? ""}{d.media.length > 1 ? ` · ${d.media.length} items` : ""}</span>
                <Link href={`/drafts/${d.id}`} className="min-w-0 flex-1 truncate underline">{d.caption || "(no caption)"}</Link>
                {d.external_id && <span className="font-mono text-xs text-stone-500">{d.external_id}</span>}
                {d.schedule && <span className="w-full text-xs text-stone-500">{describeWhen(d.schedule)}</span>}
                {d.dispatch && d.status !== "DRAFT" && (
                  <div className="w-full"><DispatchState view={d.dispatch} timeZone={tz} compact={d.status === "CANCELLED"}
                      reconcile={{ clientId: client.client_id, draftId: d.id, version: d.version, onDone: () => void load() }} /></div>
                )}
                {canApprove && d.status === "AWAITING_APPROVAL" && (
                  <button onClick={() => void approve(d)} className="rounded bg-green-800 px-2 py-0.5 text-xs text-white">
                    Approve rev {d.revision}
                  </button>
                )}
              </li>
            ))}
          </ul>
          <div className="mt-2 flex gap-2 text-sm">
            <button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))} className="rounded border px-2 disabled:opacity-40">Previous</button>
            <button disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)} className="rounded border px-2 disabled:opacity-40">Next</button>
          </div>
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
