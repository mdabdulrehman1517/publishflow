"use client";

// Overview. Every number is a count the API returned for this client; nothing is estimated here.
// Sources: /schedule (month counts, upcoming), /drafts, /instagram and /dispatch.

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { inMode, isRealServer } from "@/lib/mode";
import AppShell, { useApp } from "@/components/AppShell";
import { Alert, EmptyState, Icon, PostThumb, StatusPill, formatLabel, type IconName } from "@/components/ui";
import { api, ApiError, type Draft } from "@/lib/api";
import { STATE_LABELS, type ConnectionStatus } from "@/lib/instagram";
import {
  ATTENTION_STATUSES, COMPONENT_LABELS, dayLabel, dispatcherHealth, groupCounts, monthLabel, shiftMonth, statusInfo, timeLabel, todayIn,
  type ScheduleList,
} from "@/lib/posts";
import { reasonText, type DispatchStatus } from "@/lib/schedule";

const REFRESH_MS = 20_000;
const UPCOMING_SHOWN = 6;

type Load<T> = { data: T | null; error: string | null };
const none = { data: null, error: null };

/** One card's data. Loads on mount and when `path` changes, then quietly every REFRESH_MS while the tab is
 *  visible. A late answer for an older path is dropped; a failed refresh keeps the last good data. */
function useRead<T>(path: string | null): Load<T> & { reload: () => void } {
  const [state, setState] = useState<Load<T>>(none);
  const seq = useRef(0);
  const load = useCallback(async () => {
    if (!path) return;
    const mine = ++seq.current;
    try {
      const data = await api<T>(path);
      if (mine === seq.current) setState({ data, error: null });
    } catch (e) {
      if (mine === seq.current) setState((s) => ({ data: s.data, error: e instanceof ApiError ? e.message : "Could not reach the server." }));
    }
  }, [path]);
  useEffect(() => {
    setState(none);
    void load();
    const t = setInterval(() => { if (document.visibilityState === "visible") void load(); }, REFRESH_MS);
    return () => { seq.current++; clearInterval(t); };
  }, [load]);
  return { ...state, reload: () => void load() };
}

function Stat({ icon, tone, label, value, note, testId }: {
  icon: IconName; tone: string; label: string; value: number | null; note: string; testId: string;
}) {
  return (
    <div className="card p-5">
      <div className="flex items-center justify-between gap-2">
        <p className="text-sm font-medium text-zinc-600">{label}</p>
        <span className={`flex h-8 w-8 items-center justify-center rounded-lg ${tone}`}><Icon name={icon} /></span>
      </div>
      {value === null ? <div className="skeleton mt-2 h-9 w-14" /> : <p className="mt-2 text-3xl leading-9 font-semibold tabular-nums" data-testid={testId}>{value}</p>}
      <p className="mt-1 text-xs text-zinc-500">{note}</p>
    </div>
  );
}

function Section({ title, link, children, testId }: {
  title: string; link?: { href: string; label: string }; children: React.ReactNode; testId?: string;
}) {
  return (
    <section className="card" data-testid={testId}>
      <div className="flex items-center justify-between gap-3 border-b border-zinc-100 px-5 py-3.5">
        <h2 className="text-sm font-semibold">{title}</h2>
        {link && <Link href={link.href} className="link text-sm">{link.label}</Link>}
      </div>
      {children}
    </section>
  );
}

const Rows = () => <div className="space-y-3 p-5"><div className="skeleton h-11" /><div className="skeleton h-11" /><div className="skeleton h-11" /></div>;

function PostRow({ clientId, post, when }: { clientId: string; post: Draft; when?: string }) {
  return (
    <li>
      <Link href={`/drafts/${post.id}`} className="flex items-center gap-3 px-5 py-3 hover:bg-zinc-50">
        <PostThumb clientId={clientId} post={post} className="h-11 w-11 rounded-lg" />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium">{post.caption || (post.format === "STORY" ? "Story without a caption" : "(no caption)")}</span>
          <span className="block truncate text-xs text-zinc-500">{when ? `${when} · ` : ""}{formatLabel(post)}</span>
        </span>
        <StatusPill status={post.status} />
      </Link>
    </li>
  );
}

