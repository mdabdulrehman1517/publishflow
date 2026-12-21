"use client";

// Schedule list for one month: planned next to observed, with the reason when something is held. Month =
// half-open interval between local month starts in the chosen display zone; changing the zone never moves a
// post. The panel shows backlog, pauses and component health as the server reports them.

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import AppShell, { useApp } from "@/components/AppShell";
import DispatchState from "@/components/DispatchState";
import { Alert, AlertAction, EmptyState, formatLabel, Icon, IconButton, PostThumb, StatusPill, Tag } from "@/components/ui";
import { api, ApiError, newIdempotencyKey, type Draft } from "@/lib/api";
import { isRealServer, modeBadge } from "@/lib/mode";
import {
  COMPONENT_LABELS, dispatcherHealth, groupByDay, isMonth, labelledCounts, longDayLabel, monthLabel, postTitle, shiftMonth, statusInfo, timeLabel, todayIn,
  type ScheduleList as ListOut,
} from "@/lib/posts";
import { describeWhen, reasonText, type DispatchStatus, type DispatchTone } from "@/lib/schedule";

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
      if (mine === seq.current) setErr(`Could not load the publishing service.${e instanceof ApiError ? ` ${e.message}` : ""}`);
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

  if (err && !st) return <Alert tone="error" className="mt-5">{err} <AlertAction onClick={() => void load()}>Try again</AlertAction></Alert>;
  if (!st) return <div className="skeleton mt-5 h-16" />;
  const health = dispatcherHealth(st);
  const sim = isRealServer() ? "" : " in simulation";
  const clientPaused = st.pauses.some((p) => p.scope === "CLIENT");
  const globalPaused = st.pauses.some((p) => p.scope === "GLOBAL");
  const [mode, tone]: [string, DispatchTone] = {
    off: ["Off", "neutral"], degraded: [`Not fully running${sim}`, "error"], paused: ["Paused", "warn"], running: [`Running${sim}`, "success"],
  }[health.state] as [string, DispatchTone];
  const why = reasonText(health.problem ?? health.parts.find((p) => !p.ok)?.reason ?? null);
  const backlog = [
    [st.missed, "missed"], [st.blocked, "blocked"], [st.needs_review, "need review"], [st.retry_wait, "waiting to prepare again"],
    [st.reconciliation_required, st.reconciliation_required === 1 ? "outcome being checked" : "outcomes being checked"],
  ].filter(([n]) => (n as number) > 0).map(([n, t]) => `${n} ${t}`);
  return (
    <section className="mt-5 rounded-2xl border border-line bg-sunken px-4 py-3 sm:px-5" data-testid="dispatch-panel" aria-label="Publishing service">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <h2 className="h2">Publishing service</h2>
        <Tag tone={tone} data-testid="dispatch-mode">{mode}</Tag>
        {globalPaused && <Tag tone="warn">Paused by an administrator</Tag>}
        {clientPaused && <Tag tone="warn" data-testid="client-paused">Paused for this client</Tag>}
        {st.can_pause && (
          <button type="button" disabled={busy} onClick={() => void toggle(clientPaused)} data-testid="pause-toggle" className="btn btn-sm sm:ml-auto">
            <Icon name={clientPaused ? "play" : "pause"} />{clientPaused ? "Resume this client" : "Pause this client"}
          </button>
        )}
      </div>
      <p className="mt-1.5 text-[13px] leading-[18px] text-muted" data-testid="dispatch-backlog">
        {why && health.state !== "running" && `${why}. `}{backlog.length > 0 ? `${backlog.join(" · ")}.` : "Nothing is missed, blocked or held."}
        {st.oldest_due_age_s != null && ` The oldest due post has waited ${Math.round(st.oldest_due_age_s)} s.`}
      </p>
      {err && <p role="alert" className="mt-1.5 text-[13px] text-bad-ink">{err}</p>}
      {st.components.length > 0 && (
        <details className="mt-1">
          <summary className="inline-flex min-h-6 items-center gap-1 rounded-md text-xs font-semibold text-muted hover:text-ink pointer-coarse:min-h-11"><Icon name="right" className="chevron size-3.5" />Technical details</summary>
          <ul className="mt-1 space-y-1 text-xs text-muted">
            {st.components.map((c, i) => <li key={i}>{COMPONENT_LABELS[c.component] ?? c.component}: {c.state}{c.age_s != null && ` (${Math.round(c.age_s)} s ago)`}</li>)}
          </ul>
        </details>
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
  const [data, setData] = useState<{ key: string; list: ListOut } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [approving, setApproving] = useState<string | null>(null);
  const seq = useRef(0);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const q = new URLSearchParams({ month, tz, limit: String(PAGE), offset: String(offset) });
      if (status) q.set("status", status);
      const d = await api<ListOut>(`/clients/${client.client_id}/schedule?${q}`);
      if (mine !== seq.current) return;  // a later request (or client switch) superseded this one
      setData({ key: `${month} ${tz} ${status} ${offset}`, list: d });
      setErr(null);
    } catch (e) {
      if (mine !== seq.current) return;
      setErr(`Could not load the schedule.${e instanceof ApiError ? ` ${e.message}` : ""}`);
    }
  }, [client.client_id, month, tz, status, offset]);

  useEffect(() => {
    void load();
    return () => { seq.current++; };
  }, [load]);

  async function approve(d: Draft) {
    const mine = seq.current;
    setApproving(d.id);
    try {
      await api(`/clients/${client.client_id}/drafts/${d.id}/approve`, {
        method: "POST", body: { expected_version: d.version, revision_no: d.revision }, idempotencyKey: newIdempotencyKey(),
      });
      if (mine === seq.current) void load();
    } catch (e) {
      if (mine === seq.current) setErr(e instanceof ApiError ? e.message : "Could not approve.");
    } finally {
      setApproving(null);
    }
  }

  const list = data?.key === `${month} ${tz} ${status} ${offset}` ? data.list : null;  // never old rows under a new filter
  const counts = data?.key.startsWith(`${month} ${tz} `) ? data.list.counts : null;     // the same whatever the status filter
  const zones = useMemo(() => [...new Set([client.timezone, Intl.DateTimeFormat().resolvedOptions().timeZone, "UTC", ...Intl.supportedValuesOf("timeZone")])], [client.timezone]);
  const today = todayIn(tz);
  const go = (m: string) => { if (isMonth(m)) { setMonth(m); setOffset(0); } };
  const days = list ? [...groupByDay(list.items)] : [];

  return (
    <div className="page">
      <h1 className="h1">Schedule</h1>
      <p className="mt-1 text-muted">Every planned post and what happened to it.{isRealServer() && " A post counts as published only after Instagram confirms it."}</p>
      <p data-testid="sim-only" className="mt-1 text-xs font-semibold text-warn-ink">{modeBadge()}</p>
      <OperatorPanel clientId={client.client_id} refresh={offset + (list?.total ?? 0)} />

      <div className="mt-7 flex flex-wrap items-end gap-x-3 gap-y-3">
        <div className="flex items-end gap-1">
          <label className="field">Month
            <input type="month" aria-label="Month" value={month} onChange={(e) => go(e.target.value)} className="input" />
          </label>
          <IconButton icon="left" label="Previous month" className="btn-ghost" onClick={() => go(shiftMonth(month, -1))} />
          <IconButton icon="right" label="Next month" className="btn-ghost -ml-1" onClick={() => go(shiftMonth(month, 1))} />
        </div>
        <label className="field">Status
          <select aria-label="Status filter" value={status} onChange={(e) => { setStatus(e.target.value); setOffset(0); }} className="input max-w-72">
            <option value="">All{counts ? ` (${Object.values(counts).reduce((a, b) => a + b, 0)})` : ""}</option>
            {[...new Set([...Object.keys(counts ?? {}), ...(status ? [status] : [])])].map((s) => <option key={s} value={s}>{statusInfo(s).label} ({counts?.[s] ?? 0})</option>)}
          </select>
        </label>
        <label className="field">Time zone
          <select aria-label="Display zone" value={tz} onChange={(e) => { setTz(e.target.value); setOffset(0); }} className="input max-w-60">
            {zones.map((z) => <option key={z} value={z}>{z.replaceAll("_", " ")}{z === client.timezone ? " (client)" : ""}</option>)}
          </select>
        </label>
        {counts && <p className="pb-2 text-[13px] leading-5 text-muted lg:ml-auto" data-testid="schedule-counts">
          {labelledCounts(counts).map(([label, n]) => `${label}: ${n}`).join(" · ") || "Nothing scheduled this month."}
        </p>}
      </div>

      {err && <Alert tone="error" className="mt-4">{err} <AlertAction onClick={() => void load()}>Reload</AlertAction></Alert>}
      {!list ? !err && <div className="mt-5 space-y-3">{[0, 1, 2, 3].map((i) => <div key={i} className="skeleton h-20" />)}</div> : list.items.length === 0 ? (
        <div className="mt-5 border-t border-line">
          <EmptyState icon="clock" title={status ? `Nothing here is ${statusInfo(status).label.toLowerCase()}` : `Nothing scheduled in ${monthLabel(month)}`}
            action={status ? <button type="button" className="btn" onClick={() => setStatus("")}>Show all</button> : <Link href={`/calendar?month=${month}`} className="btn">Open the calendar</Link>}>
            {status ? "Other posts this month have a different status." : "Schedule a draft or import a month, and it appears here."}
          </EmptyState>
        </div>
      ) : (
        <div className="mt-5" data-testid="schedule-list">
          {days.map(([day, posts]) => (
            <section key={day} aria-label={longDayLabel(day)} className="border-t border-line py-3 lg:grid lg:grid-cols-[11rem_minmax(0,1fr)] lg:gap-4">
              <h2 className="py-2 font-[650]"><span className={day === today ? "text-brand-ink" : ""}>{day === today ? "Today" : longDayLabel(day).split(",")[0]}</span> <span className="font-medium text-subtle">{longDayLabel(day).split(", ")[1]}</span></h2>
              <ul className="divide-y divide-line">
                {posts.map((d) => (
                  <li key={d.id} className="flex items-start gap-3 py-3 first:pt-1.5 last:pb-1.5 sm:gap-4" data-testid="schedule-item" data-status={d.status}>
                    <PostThumb clientId={client.client_id} post={d} className="size-14 rounded-[10px] sm:size-16" />
                    <div className="min-w-0 flex-1">
                      <p className="flex min-w-0 flex-wrap items-baseline gap-x-2.5">
                        <span className="font-[650] tabular-nums">{timeLabel(d.schedule!.display!.local_time)}</span>
                        <Link href={`/drafts/${d.id}`} className="min-w-0 flex-1 basis-48 truncate font-medium hover:underline">{postTitle(d)}</Link>
                      </p>
                      <p className="mb-1.5 text-xs leading-4 text-subtle">{formatLabel(d)}</p>
                      {d.dispatch && d.status !== "DRAFT" ? (
                        <DispatchState extra={[d.schedule ? describeWhen(d.schedule) : "", d.external_id ? `import id ${d.external_id}` : ""].filter(Boolean).join(" · ")} view={d.dispatch} timeZone={tz} compact={d.status === "CANCELLED"}
                          reconcile={{ clientId: client.client_id, draftId: d.id, version: d.version, onDone: () => void load() }} />
                      ) : <StatusPill status={d.status} />}
                    </div>
                    {canApprove && d.status === "AWAITING_APPROVAL" && (
                      <button type="button" disabled={approving === d.id} onClick={() => void approve(d)} className="btn btn-primary btn-sm">Approve</button>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          ))}
          {list.total > PAGE && (
            <nav aria-label="Pages" className="flex items-center gap-2 border-t border-line pt-4">
              <p className="flex-1 text-muted tabular-nums">{offset + 1} to {offset + list.items.length} of {list.total}</p>
              <button type="button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))} className="btn">Previous</button>
              <button type="button" disabled={offset + PAGE >= list.total} onClick={() => setOffset(offset + PAGE)} className="btn">Next</button>
            </nav>
          )}
        </div>
      )}
    </div>
  );
}

function Keyed() {
  const { client } = useApp();
  return <ScheduleList key={client.client_id} />;  // client switch: fresh state
}

export default function SchedulePage() {
  return <AppShell><Keyed /></AppShell>;
}
