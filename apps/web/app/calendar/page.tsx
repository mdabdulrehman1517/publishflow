"use client";

// Monthly content calendar. Posts sit on the date the server computed for the chosen display zone
// (schedule.display.local_date), and every page of the month is loaded before anything is counted.

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { inMode } from "@/lib/mode";
import AppShell, { useApp } from "@/components/AppShell";
import PostInspector, { type Selection } from "@/components/PostInspector";
import { Alert, EmptyState, formatLabel, Icon, PostThumb } from "@/components/ui";
import { ApiError, type Draft } from "@/lib/api";
import {
  fetchMonth, GROUP_LABELS, groupByDay, groupCounts, longDayLabel, monthGrid, monthLabel, shiftMonth, statusInfo, timeLabel, todayIn,
  type ScheduleList, type StatusGroup,
} from "@/lib/posts";
import type { DispatchTone } from "@/lib/schedule";

const PER_DAY = 3;
const REFRESH_MS = 20_000;
const FILTERS: (StatusGroup | "all")[] = ["all", "pending", "published", "attention", "cancelled"];
const BAR: Record<DispatchTone, string> = {
  neutral: "border-l-zinc-400", info: "border-l-sky-500", warn: "border-l-amber-500", error: "border-l-red-500", success: "border-l-teal-500",
};

function Chip({ clientId, post, onOpen }: { clientId: string; post: Draft; onOpen: () => void }) {
  const s = statusInfo(post.status);
  const time = timeLabel(post.schedule!.display!.local_time);
  return (
    <button onClick={onOpen} data-testid="calendar-post" data-status={post.status} data-id={post.id}
      title={`${time} · ${s.label} · ${formatLabel(post)}`} aria-label={`${time}, ${s.label}, ${formatLabel(post)}: ${post.caption || "no caption"}`}
      className={`flex w-full items-center gap-1.5 rounded-md border border-l-[3px] border-zinc-200 bg-white p-1 text-left hover:border-zinc-300 hover:bg-zinc-50 ${BAR[s.tone]} ${s.group === "cancelled" ? "opacity-60" : ""}`}>
      <PostThumb clientId={clientId} post={post} className="h-7 w-7 rounded" />
      <span className="min-w-0 flex-1 text-[11px] leading-[14px]">
        <span className="block truncate font-semibold text-zinc-700">{time}</span>
        <span className={`block truncate text-zinc-600 ${s.group === "cancelled" ? "line-through" : ""}`}>{post.caption || "(no caption)"}</span>
      </span>
    </button>
  );
}