function ConnectionCard({ clientId }: { clientId: string }) {
  const { data: s, error } = useRead<ConnectionStatus>(`/clients/${clientId}/instagram`);
  const connected = s?.state === "connected";
  return (
    <Section title="Instagram account" link={{ href: "/settings/instagram", label: "Manage" }} testId="dash-connection">
      {error && !s ? <p className="p-5 text-sm text-red-700">{error}</p> : !s ? <div className="p-5"><div className="skeleton h-11" /></div> : (
        <div className="flex items-center gap-3 p-5">
          <span className={`flex h-11 w-11 items-center justify-center rounded-full ${connected ? "bg-brand-600 text-white" : "bg-zinc-100 text-zinc-500"}`}>
            {s.connection?.username ? <span className="font-semibold uppercase">{s.connection.username[0]}</span> : <Icon name="link" className="h-5 w-5" />}
          </span>
          <div className="min-w-0 flex-1">
            <p className="truncate text-sm font-medium">{s.connection?.username ? `@${s.connection.username}` : "No account connected"}</p>
            <p className="text-xs text-zinc-500">{s.connection ? (s.connection.simulated ? "Simulated account" : "Instagram account") : "Connect one to schedule posts"}</p>
          </div>
          <span className={`pill ${connected ? "bg-teal-100 text-teal-900" : s.state === "not_connected" || s.state === "disabled" ? "bg-zinc-100 text-zinc-700" : "bg-red-100 text-red-900"}`}>
            {STATE_LABELS[s.state]}
          </span>
        </div>
      )}
    </Section>
  );
}

const HEALTH = {
  running: { text: "Running in simulation", cls: "bg-teal-100 text-teal-900" },
  degraded: { text: "Not fully running", cls: "bg-red-100 text-red-900" },
  paused: { text: "Paused", cls: "bg-amber-100 text-amber-900" },
  off: { text: "Off", cls: "bg-zinc-100 text-zinc-700" },
};

function DispatcherCard({ load }: { load: Load<DispatchStatus> }) {
  const { data, error } = load;
  const h = data && dispatcherHealth(data);
  return (
    <Section title="Publishing service" link={{ href: "/schedule", label: "Details" }} testId="dash-dispatcher">
      {error && !data ? <p className="p-5 text-sm text-red-700">{error}</p> : !data || !h ? <Rows /> : (
        <div className="p-5">
          <span className={`pill ${HEALTH[h.state].cls}`} data-testid="dispatcher-health" data-state={h.state}>{inMode(HEALTH[h.state].text)}</span>
          {h.problem && <p className="mt-2 text-xs text-zinc-600">{reasonText(h.problem)}</p>}
          {h.state !== "off" && <ul className="mt-3 space-y-2 text-sm">
            {h.parts.map((p) => (
              <li key={p.name} className="flex items-center gap-2">
                <span aria-hidden="true" className={`h-2 w-2 rounded-full ${p.ok ? "bg-teal-500" : "bg-red-400"}`} />
                <span className="flex-1 text-zinc-700">{COMPONENT_LABELS[p.name]}</span>
                <span className="text-xs text-zinc-500">{p.age === null ? "no heartbeat" : p.ok ? "healthy" : `last seen ${Math.round(p.age)} s ago`}</span>
              </li>
            ))}
          </ul>}
        </div>
      )}
    </Section>
  );
}

/** Posts that need a person, whatever their month. Asks only for the statuses the server says exist. */
function Attention({ clientId, status }: { clientId: string; status: DispatchStatus | null }) {
  const wanted = status ? ATTENTION_STATUSES.filter((s) => status.posts_by_status[s] > 0).join(",") : "";
  const [posts, setPosts] = useState<Draft[]>([]);
  useEffect(() => {
    let live = true;
    if (!wanted) { setPosts([]); return; }
    Promise.all(wanted.split(",").map((s) => api<{ items: Draft[] }>(`/clients/${clientId}/drafts?status=${s}&limit=5`)))
      .then((r) => { if (live) setPosts(r.flatMap((x) => x.items).slice(0, 5)); }).catch(() => undefined);
    return () => { live = false; };
  }, [clientId, wanted]);
  if (posts.length === 0) return null;
  return (
    <Section title="Posts requiring attention" testId="dash-attention">
      <ul className="divide-y divide-zinc-100">{posts.map((p) => <PostRow key={p.id} clientId={clientId} post={p} />)}</ul>
    </Section>
  );
}

