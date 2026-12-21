"use client";

// Content calendar: month, week and agenda. Posts sit on the date the server computed for the chosen display
// zone (schedule.display.local_date), and every page of a month is loaded before anything is counted.

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import AppShell, { useApp } from "@/components/AppShell";
import PostInspector, { type Selection } from "@/components/PostInspector";
import { Alert, AlertAction, formatLabel, Icon, IconButton, PostThumb, StatusPill, type IconName } from "@/components/ui";
import { errorText, type Draft } from "@/lib/api";
import { FILTERS, moveByKey, moveMonth, readCalendar, VIEWS, weekLabel, writeCalendar, type CalendarState, type CalendarView } from "@/lib/calendar";
import { inMode } from "@/lib/mode";
import {
  addDays, fetchMonth, GROUP_LABELS, groupByDay, groupCounts, longDayLabel, monthGrid, monthLabel, postTitle, statusInfo, timeLabel, todayIn, weekdayLabel, weekOf,
} from "@/lib/posts";
import { DOT_CLASS } from "@/lib/schedule";
import { useDismiss, useMedia } from "@/lib/useUi";

const PER_DAY = 3;
const REFRESH_MS = 20_000;
const VIEW_LABELS: Record<CalendarView, string> = { month: "Month", week: "Week", agenda: "Agenda" };
const FILTER_LABELS = { ...GROUP_LABELS, all: "All" };

const timeOf = (p: Draft) => timeLabel(p.schedule!.display!.local_time);

/** Status without relying on colour: a dot for planned, a tick for published, a triangle for trouble. */
function Mark({ status }: { status: string }) {
  const s = statusInfo(status);
  const icon: IconName | null = s.group === "published" ? "check" : s.group === "attention" ? "alert" : null;
  if (icon) return <Icon name={icon} className={`size-3.5 stroke-[2.25] ${s.group === "published" ? "text-ok-ink" : "text-bad-ink"}`} />;
  return <span aria-hidden="true" className={`size-1.5 flex-none rounded-full ${DOT_CLASS[s.tone]}`} />;
}

type PostProps = { clientId: string; post: Draft; onOpen: () => void };
const attrs = (post: Draft) => ({ "data-testid": "calendar-post", "data-status": post.status, "data-id": post.id, title: statusInfo(post.status).label });
/** What the picture and the mark say, for people who hear the page. */
const Spoken = ({ post }: { post: Draft }) => <span className="sr-only">. {statusInfo(post.status).label}, {formatLabel(post)}</span>;

function Chip({ clientId, post, onOpen }: PostProps) {
  const cancelled = post.status === "CANCELLED";
  const trouble = statusInfo(post.status).group === "attention";
  return (
    <button type="button" onClick={onOpen} {...attrs(post)} className="-mx-1 flex w-[calc(100%+0.5rem)] items-center gap-2 rounded-lg p-1 text-left transition-colors duration-150 hover:bg-hover">
      <PostThumb clientId={clientId} post={post} className={`h-9 w-[30px] rounded-md ${cancelled ? "opacity-50" : ""}`} />
      <span className="min-w-0 flex-1 text-xs leading-4">
        <span className="flex items-center gap-1.5 font-[650] tabular-nums">{timeOf(post)}<Mark status={post.status} /></span>
        <span className={`block truncate ${trouble ? "font-semibold text-bad-ink" : "text-muted"} ${cancelled ? "line-through" : ""}`}>{trouble ? statusInfo(post.status).label : postTitle(post)}</span>
      </span>
      <Spoken post={post} />
    </button>
  );
}

/** A day with one post has room to show it. */
function Banner({ clientId, post, onOpen }: PostProps) {
  return (
    <button type="button" onClick={onOpen} {...attrs(post)} className="group/post block w-full rounded-[10px] text-left">
      <span className="relative block">
        <PostThumb clientId={clientId} post={post} className="aspect-[2/1] w-full rounded-[10px] [&_img]:object-top transition-[filter] duration-150 group-hover/post:brightness-95" />
        <span className="absolute bottom-1.5 left-1.5 rounded-md bg-[#15131c]/85 px-1.5 text-xs leading-5 font-semibold text-white tabular-nums">{timeOf(post)}</span>
      </span>
      <span className="mt-1.5 flex items-center gap-1.5 text-xs leading-4 text-muted"><Mark status={post.status} /><span className="truncate">{postTitle(post)}</span></span>
      <Spoken post={post} />
    </button>
  );
}

