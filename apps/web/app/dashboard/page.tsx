"use client";

// Overview: what goes out next, what needs a person, how the month stands. Every number is a count the API
// returned for this client; nothing is estimated here.
// Sources: /schedule (month counts, coming posts), /drafts, /instagram and /dispatch.

import Link from "next/link";
import { useEffect, useState } from "react";
import AppShell, { useApp } from "@/components/AppShell";
import { Alert, AlertAction, Icon, IconButton, PostThumb, StatusPill, Tag, formatLabel, type IconName } from "@/components/ui";
import { api, type Draft } from "@/lib/api";
import { STATE_LABELS, type ConnectionStatus } from "@/lib/instagram";
import { inMode } from "@/lib/mode";
import {
  addDays, ATTENTION_STATUSES, COMPONENT_LABELS, dayLabel, dispatcherHealth, groupByDay, groupCounts, monthLabel, postTitle, shiftMonth,
  statusInfo, timeLabel, todayIn, weekdayLabel, type ScheduleList,
} from "@/lib/posts";
import { DOT_CLASS, reasonText, type DispatchStatus, type DispatchTone } from "@/lib/schedule";
import { useRead, type Load } from "@/lib/useRead";

const DAYS = 7;
const LATER_SHOWN = 4;

/** Shown beside old data when a refresh failed, or instead of data that never arrived. */
function LoadError({ load, what }: { load: Load<unknown>; what: string }) {
  if (!load.error) return null;
  return (
    <Alert tone={load.data ? "warn" : "error"} className="mb-3">
      {load.data ? `Could not refresh ${what}. What you see may be out of date. ` : `Could not load ${what}. ${load.error} `}
      <AlertAction onClick={load.reload}>Try again</AlertAction>
    </Alert>
  );
}

function Head({ title, note, link, children }: { title: string; note?: string; link?: { href: string; label: string }; children?: React.ReactNode }) {
  return (
    <div className="mb-3 flex min-h-8 items-center gap-2">
      <h2 className="h2">{title}</h2>{note && <span className="text-muted tabular-nums">{note}</span>}{children}
      {link && <Link href={link.href} className="link ml-auto">{link.label}</Link>}
    </div>
  );
}

const Rows = ({ n = 3 }: { n?: number }) => <div className="space-y-3 border-t border-line pt-3">{Array.from({ length: n }, (_, i) => <div key={i} className="skeleton h-12" />)}</div>;

function PostRow({ clientId, post, note }: { clientId: string; post: Draft; note: string }) {
  return (
    <li>
      <Link href={`/drafts/${post.id}`} className="-mx-2 flex items-center gap-3 rounded-xl px-2 py-2.5 transition-colors duration-150 hover:bg-hover">
        <PostThumb clientId={clientId} post={post} className="h-[50px] w-10 rounded-lg" />
        <span className="min-w-0 flex-1">
          <span className="block truncate font-semibold">{postTitle(post)}</span>
          <span className="block truncate text-xs leading-4 text-subtle">{note}</span>
        </span>
        <StatusPill status={post.status} />
      </Link>
    </li>
  );
}

/** The next seven days as square frames. An empty day offers to fill it. */
function Week({ clientId, days, byDay, canCreate }: { clientId: string; days: string[]; byDay: Map<string, Draft[]> | null; canCreate: boolean }) {
  return (
    <ol className="-mx-4 flex snap-x scroll-px-4 gap-3 overflow-x-auto px-4 pb-2 sm:-mx-7 sm:scroll-px-7 sm:px-7 xl:mx-0 xl:grid xl:grid-cols-7 xl:overflow-visible xl:px-0 xl:pb-0">
      {days.map((day, i) => {
        const posts = byDay?.get(day) ?? [];
        const [first] = posts;
        return (
          <li key={day} className="w-36 flex-none snap-start xl:w-auto">
            <p className="mb-2 flex items-baseline gap-1.5"><span className={`font-semibold ${i === 0 ? "text-brand-ink" : ""}`}>{i === 0 ? "Today" : weekdayLabel(day)}</span><span className="text-[13px] text-subtle tabular-nums">{Number(day.slice(8))}</span></p>
            {!byDay ? <div className="skeleton aspect-square rounded-xl" /> : first ? (
              <>
                <Link href={`/drafts/${first.id}`} className="group block rounded-xl">
                  <span className="relative block">
                    <PostThumb clientId={clientId} post={first} words={first.caption} className="aspect-square w-full rounded-xl transition-[filter] duration-150 group-hover:brightness-95" />
                    <span className="absolute bottom-2 left-2 rounded-md bg-[#15131c]/85 px-2 py-0.5 text-[13px] leading-5 font-semibold text-white tabular-nums">{timeLabel(first.schedule!.display!.local_time)}</span>
                  </span>
                  <span className="mt-2 line-clamp-2 text-xs leading-4 text-muted group-hover:text-ink">{postTitle(first)}</span>
                </Link>
                {/* "Scheduled" is what a coming post normally is; anything else is said. */}
                {first.status !== "PENDING" && <span className="mt-1.5 block"><StatusPill status={first.status} /></span>}
                {posts.length > 1 && <Link href={`/calendar?view=week&date=${day}`} className="link mt-1 inline-block text-xs">+{posts.length - 1} more</Link>}
              </>
            ) : canCreate ? (
              <Link href={`/drafts?compose=1&date=${day}`} aria-label={`Create a post for ${dayLabel(day)}`}
                className="flex aspect-square items-center justify-center rounded-xl border border-dashed border-line-strong text-subtle transition-colors duration-150 hover:border-brand hover:bg-selected hover:text-brand-ink"><Icon name="plus" className="size-5" /></Link>
            ) : <div className="flex aspect-square items-center justify-center rounded-xl border border-dashed border-line-strong text-xs text-subtle">No posts</div>}
          </li>
        );
      })}
    </ol>
  );
}