function Calendar() {
  const { client } = useApp();
  const cid = client.client_id;
  const canCreate = client.role === "editor" || client.role === "admin";
  const [tz, setTz] = useState(client.timezone);
  const [month, setMonth] = useState(() => todayIn(client.timezone).slice(0, 7));
  const [filter, setFilter] = useState<StatusGroup | "all">("all");
  const [data, setData] = useState<{ key: string; list: ScheduleList } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [sel, setSel] = useState<Selection | null>(null);
  const seq = useRef(0);
  const key = `${month} ${tz}`;

  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const list = await fetchMonth(cid, month, tz);
      if (mine !== seq.current) return;  // another month, zone or client was chosen meanwhile
      setData({ key: `${month} ${tz}`, list });
      setErr(null);
      // Keep an open post in step with the server (its version changes when the dispatcher moves it).
      setSel((s) => (s && "post" in s ? { post: list.items.find((d) => d.id === s.post.id) ?? s.post } : s));
    } catch (e) {
      if (mine === seq.current) setErr(e instanceof ApiError ? e.message : "Could not load the calendar.");
    }
  }, [cid, month, tz]);

  useEffect(() => {
    void load();
    const t = setInterval(() => { if (document.visibilityState === "visible") void load(); }, REFRESH_MS);
    return () => { seq.current++; clearInterval(t); };
  }, [load]);

  const list = data?.key === key ? data.list : null;  // never show one month's posts under another's heading
  const counts = list ? groupCounts(list.counts) : null;
  const visible = useMemo(() => (list?.items ?? []).filter((d) => filter === "all" || statusInfo(d.status).group === filter), [list, filter]);
  const byDay = useMemo(() => groupByDay(visible), [visible]);
  const today = todayIn(tz);
  const zones = useMemo(() => [...new Set([client.timezone, Intl.DateTimeFormat().resolvedOptions().timeZone, "UTC", "America/New_York", "Europe/London", "Asia/Kolkata"])], [client.timezone]);

  return (
    <div>
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="min-w-48 text-2xl font-semibold tracking-tight" data-testid="calendar-month" aria-live="polite">{monthLabel(month)}</h1>
        <div className="flex gap-1">
          <button className="btn" aria-label="Previous month" onClick={() => setMonth(shiftMonth(month, -1))}><Icon name="left" /></button>
          <button className="btn" onClick={() => setMonth(today.slice(0, 7))}>Today</button>
          <button className="btn" aria-label="Next month" onClick={() => setMonth(shiftMonth(month, 1))}><Icon name="right" /></button>
        </div>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <label className="flex items-center gap-2 text-sm text-zinc-600">Time zone
            <select className="input" aria-label="Display time zone" value={tz} onChange={(e) => setTz(e.target.value)}>
              {zones.map((z) => <option key={z} value={z}>{z}{z === client.timezone ? " (client)" : ""}</option>)}
            </select>
          </label>
          {canCreate && <Link href="/drafts?compose=1" className="btn btn-primary"><Icon name="plus" />Create post</Link>}
        </div>
      </div>

      <div className="mt-4 mb-3 flex flex-wrap gap-1.5" role="group" aria-label="Filter by status">
        {FILTERS.map((f) => {
          const n = f === "all" ? list?.total : counts?.[f];
          return (
            <button key={f} aria-pressed={filter === f} onClick={() => setFilter(f)} data-testid={`filter-${f}`}
              className={`pill border px-3 py-1 ${filter === f ? "border-brand-600 bg-brand-50 text-brand-800" : "border-zinc-200 bg-white text-zinc-600 hover:bg-zinc-50"}`}>
              {f === "all" ? "All posts" : inMode(GROUP_LABELS[f])}<span className="tabular-nums opacity-70">{n ?? "–"}</span>
            </button>
          );
        })}
      </div>

      {err && <Alert tone="error" className="mb-3">{err} <button className="underline" onClick={() => void load()}>Try again</button></Alert>}

      <div className="card overflow-x-auto" aria-busy={!list}>
        <div className="min-w-[840px]">
          <div className="grid grid-cols-7 border-b border-zinc-200 text-xs font-medium text-zinc-500">
            {["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((d) => <div key={d} className="px-2.5 py-2">{d}</div>)}
          </div>
          <div className="grid grid-cols-7 gap-px overflow-hidden rounded-b-xl bg-zinc-200" data-testid="calendar-grid">
            {monthGrid(month).flat().map((date) => {
              const inMonth = date.startsWith(month);
              const posts = byDay.get(date) ?? [];
              return (
                <div key={date} data-testid="calendar-day" data-date={date} className={`min-h-[106px] min-w-0 p-1.5 ${inMonth ? "bg-white" : "bg-zinc-50"}`}>
                  <p className="mb-1 flex items-center justify-between">
                    <time dateTime={date} aria-label={longDayLabel(date)} aria-current={date === today ? "date" : undefined}
                      className={`flex h-6 min-w-6 items-center justify-center rounded-full px-1 text-xs tabular-nums ${date === today ? "bg-brand-600 font-semibold text-white" : inMonth ? "font-medium text-zinc-700" : "text-zinc-400"}`}>
                      {Number(date.slice(8))}
                    </time>
                  </p>
                  {!list && inMonth && !err && Number(date.slice(8)) % 3 === 0 && <div className="skeleton h-9" />}
                  <div className="space-y-1">
                    {posts.slice(0, PER_DAY).map((d) => <Chip key={d.id} clientId={cid} post={d} onOpen={() => setSel({ post: d })} />)}
                    {posts.length > PER_DAY && (
                      <button className="w-full rounded-md px-1.5 py-0.5 text-left text-[11px] font-semibold text-brand-700 hover:bg-brand-50" data-testid="calendar-more"
                        onClick={() => setSel({ day: date })}>+{posts.length - PER_DAY} more</button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </div>

      {list && list.total === 0 && (
        <div className="card mt-4">
          <EmptyState icon="calendar" title={`Nothing scheduled in ${monthLabel(month)}`}
            action={canCreate && <Link href="/imports" className="btn btn-primary">Import monthly content</Link>}>
            Import a month of posts from a CSV, or schedule a single draft.
          </EmptyState>
        </div>
      )}
      {list && list.total > 0 && visible.length === 0 && <p className="mt-3 text-sm text-zinc-500">No posts match this filter in {monthLabel(month)}.</p>}

      {sel && (
        <PostInspector selection={sel} client={client} dayPosts={"day" in sel ? byDay.get(sel.day) ?? [] : []} onSelect={setSel}
          onClose={() => setSel(null)}
          onChange={(d) => { setSel({ post: d }); void load(); }} />
      )}
    </div>
  );
}

function Keyed() {
  const { client } = useApp();
  return <Calendar key={client.client_id} />;  // client switch: fresh state, open drawer closed
}

export default function CalendarPage() {
  return <AppShell><Keyed /></AppShell>;
}