function Card({ clientId, post, onOpen }: PostProps) {
  return (
    <button type="button" onClick={onOpen} {...attrs(post)} className="group/post block w-full rounded-xl text-left">
      <PostThumb clientId={clientId} post={post} words={post.caption} className="aspect-square w-full rounded-xl transition-[filter] duration-150 group-hover/post:brightness-95" />
      <span className="mt-2 block text-[13px] leading-[18px] font-[650] tabular-nums">{timeOf(post)}</span>
      <span className="mt-0.5 line-clamp-2 text-xs leading-4 text-muted">{postTitle(post)}</span>
      <span className="mt-1.5 block [&_.pill]:whitespace-normal"><StatusPill status={post.status} /></span>
    </button>
  );
}

function Row({ clientId, post, onOpen }: PostProps) {
  return (
    <button type="button" onClick={onOpen} {...attrs(post)} className="-mx-2 flex w-[calc(100%+1rem)] items-center gap-3 rounded-xl p-2 text-left transition-colors duration-150 hover:bg-hover">
      <PostThumb clientId={clientId} post={post} className="size-14 rounded-[10px]" />
      <span className="min-w-0 flex-1">
        <span className="flex flex-wrap items-center gap-x-2 gap-y-1"><span className="font-[650] tabular-nums">{timeOf(post)}</span><StatusPill status={post.status} /></span>
        <span className="mt-0.5 block truncate">{postTitle(post)}</span>
        <span className="block text-xs leading-4 text-subtle">{formatLabel(post)}</span>
      </span>
      <Icon name="right" className="size-4 text-subtle" />
    </button>
  );
}

const AddLink = ({ date, className = "" }: { date: string; className?: string }) => (
  <Link href={`/drafts?compose=1&date=${date}`} aria-label={`Create a post for ${longDayLabel(date)}`} data-testid="calendar-add"
    className={`flex items-center justify-center rounded-md text-muted transition-colors duration-150 hover:bg-selected hover:text-brand-ink ${className}`}><Icon name="plus" /></Link>
);