function Dashboard() {
  const { client } = useApp();
  const cid = client.client_id;
  const canCreate = client.role === "editor" || client.role === "admin";
  const [month, setMonth] = useState(() => todayIn(client.timezone).slice(0, 7));
  const [from] = useState(() => new Date().toISOString());
  const tz = encodeURIComponent(client.timezone);
  const summary = useRead<ScheduleList>(`/clients/${cid}/schedule?month=${month}&tz=${tz}&limit=1`);
  const upcoming = useRead<ScheduleList>(
    `/clients/${cid}/schedule?from=${from}&to=${new Date(Date.parse(from) + 90 * 86_400_000).toISOString()}&tz=${tz}&limit=50`);
  const drafts = useRead<{ items: Draft[] }>(`/clients/${cid}/drafts?status=DRAFT&limit=4`);
  const dispatch = useRead<DispatchStatus>(`/clients/${cid}/dispatch`);

  const c = summary.data ? groupCounts(summary.data.counts) : null;
  const next = upcoming.data?.items.filter((d) => statusInfo(d.status).group === "pending").slice(0, UPCOMING_SHOWN);
  const waiting = summary.data?.counts.AWAITING_APPROVAL ?? 0;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Welcome back</h1>
          <p className="mt-1 text-sm text-zinc-600">Here is what is planned for {client.name}.</p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Link href="/calendar" className="btn"><Icon name="calendar" />Open calendar</Link>
          {canCreate && <Link href="/imports" className="btn"><Icon name="upload" />Import monthly content</Link>}
          {canCreate && <Link href="/drafts?compose=1" className="btn btn-primary"><Icon name="plus" />Create post</Link>}
        </div>
      </div>

      <section aria-label="Month summary">
        <div className="mb-3 flex items-center gap-2">
          <h2 className="min-w-36 text-sm font-semibold" data-testid="dash-month">{monthLabel(month)}</h2>
          <button className="btn btn-sm" aria-label="Previous month" onClick={() => setMonth(shiftMonth(month, -1))}><Icon name="left" /></button>
          <button className="btn btn-sm" aria-label="Next month" onClick={() => setMonth(shiftMonth(month, 1))}><Icon name="right" /></button>
        </div>
        {summary.error && <Alert tone="error" className="mb-3">{summary.error} <button className="underline" onClick={summary.reload}>Try again</button></Alert>}
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <Stat icon="calendar" tone="bg-brand-50 text-brand-600" label="Total scheduled" value={c && c.scheduled} testId="stat-total"
            note={c?.cancelled ? `Excludes ${c.cancelled} cancelled` : "All posts with a date this month"} />
          <Stat icon="clock" tone="bg-sky-50 text-sky-700" label="Pending" value={c && c.pending} testId="stat-pending"
            note={waiting ? `${waiting} awaiting approval` : "Waiting for their due time"} />
          <Stat icon="check" tone="bg-teal-50 text-teal-700" label={inMode("Published in simulation")} value={c && c.published} testId="stat-published"
            note={isRealServer() ? "Confirmed by Instagram" : "Local simulator only, not on Instagram"} />
          <Stat icon="alert" tone="bg-red-50 text-red-700" label="Requires attention" value={c && c.attention} testId="stat-attention"
            note="Missed, blocked, failed or uncertain" />
        </div>
      </section>

      <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-[minmax(0,1fr)_340px]">
        <div className="min-w-0 space-y-6">
          <Attention clientId={cid} status={dispatch.data} />
          <Section title="Upcoming posts" link={{ href: "/calendar", label: "View calendar" }} testId="dash-upcoming">
            {upcoming.error && !next ? <p className="p-5 text-sm text-red-700">{upcoming.error}</p> : !next ? <Rows /> : next.length === 0 ? (
              <EmptyState icon="calendar" title="Nothing scheduled in the next 90 days"
                action={canCreate && <Link href="/imports" className="btn btn-primary">Import monthly content</Link>}>
                Schedule a draft, or import a whole month at once.
              </EmptyState>
            ) : (
              <ul className="divide-y divide-zinc-100">
                {next.map((p) => {
                  const s = p.schedule?.display;
                  return <PostRow key={p.id} clientId={cid} post={p} when={s ? `${dayLabel(s.local_date)}, ${timeLabel(s.local_time)}` : undefined} />;
                })}
              </ul>
            )}
          </Section>
        </div>
        <div className="min-w-0 space-y-6">
          <ConnectionCard clientId={cid} />
          <DispatcherCard load={dispatch} />
          <Section title="Drafts in progress" link={{ href: "/drafts", label: "All posts" }} testId="dash-drafts">
            {drafts.error && !drafts.data ? <p className="p-5 text-sm text-red-700">{drafts.error}</p> : !drafts.data ? <Rows /> : drafts.data.items.length === 0 ? (
              <p className="p-5 text-sm text-zinc-500">No unscheduled drafts.</p>
            ) : <ul className="divide-y divide-zinc-100">{drafts.data.items.map((p) => <PostRow key={p.id} clientId={cid} post={p} />)}</ul>}
          </Section>
        </div>
      </div>
    </div>
  );
}

function Keyed() {
  const { client } = useApp();
  return <Dashboard key={client.client_id} />;  // client switch: nothing carries over
}

export default function DashboardPage() {
  return <AppShell><Keyed /></AppShell>;
}
