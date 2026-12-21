// Shared view logic for the dashboard, calendar and post lists. Pure except fetchRange (which only reads).
// Dates shown in the calendar always come from the server's `schedule.display` in the requested zone:
// nothing here converts an instant with the browser's own time zone.

import { api, type Draft } from "./api";
import { inMode } from "./mode";
import type { DispatchStatus, DispatchTone } from "./schedule";

export type ScheduleList = {
  items: Draft[]; counts: Record<string, number>; range_start_utc: string; range_end_utc: string;
  display_timezone: string; limit: number; offset: number; total: number;
};

// --- status -----------------------------------------------------------------------------------------
export type StatusGroup = "draft" | "pending" | "published" | "attention" | "cancelled";

const STATUS: Record<string, { label: string; group: StatusGroup; tone: DispatchTone }> = {
  DRAFT: { label: "Draft", group: "draft", tone: "neutral" },
  AWAITING_APPROVAL: { label: "Awaiting approval", group: "pending", tone: "warn" },
  PENDING: { label: "Scheduled", group: "pending", tone: "info" },
  QUEUED: { label: "Preparing", group: "pending", tone: "info" },
  PREPARING: { label: "Preparing", group: "pending", tone: "info" },
  PREPARED: { label: "Prepared", group: "pending", tone: "info" },
  READY: { label: "Prepared", group: "pending", tone: "info" },
  RETRY_WAIT: { label: "Retrying preparation", group: "pending", tone: "warn" },
  AWAITING_PUBLISHER: { label: "Due, not published yet", group: "pending", tone: "info" },
  PUBLISHING: { label: "Publishing in simulation", group: "pending", tone: "warn" },
  PUBLISHED: { label: "Published in simulation", group: "published", tone: "success" },
  PUBLISHED_ID_PENDING: { label: "Published in simulation, ID pending", group: "published", tone: "success" },
  UNKNOWN_PUBLISH: { label: "Needs review: outcome unknown", group: "attention", tone: "error" },
  NEEDS_REVIEW: { label: "Needs review", group: "attention", tone: "error" },
  BLOCKED_AUTH: { label: "Needs reconnect", group: "attention", tone: "error" },
  MISSED: { label: "Missed", group: "attention", tone: "error" },
  FAILED: { label: "Failed", group: "attention", tone: "error" },
  CANCELLED: { label: "Cancelled", group: "cancelled", tone: "neutral" },
};

/** An unrecognised status is never presented as fine: it goes to "attention" with its raw code. */
export const statusInfo = (status: string) => {
  const s = STATUS[status];
  return s ? { ...s, label: inMode(s.label) } : { label: status, group: "attention" as const, tone: "warn" as const };
};

export const ATTENTION_STATUSES = Object.keys(STATUS).filter((s) => STATUS[s].group === "attention");

export const GROUP_LABELS: Record<StatusGroup, string> = {
  draft: "Drafts", pending: "Pending", published: "Published in simulation", attention: "Needs attention", cancelled: "Cancelled",
};

/** Totals per group from the server's per-status counts. `scheduled` = pending + published + attention. */
export function groupCounts(counts: Record<string, number>) {
  const out = { draft: 0, pending: 0, published: 0, attention: 0, cancelled: 0, scheduled: 0 };
  for (const [status, n] of Object.entries(counts)) out[statusInfo(status).group] += n;
  out.scheduled = out.pending + out.published + out.attention;
  return out;
}

/** Server counts in plain words. Several internal states can share one label; those are added together. */
export function labelledCounts(counts: Record<string, number>): [label: string, n: number][] {
  const out = new Map<string, number>();
  for (const [status, n] of Object.entries(counts)) if (n > 0) out.set(statusInfo(status).label, (out.get(statusInfo(status).label) ?? 0) + n);
  return [...out];
}

/** What to call a post in a list. */
export const postTitle = (d: Pick<Draft, "caption" | "format">): string =>
  d.caption || (d.format === "STORY" ? "Story without a caption" : "(no caption)");

/** Case-insensitive match of every word against the caption, import reference and file names. */
export function matchesText(d: Pick<Draft, "caption" | "external_id" | "media">, query: string): boolean {
  const hay = [d.caption, d.external_id ?? "", ...d.media.map((m) => m.display_filename ?? "")].join(" ").toLowerCase();
  return query.toLowerCase().split(/\s+/).every((w) => hay.includes(w));
}

/** The server lists allowed actions per post; the status list is only a fallback for older responses. */
export const isEditable = (d: Draft): boolean =>
  d.dispatch ? d.dispatch.allowed.includes("edit") : ["DRAFT", "PENDING", "AWAITING_APPROVAL"].includes(d.status);

// --- months and days ---------------------------------------------------------------------------------
/** Today's calendar date (YYYY-MM-DD) in a zone. */
export function todayIn(timeZone: string, now = new Date()): string {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-CA", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" })
    .formatToParts(now).map((x) => [x.type, x.value]));
  return `${p.year}-${p.month}-${p.day}`;
}

export function shiftMonth(month: string, delta: number): string {
  const [y, m] = month.split("-").map(Number);
  const d = new Date(Date.UTC(y, m - 1 + delta, 1));
  return d.toISOString().slice(0, 7);
}