/** Year arrows and twelve months, opened from the page heading. */
function MonthPicker({ month, label, onPick }: { month: string; label: string; onPick: (month: string) => void }) {
  const [open, setOpen] = useState(false);
  const [year, setYear] = useState(Number(month.slice(0, 4)));
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const close = () => { setOpen(false); button.current?.focus(); };
  useDismiss(open, box, (byKey) => (byKey ? close() : setOpen(false)));
  return (
    <div ref={box} className="relative">
      <h1 className="h1">
        <button ref={button} type="button" aria-expanded={open} aria-haspopup="dialog" className="-ml-2 flex items-center gap-1.5 rounded-lg px-2 hover:bg-hover"
          onClick={() => { setYear(Number(month.slice(0, 4))); setOpen(!open); }}>
          <span data-testid="calendar-month" aria-live="polite">{label}</span><Icon name="down" className="size-4 text-subtle" />
        </button>
      </h1>
      {open && (
        <div role="dialog" aria-label="Choose a month" className="absolute top-full left-0 z-30 mt-1.5 w-64 rounded-2xl border border-line bg-raised p-3 shadow-pop">
          <div className="flex items-center justify-between">
            <IconButton icon="left" label="Previous year" tip={null} className="btn-ghost btn-sm" onClick={() => setYear(year - 1)} />
            <span className="font-[650] tabular-nums" aria-live="polite">{year}</span>
            <IconButton icon="right" label="Next year" tip={null} className="btn-ghost btn-sm" onClick={() => setYear(year + 1)} />
          </div>
          <div className="mt-2 grid grid-cols-3 gap-1">
            {Array.from({ length: 12 }, (_, i) => `${year}-${String(i + 1).padStart(2, "0")}`).map((m) => (
              <button key={m} type="button" aria-label={monthLabel(m)} aria-pressed={m === month} onClick={() => { onPick(m); close(); }}
                className={`min-h-9 rounded-lg font-semibold ${m === month ? "bg-selected text-brand-ink" : "text-muted hover:bg-hover hover:text-ink"}`}>{monthLabel(m).slice(0, 3)}</button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

function Calendar() {
  const { client } = useApp();
  const cid = client.client_id;
  const canCreate = client.role === "editor" || client.role === "admin";
  const [tz, setTz] = useState(client.timezone);
  const today = todayIn(tz);
  const [state, setState] = useState<CalendarState>(() => readCalendar(window.location.search, today));
  const narrow = useMedia("(max-width: 767px)");
  const view = state.view ?? (narrow ? "agenda" : "month");
  const { date, filter } = state;
  const month = date.slice(0, 7);
  const week = useMemo(() => weekOf(date), [date]);
  // A week can touch two months; each month is always read whole.
  const wanted = view === "week" ? [...new Set([week[0].slice(0, 7), week[6].slice(0, 7)])].join(" ") : month;

  const [data, setData] = useState<{ key: string; items: Draft[]; counts: Record<string, number> } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [sel, setSel] = useState<Selection | null>(null);
  const [earlier, setEarlier] = useState(false);
  const seq = useRef(0);
  const grid = useRef<HTMLDivElement>(null);
  const follow = useRef(false);
  const key = `${wanted} ${tz}`;

  const go = (patch: Partial<CalendarState>) => {
    const next = { ...state, ...patch };
    setState(next);
    window.history.replaceState(null, "", writeCalendar(next));
  };

  const load = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const lists = await Promise.all(wanted.split(" ").map((m) => fetchMonth(cid, m, tz)));
      if (mine !== seq.current) return;  // another month, zone or client was chosen meanwhile
      const items = [...new Map(lists.flatMap((l) => l.items).map((d) => [d.id, d])).values()];
      const counts: Record<string, number> = {};
      for (const l of lists) for (const [s, n] of Object.entries(l.counts)) counts[s] = (counts[s] ?? 0) + n;
      setData({ key: `${wanted} ${tz}`, items, counts });
      setErr(null);
      // Keep an open post in step with the server (its version changes when the dispatcher moves it).
      setSel((s) => (s && "post" in s ? { post: items.find((d) => d.id === s.post.id) ?? s.post } : s));
    } catch (e) {
      if (mine === seq.current) setErr(errorText(e, "Could not load the calendar."));
    }
  }, [cid, wanted, tz]);

  useEffect(() => {
    void load();
    const t = setInterval(() => { if (document.visibilityState === "visible") void load(); }, REFRESH_MS);
    return () => { seq.current++; clearInterval(t); };
  }, [load]);

  // After an arrow key, focus moves with the day, also into another month.
  useEffect(() => {
    if (!follow.current) return;
    follow.current = false;
    grid.current?.querySelector<HTMLElement>(`[data-date="${date}"] [data-day]`)?.focus();
  }, [date]);

  const shown = data?.key === key ? data : null;  // never show one month's posts under another's heading
  const inView = useMemo(() => {
    const items = shown?.items ?? [];
    if (view !== "week") return items;
    return items.filter((d) => week.includes(d.schedule?.display?.local_date ?? ""));
  }, [shown, view, week]);
  const counts = useMemo(() => {
    if (!shown) return null;
    const by = view === "week" ? inView.reduce<Record<string, number>>((o, d) => ({ ...o, [d.status]: (o[d.status] ?? 0) + 1 }), {}) : shown.counts;
    return { ...groupCounts(by), all: Object.values(by).reduce((a, b) => a + b, 0) };
  }, [shown, view, inView]);
  const visible = useMemo(() => inView.filter((d) => filter === "all" || statusInfo(d.status).group === filter), [inView, filter]);
  const byDay = useMemo(() => groupByDay(visible), [visible]);
  const zones = useMemo(() => [...new Set([client.timezone, Intl.DateTimeFormat().resolvedOptions().timeZone, "UTC", "America/New_York", "Europe/London", "Asia/Kolkata"])], [client.timezone]);

  const unit = view === "week" ? "week" : "month";
  const label = view === "week" ? weekLabel(week) : monthLabel(month);
  const step = (n: number) => go({ date: view === "week" ? addDays(date, 7 * n) : moveMonth(date, n) });
  const open = (post: Draft) => setSel({ post });
  const canAdd = (day: string) => canCreate && day >= today;

  function onKeyDown(e: React.KeyboardEvent) {
    if (!(e.target as HTMLElement).dataset.day || e.ctrlKey || e.metaKey || e.altKey) return;
    const next = moveByKey(e.key, date);
    if (!next) return;
    e.preventDefault();
    follow.current = true;
    go({ date: next });
  }

  /** The day number: one tab stop for the whole grid, arrow keys move it, Enter opens the day. */
  const dayButton = (day: string, muted = false) => {
    const n = byDay.get(day)?.length ?? 0;
    return (
      <button type="button" data-day={day} tabIndex={day === date ? 0 : -1} aria-label={`${longDayLabel(day)}, ${n === 0 ? "no posts" : n === 1 ? "1 post" : `${n} posts`}`}
        onClick={() => { go({ date: day }); if (n > 0) setSel({ day }); }}
        className={`flex h-6 min-w-6 items-center justify-center rounded-md px-1 text-[13px] font-semibold tabular-nums ${day === today ? "bg-brand text-on-brand" : day === date ? "bg-selected text-brand-ink" : muted ? "text-subtle" : "text-ink hover:bg-hover"}`}>
        <time dateTime={day} aria-current={day === today ? "date" : undefined}>{Number(day.slice(8))}</time>
      </button>
    );
  };

  // In the current month the agenda starts today; what already happened is one press away.
  const allDays = [...byDay.keys()].sort();
  const past = view === "agenda" && month === today.slice(0, 7) && !earlier ? allDays.filter((d) => d < today) : [];
  const agendaDays = allDays.slice(past.length);
  const empty = counts && counts.all === 0;

  return (
    <div>
      <div className="px-4 pt-6 sm:px-7">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-3 sm:gap-x-4">
          <MonthPicker month={month} label={label} onPick={(m) => go({ date: today.startsWith(m) ? today : `${m}-01` })} />
          <div className="flex gap-1 max-sm:ml-auto">
            <IconButton icon="left" label={`Previous ${unit}`} onClick={() => step(-1)} />
            <button type="button" className="btn" onClick={() => go({ date: today })}>Today</button>
            <IconButton icon="right" label={`Next ${unit}`} onClick={() => step(1)} />
          </div>
          <div className="flex items-center gap-2 max-sm:w-full md:ml-auto">
            <div className="seg" role="group" aria-label="View">
              {VIEWS.map((v) => <button key={v} type="button" aria-pressed={view === v} data-testid={`view-${v}`} onClick={() => go({ view: v })}>{VIEW_LABELS[v]}</button>)}
            </div>
            <select className="input max-w-52 min-w-0 max-sm:flex-1" aria-label="Display time zone" title="Display time zone" value={tz} onChange={(e) => setTz(e.target.value)}>
              {zones.map((z) => <option key={z} value={z}>{z.replaceAll("_", " ")}{z === client.timezone ? " (client)" : ""}</option>)}
            </select>
          </div>
        </div>
        <div className="tabs mt-4" role="group" aria-label="Filter by status">
          {FILTERS.map((f) => (
            <button key={f} type="button" aria-pressed={filter === f} onClick={() => go({ filter: f })} data-testid={`filter-${f}`}>
              {inMode(FILTER_LABELS[f])} <span className="font-medium tabular-nums opacity-80">{counts ? counts[f as keyof typeof counts] : "–"}</span>
            </button>
          ))}
        </div>
      </div>

      <div className="border-t border-line">
        {err && <div className="px-4 pt-4 pb-4 sm:px-7"><Alert tone="error">{shown ? "Could not refresh the calendar. What you see may be out of date." : err} <AlertAction onClick={() => void load()}>Try again</AlertAction></Alert></div>}
        {empty && (
          <div className="flex flex-wrap items-center gap-x-4 gap-y-3 bg-sunken px-4 py-4 sm:px-7" data-testid="calendar-empty">
            <p className="min-w-0 flex-1 basis-60"><span className="font-[650]">Nothing scheduled {view === "week" ? "this week" : `in ${monthLabel(month)}`}.</span> <span className="text-muted">{canCreate ? "Pick a day to start, or bring in a whole month at once." : "Posts appear here once someone schedules them."}</span></p>
            {canCreate && <Link href="/imports" className="btn"><Icon name="upload" />Import a month</Link>}
          </div>
        )}
        {counts && !empty && visible.length === 0 && (
          <p className="bg-sunken px-4 py-3 text-muted sm:px-7">No posts match this filter {view === "week" ? "this week" : `in ${monthLabel(month)}`}. <button type="button" className="link" onClick={() => go({ filter: "all" })}>Show all</button></p>
        )}

        {view === "agenda" || (view === "week" && narrow) ? (
          <div className="mx-auto w-full max-w-4xl px-4 pb-16 sm:px-7" aria-busy={!shown} data-testid="calendar-agenda">
            {!shown && !err && <div className="space-y-3 pt-6">{[0, 1, 2, 3].map((i) => <div key={i} className="skeleton h-16" />)}</div>}
            {past.length > 0 && <button type="button" className="btn btn-sm mt-4" onClick={() => setEarlier(true)}><Icon name="up" />Show {past.reduce((n, d) => n + byDay.get(d)!.length, 0)} earlier this month</button>}
            {past.length > 0 && agendaDays.length === 0 && <p className="py-6 text-muted">Nothing else is planned this month.</p>}
            {agendaDays.map((day) => (
              <section key={day} aria-label={longDayLabel(day)} className="grid border-b border-line py-4 last:border-0 sm:grid-cols-[9rem_1fr] sm:gap-4">
                <h2 className={`pt-2 font-[650] ${day === today ? "text-brand-ink" : ""}`}>{day === today ? "Today" : weekdayLabel(day)} <span className="font-medium text-subtle">{longDayLabel(day).split(", ")[1]}</span></h2>
                <div className="min-w-0">{byDay.get(day)!.map((p) => <Row key={p.id} clientId={cid} post={p} onOpen={() => open(p)} />)}</div>
              </section>
            ))}
          </div>
        ) : view === "week" ? (
          <div className="overflow-x-auto" ref={grid} onKeyDown={onKeyDown} aria-busy={!shown} data-testid="calendar-week">
            <div className="grid min-h-[34rem] min-w-[58rem] grid-cols-7 divide-x divide-line border-b border-line">
              {week.map((day) => (
                <div key={day} data-testid="calendar-day" data-date={day} className="group min-w-0 px-2.5 pt-2.5 pb-4">
                  <div className="mb-2.5 flex items-center gap-1.5"><span className="text-xs font-semibold text-subtle">{weekdayLabel(day)}</span>{dayButton(day)}{canAdd(day) && <AddLink date={day} className="ml-auto size-6" />}</div>
                  {!shown && !err && <div className="skeleton aspect-square rounded-xl" />}
                  <div className="space-y-5">{(byDay.get(day) ?? []).map((p) => <Card key={p.id} clientId={cid} post={p} onOpen={() => open(p)} />)}</div>
                </div>
              ))}
            </div>
          </div>
        ) : (
          <>
            <div aria-hidden="true" className="grid grid-cols-7 border-b border-line text-xs font-semibold text-subtle">
              {["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((d) => <div key={d} className="px-2 py-1.5 max-md:text-center">{d}</div>)}
            </div>
            <div ref={grid} onKeyDown={onKeyDown} aria-busy={!shown} data-testid="calendar-grid" className="grid grid-cols-7 border-b border-line">
              {monthGrid(month).flat().map((day, i) => {
                const inMonth = day.startsWith(month);
                const posts = byDay.get(day) ?? [];
                const [only] = posts;
                const banner = posts.length === 1 && only.media[0]?.kind === "IMAGE" && only.status !== "CANCELLED";
                return (
                  <div key={day} data-testid="calendar-day" data-date={day}
                    className={`group min-w-0 border-line p-1.5 max-md:min-h-14 md:min-h-24 md:px-2 md:pb-2 ${i % 7 ? "border-l" : ""} ${i > 6 ? "border-t" : ""} ${inMonth ? "" : "bg-sunken"}`}>
                    <div className="flex items-center justify-between max-md:justify-center md:mb-1">
                      {dayButton(day, !inMonth)}
                      {inMonth && canAdd(day) && <AddLink date={day} className="size-6 opacity-0 group-focus-within:opacity-100 group-hover:opacity-100 focus-visible:opacity-100 max-md:hidden pointer-coarse:opacity-100" />}
                    </div>
                    {!shown && inMonth && !err && Number(day.slice(8)) % 3 === 0 && <div className="skeleton h-9 max-md:hidden" />}
                    {narrow ? posts.length > 0 && <div aria-hidden="true" className="mt-1.5 flex justify-center gap-1">{posts.slice(0, 3).map((p) => <span key={p.id} className={`size-1.5 rounded-full ${DOT_CLASS[statusInfo(p.status).tone]}`} />)}</div>
                      : banner ? <Banner clientId={cid} post={only} onOpen={() => open(only)} /> : (
                        <div className="space-y-0.5">
                          {posts.slice(0, PER_DAY).map((p) => <Chip key={p.id} clientId={cid} post={p} onOpen={() => open(p)} />)}
                          {posts.length > PER_DAY && <button type="button" className="rounded-md px-1 py-0.5 text-xs font-semibold text-brand-ink hover:underline" data-testid="calendar-more" onClick={() => setSel({ day })}>+{posts.length - PER_DAY} more</button>}
                        </div>
                      )}
                  </div>
                );
              })}
            </div>
          </>
        )}
      </div>

      {sel && (
        <PostInspector selection={sel} client={client} dayPosts={"day" in sel ? byDay.get(sel.day) ?? [] : []} onSelect={setSel} canAdd={"day" in sel && canAdd(sel.day)}
          onClose={() => setSel(null)} onChange={(d) => { setSel({ post: d }); void load(); }} />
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