function Month({ clientId, zone }: { clientId: string; zone: string }) {
  const now = todayIn(zone).slice(0, 7);
  const [month, setMonth] = useState(now);
  const load = useRead<ScheduleList>(`/clients/${clientId}/schedule?month=${month}&tz=${encodeURIComponent(zone)}&limit=1`);
  const c = load.data && groupCounts(load.data.counts);
  const waiting = load.data?.counts.AWAITING_APPROVAL ?? 0;
  const rows: { key: "pending" | "published" | "attention"; label: string; tone: DispatchTone; testId: string; note?: string }[] = [
    { key: "pending", label: "Waiting to publish", tone: "info", testId: "stat-pending", note: waiting ? `${waiting} awaiting approval` : undefined },
    { key: "published", label: inMode("Published in simulation"), tone: "success", testId: "stat-published" },
    { key: "attention", label: "Needs attention", tone: "error", testId: "stat-attention" },
  ];
  return (
    <section aria-label="Month summary">
      <div className="mb-3 flex min-h-8 items-center gap-1">
        <h2 className="h2 mr-1" data-testid="dash-month">{monthLabel(month)}</h2>
        <IconButton icon="left" label="Previous month" className="btn-ghost btn-sm" onClick={() => setMonth(shiftMonth(month, -1))} />
        <IconButton icon="right" label="Next month" className="btn-ghost btn-sm" onClick={() => setMonth(shiftMonth(month, 1))} />
        <span className="ml-auto text-muted">{c ? <><span data-testid="stat-total" className="font-semibold text-ink tabular-nums">{c.scheduled}</span> scheduled{c.cancelled > 0 && `, ${c.cancelled} cancelled`}</> : ""}</span>
      </div>
      <LoadError load={load} what="this month" />
      {!c ? !load.error && <Rows /> : (
        <>
          <div aria-hidden="true" className="flex h-2 gap-0.5 overflow-hidden rounded-full bg-neutral-soft">
            {rows.map((r) => c[r.key] > 0 && <span key={r.key} className={DOT_CLASS[r.tone]} style={{ flexGrow: c[r.key] }} />)}
          </div>
          <ul className="mt-2 divide-y divide-line">
            {rows.map((r) => (
              <li key={r.key}>
                <Link href={`/calendar?month=${month}&filter=${r.key}`} className="-mx-2 flex min-h-11 items-center gap-2 rounded-lg px-2 transition-colors duration-150 hover:bg-hover">
                  <Tag tone={r.tone}>{r.label}</Tag>{r.note && <span className="text-xs text-muted">{r.note}</span>}
                  <span data-testid={r.testId} className="ml-auto font-[650] tabular-nums">{c[r.key]}</span><Icon name="right" className="size-3.5 text-subtle" />
                </Link>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

const HEALTH: Record<string, { text: string; tone: DispatchTone }> = {
  running: { text: "Running in simulation", tone: "success" }, degraded: { text: "Not fully running", tone: "error" },
  paused: { text: "Paused", tone: "warn" }, off: { text: "Off", tone: "neutral" },
};
function Service({ load }: { load: Load<DispatchStatus> }) {
  const h = load.data && dispatcherHealth(load.data);
  return (
    <section data-testid="dash-dispatcher">
      <Head title="Publishing service" link={{ href: "/schedule", label: "Schedule" }} />
      <LoadError load={load} what="the publishing service" />
      {!h ? !load.error && <Rows n={1} /> : (
        <details className="border-t border-line">
          <summary className="flex min-h-12 items-center gap-2.5">
            <Tag tone={HEALTH[h.state].tone} data-testid="dispatcher-health" data-state={h.state}>{inMode(HEALTH[h.state].text)}</Tag>
            <span className="min-w-0 flex-1 truncate text-muted">{reasonText(h.problem ?? h.parts.find((p) => !p.ok)?.reason ?? null)}</span>
            {h.state !== "off" && <Icon name="right" className="chevron size-4 text-subtle" />}
          </summary>
          {h.state !== "off" && (
            <ul className="space-y-2 pb-2">
              {h.parts.map((p) => (
                <li key={p.name} className="flex items-center gap-2.5">
                  <span aria-hidden="true" className={`size-2 rounded-full ${p.ok ? "bg-ok-dot" : "bg-bad-dot"}`} />
                  <span className="flex-1">{COMPONENT_LABELS[p.name]}</span>
                  <span className="text-xs text-muted">{p.age === null ? "not seen" : p.ok ? "healthy" : p.reason ? "waiting" : `last seen ${Math.round(p.age)} s ago`}</span>
                </li>
              ))}
            </ul>
          )}
        </details>
      )}
    </section>
  );
}

/** Posts that need a person, whatever their month. Asks only for the statuses the server says exist. */
function useAttention(clientId: string, status: DispatchStatus | null): Draft[] {
  const wanted = status ? ATTENTION_STATUSES.filter((s) => status.posts_by_status[s] > 0).join(",") : "";
  const [posts, setPosts] = useState<Draft[]>([]);
  useEffect(() => {
    let live = true;
    if (!wanted) { setPosts([]); return; }
    Promise.all(wanted.split(",").map((s) => api<{ items: Draft[] }>(`/clients/${clientId}/drafts?status=${s}&limit=5`)))
      .then((r) => { if (live) setPosts(r.flatMap((x) => x.items).slice(0, 5)); }).catch(() => undefined);
    return () => { live = false; };
  }, [clientId, wanted]);
  return posts;
}

function Step({ icon, title, text, href, done }: { icon: IconName; title: string; text: string; href: string; done?: boolean }) {
  return (
    <li>
      <Link href={href} className="flex h-full items-start gap-3 rounded-2xl border border-line p-4 transition-colors duration-150 hover:border-line-strong hover:bg-hover">
        <span className={`flex size-9 flex-none items-center justify-center rounded-[10px] ${done ? "bg-ok-soft text-ok-ink" : "bg-selected text-brand-ink"}`}><Icon name={done ? "check" : icon} className="size-[18px]" /></span>
        <span><span className="block font-[650]">{title}{done && <span className="sr-only"> (done)</span>}</span><span className="mt-0.5 block text-[13px] leading-[18px] text-muted">{text}</span></span>
      </Link>
    </li>
  );
}

function Dashboard() {
  const { client } = useApp();
  const cid = client.client_id;
  const canCreate = client.role === "editor" || client.role === "admin";
  // From yesterday, so posts that already went out today stay in today's frame in every time zone.
  const [from] = useState(() => new Date(Date.now() - 86_400_000).toISOString());
  const coming = useRead<ScheduleList>(
    `/clients/${cid}/schedule?from=${from}&to=${new Date(Date.parse(from) + 90 * 86_400_000).toISOString()}&tz=${encodeURIComponent(client.timezone)}&limit=100`);
  const drafts = useRead<{ items: Draft[] }>(`/clients/${cid}/drafts?status=DRAFT&limit=4`);
  const account = useRead<ConnectionStatus>(`/clients/${cid}/instagram`);
  const dispatch = useRead<DispatchStatus>(`/clients/${cid}/dispatch`);
  const attention = useAttention(cid, dispatch.data);

  const today = todayIn(client.timezone);
  const days = Array.from({ length: DAYS }, (_, i) => addDays(today, i));
  const items = coming.data?.items.filter((d) => d.status !== "CANCELLED");
  const byDay = items ? groupByDay(items) : null;
  const inWeek = byDay ? days.reduce((n, d) => n + (byDay.get(d)?.length ?? 0), 0) : null;
  const later = items?.filter((d) => statusInfo(d.status).group === "pending" && (d.schedule?.display?.local_date ?? "") > days[DAYS - 1]).slice(0, LATER_SHOWN);
  const state = account.data?.state;
  const connected = state === "connected";
  const handle = account.data?.connection?.username;
  const isNew = !!byDay && byDay.size === 0 && drafts.data?.items.length === 0 && !dispatch.data?.missed;
  const broken = !!account.data && !connected && state !== "disabled" && !isNew;

  return (
    <div className="page space-y-9">
      <div>
        <h1 className="h1">{client.name}</h1>
        <p className="mt-1 flex min-h-5 flex-wrap items-center gap-x-2 text-muted" data-testid="dash-connection">
          {account.data ? <>
            <span>{handle ? `@${handle}` : "No Instagram account connected"}</span>
            {handle && <><span aria-hidden="true">·</span><span className={connected ? "" : "font-semibold text-bad-ink"}>{STATE_LABELS[account.data.state]}{account.data.connection?.simulated ? " (simulated)" : ""}</span></>}
          </> : account.error ? "The Instagram connection could not be checked." : <span className="skeleton h-4 w-48" />}
        </p>
      </div>

      {(broken || attention.length > 0) && (
        <section data-testid="dash-attention" className="rounded-2xl border border-line bg-sunken px-4 py-3.5 sm:px-5">
          <h2 className="h2">Needs your attention</h2>
          <ul className="mt-1 divide-y divide-line">
            {broken && (
              <li className="flex flex-wrap items-center gap-x-3 gap-y-2 py-2.5">
                <span className="flex size-10 flex-none items-center justify-center rounded-lg bg-bad-soft text-bad-ink"><Icon name="link" className="size-5" /></span>
                <span className="min-w-0 flex-1 basis-52"><span className="block font-semibold">{handle ? `@${handle} is not connected` : "Connect an Instagram account"}</span>
                  <span className="block text-xs leading-4 text-muted">{handle ? "Scheduled posts for this account wait until it is reconnected." : "Posts can be scheduled once an account is connected."}</span></span>
                <Link href="/settings/instagram" className="btn btn-sm">{client.role === "admin" ? (handle ? "Reconnect" : "Connect") : "View account"}</Link>
              </li>
            )}
            {attention.map((p) => <PostRow key={p.id} clientId={cid} post={p} note={[p.schedule?.display && dayLabel(p.schedule.display.local_date), formatLabel(p)].filter(Boolean).join(" · ")} />)}
          </ul>
        </section>
      )}

      {isNew ? (
        <section data-testid="dash-start">
          <Head title="Get started" />
          <ol className="grid gap-3 md:grid-cols-3">
            <Step icon="link" title="Connect Instagram" text="Choose the account this client publishes to." href="/settings/instagram" done={connected} />
            <Step icon="plus" title="Create a post" text="Write a caption, add media and pick a time." href={canCreate ? "/drafts?compose=1" : "/drafts"} />
            <Step icon="upload" title="Import a month" text="Bring a whole plan in from one spreadsheet." href="/imports" />
          </ol>
        </section>
      ) : (
        <section data-testid="dash-upcoming">
          <Head title={`Next ${DAYS} days`} note={inWeek === null ? undefined : `${inWeek} ${inWeek === 1 ? "post" : "posts"}`} link={{ href: "/calendar", label: "Open calendar" }} />
          <LoadError load={coming} what="the coming posts" />
          {(byDay || !coming.error) && <Week clientId={cid} days={days} byDay={byDay} canCreate={canCreate} />}
          {later && later.length > 0 && (
            <div className="mt-8">
              <Head title="Later" />
              <ul className="grid grid-cols-1 gap-x-11 border-t border-line pt-1 lg:grid-cols-2">
                {later.map((p) => <PostRow key={p.id} clientId={cid} post={p} note={`${dayLabel(p.schedule!.display!.local_date)}, ${timeLabel(p.schedule!.display!.local_time)} · ${formatLabel(p)}`} />)}
              </ul>
            </div>
          )}
        </section>
      )}

      <div className="grid grid-cols-1 gap-x-11 gap-y-9 lg:grid-cols-2">
        <Month clientId={cid} zone={client.timezone} />
        <section data-testid="dash-drafts">
          <Head title="Drafts to finish" link={{ href: "/drafts", label: "All posts" }} />
          <LoadError load={drafts} what="drafts" />
          {!drafts.data ? !drafts.error && <Rows /> : drafts.data.items.length === 0 ? (
            <p className="border-t border-line py-4 text-muted">No drafts waiting. New ones appear here until they are scheduled.</p>
          ) : <ul className="border-t border-line pt-1">{drafts.data.items.map((p) => <PostRow key={p.id} clientId={cid} post={p} note={`${formatLabel(p)} · not scheduled`} />)}</ul>}
        </section>
      </div>
      <Service load={dispatch} />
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