/** Monday-first weeks covering the month, as YYYY-MM-DD strings (pure calendar arithmetic, no zones). */
export function monthGrid(month: string): string[][] {
  const [y, m] = month.split("-").map(Number);
  const lead = (new Date(Date.UTC(y, m - 1, 1)).getUTCDay() + 6) % 7;
  const days = new Date(Date.UTC(y, m, 0)).getUTCDate();
  return Array.from({ length: Math.ceil((lead + days) / 7) }, (_, w) =>
    Array.from({ length: 7 }, (_, i) => new Date(Date.UTC(y, m - 1, 1 - lead + w * 7 + i)).toISOString().slice(0, 10)));
}

/** Calendar arithmetic on YYYY-MM-DD, no zones. */
export const addDays = (date: string, n: number): string =>
  new Date(Date.parse(`${date}T00:00:00Z`) + n * 86_400_000).toISOString().slice(0, 10);
export const isDate = (s: string | null | undefined): s is string =>
  !!s && /^\d{4}-\d{2}-\d{2}$/.test(s) && !Number.isNaN(Date.parse(`${s}T00:00:00Z`)) && addDays(s, 0) === s;
export const isMonth = (s: string | null | undefined): s is string => !!s && isDate(`${s}-01`);
/** The Monday-first week that contains the date. */
export const weekOf = (date: string): string[] => {
  const lead = (new Date(`${date}T00:00:00Z`).getUTCDay() + 6) % 7;
  return Array.from({ length: 7 }, (_, i) => addDays(date, i - lead));
};

const fmt = (iso: string, o: Intl.DateTimeFormatOptions) =>
  new Intl.DateTimeFormat("en-US", { ...o, timeZone: "UTC" }).format(new Date(`${iso}T00:00:00Z`));
export const monthLabel = (month: string) => fmt(`${month}-01`, { month: "long", year: "numeric" });
export const dayLabel = (date: string) => fmt(date, { weekday: "short", month: "short", day: "numeric" });
export const weekdayLabel = (date: string) => fmt(date, { weekday: "short" });
export const longDayLabel = (date: string) => fmt(date, { weekday: "long", month: "long", day: "numeric", year: "numeric" });

/** "18:30" -> "6:30 PM" */
export function timeLabel(t: string): string {
  const [h, m] = t.split(":").map(Number);
  return `${h % 12 || 12}:${String(m).padStart(2, "0")} ${h < 12 ? "AM" : "PM"}`;
}

/** Posts per local date in the display zone the server was asked for, in time order. */
export function groupByDay(items: Draft[]): Map<string, Draft[]> {
  const out = new Map<string, Draft[]>();
  for (const d of items) {
    const day = d.schedule?.display?.local_date;
    if (!day) continue;
    const list = out.get(day);
    if (list) list.push(d); else out.set(day, [d]);
  }
  for (const list of out.values()) list.sort((a, b) => a.schedule!.utc.localeCompare(b.schedule!.utc));
  return out;
}

// --- reads -------------------------------------------------------------------------------------------
const PAGE = 100;  // the API's maximum

/** Every post of a month, however many pages that takes. Offsets can shift while posts are being
 *  rescheduled, so rows are de-duplicated by id. */
export async function fetchMonth(
  clientId: string, month: string, tz: string, get: <T>(path: string) => Promise<T> = api,
): Promise<ScheduleList> {
  const seen = new Map<string, Draft>();
  for (let offset = 0; ; offset += PAGE) {
    const q = new URLSearchParams({ month, tz, limit: String(PAGE), offset: String(offset) });
    const page = await get<ScheduleList>(`/clients/${clientId}/schedule?${q}`);
    for (const d of page.items) seen.set(d.id, d);
    if (page.items.length === 0 || offset + page.items.length >= page.total) return { ...page, offset: 0, items: [...seen.values()] };
  }
}

// --- dispatcher health ---------------------------------------------------------------------------------
export const COMPONENT_LABELS: Record<string, string> = {
  sweep: "Schedule sweeper", relay: "Message relay", worker: "Worker", watchdog: "Watchdog",
};
const FRESH_S = 45;

/** Freshest heartbeat per component (a restarted container leaves its old row behind). */
export function dispatcherHealth(st: DispatchStatus) {
  const parts = Object.keys(COMPONENT_LABELS).map((name) => {
    const beats = st.components.filter((c) => c.component === name && c.age_s != null);
    const best = beats.sort((a, b) => a.age_s! - b.age_s!)[0];
    // A process that is up but waiting says why ("idle:<reason>").
    const reason = best?.state.startsWith("idle:") ? best.state.slice(5) : null;
    return { name, reason, age: best?.age_s ?? null, ok: best?.state === "running" && best.age_s! <= FRESH_S };
  });
  const paused = st.pauses.length > 0;
  // The API is never given the broker URL, so it always reports broker_not_configured about ITSELF. The
  // dispatcher's own processes heartbeat "idle:<reason>" if they lack it, and that is what counts here.
  const problem = st.config_problem === "broker_not_configured" ? null : st.config_problem;
  const enabled = st.dispatch_enabled && !problem;
  const state = !enabled ? "off" : paused ? "paused" : parts.every((p) => p.ok) ? "running" : "degraded";
  return { state: state as "off" | "paused" | "running" | "degraded", parts, problem };
}
