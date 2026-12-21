// Calendar view state kept in the address, so a view can be linked, reloaded and reached from the dashboard
// (pure; unit-tested in calendar.test.ts).

import { addDays, isDate, isMonth, shiftMonth, weekOf, type StatusGroup } from "./posts";

export type CalendarView = "month" | "week" | "agenda";
export type CalendarFilter = StatusGroup | "all";
export const VIEWS: CalendarView[] = ["month", "week", "agenda"];
export const FILTERS: CalendarFilter[] = ["all", "pending", "published", "attention", "cancelled"];
export type CalendarState = { view: CalendarView | null; date: string; filter: CalendarFilter };

/** Anything unknown in the address falls back to the default. `view: null` = not chosen (depends on the screen). */
export function readCalendar(search: string, today: string): CalendarState {
  const q = new URLSearchParams(search);
  const date = q.get("date"), month = q.get("month"), view = q.get("view"), filter = q.get("filter");
  return {
    view: VIEWS.find((v) => v === view) ?? null,
    date: isDate(date) ? date : isMonth(month) ? (today.startsWith(month) ? today : `${month}-01`) : today,
    filter: FILTERS.find((f) => f === filter) ?? "all",
  };
}
export function writeCalendar(s: CalendarState): string {
  const q = new URLSearchParams({ date: s.date });
  if (s.view) q.set("view", s.view);
  if (s.filter !== "all") q.set("filter", s.filter);
  return `?${q}`;
}

/** The same day in another month, or that month's last day. */
export function moveMonth(date: string, delta: number): string {
  const month = shiftMonth(date.slice(0, 7), delta);
  const last = addDays(`${shiftMonth(month, 1)}-01`, -1);
  const same = `${month}${date.slice(7)}`;
  return same > last ? last : same;
}

/** Keyboard movement between days. Null = the key is not a calendar key. */
export function moveByKey(key: string, date: string): string | null {
  switch (key) {
    case "ArrowLeft": return addDays(date, -1);
    case "ArrowRight": return addDays(date, 1);
    case "ArrowUp": return addDays(date, -7);
    case "ArrowDown": return addDays(date, 7);
    case "Home": return weekOf(date)[0];
    case "End": return weekOf(date)[6];
    case "PageUp": return moveMonth(date, -1);
    case "PageDown": return moveMonth(date, 1);
    default: return null;
  }
}

const part = (d: string, o: Intl.DateTimeFormatOptions) => new Intl.DateTimeFormat("en-US", { ...o, timeZone: "UTC" }).format(new Date(`${d}T00:00:00Z`));
/** "Dec 21 – 27, 2026", or "Dec 28 – Jan 3, 2027" across months. */
export function weekLabel(week: string[]): string {
  const [a, b] = [week[0], week[6]];
  const end = a.slice(0, 7) === b.slice(0, 7) ? part(b, { day: "numeric" }) : part(b, { month: "short", day: "numeric" });
  return `${part(a, { month: "short", day: "numeric" })} – ${end}, ${b.slice(0, 4)}`;
}
