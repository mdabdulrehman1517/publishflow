import { describe, expect, it } from "vitest";
import { moveByKey, moveMonth, readCalendar, weekLabel, writeCalendar } from "./calendar";
import { addDays, dispatcherHealth, isDate, isMonth, weekOf } from "./posts";
import type { DispatchStatus } from "./schedule";

const TODAY = "2026-12-22";

describe("calendar address", () => {
  it("reads links from the dashboard", () => {
    expect(readCalendar("?month=2027-01&filter=attention", TODAY)).toEqual({ view: null, date: "2027-01-01", filter: "attention" });
    expect(readCalendar("?month=2026-12", TODAY).date).toBe(TODAY);
    expect(readCalendar("?view=week&date=2026-12-24", TODAY)).toEqual({ view: "week", date: "2026-12-24", filter: "all" });
  });
  it("ignores anything it does not know", () => {
    expect(readCalendar("?view=year&date=2026-02-30&filter=<b>&month=13", TODAY)).toEqual({ view: null, date: TODAY, filter: "all" });
  });
  it("round-trips", () => {
    const s = { view: "agenda", date: "2026-03-09", filter: "pending" } as const;
    expect(readCalendar(writeCalendar(s), TODAY)).toEqual(s);
  });
});

describe("moving between days", () => {
  it("keeps the day inside the target month", () => {
    expect([moveMonth("2027-01-31", 1), moveMonth("2026-12-15", 1), moveMonth("2027-01-05", -1)]).toEqual(["2027-02-28", "2027-01-15", "2026-12-05"]);
  });
  it("follows the arrow keys across month ends and ignores other keys", () => {
    expect(["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].map((k) => moveByKey(k, "2026-12-31")))
      .toEqual(["2026-12-30", "2027-01-01", "2026-12-24", "2027-01-07", "2026-12-28", "2027-01-03"]);
    expect(moveByKey("a", TODAY)).toBeNull();
  });
  it("labels weeks", () => {
    expect(weekLabel(weekOf("2026-12-22"))).toBe("Dec 21 – 27, 2026");
    expect(weekLabel(weekOf("2026-12-31"))).toBe("Dec 28 – Jan 3, 2027");
  });
  it("validates dates", () => {
    expect([isDate("2026-02-29"), isDate("2028-02-29"), isDate("x"), isDate(null), isMonth("2026-13"), isMonth("2026-12")]).toEqual([false, true, false, false, false, true]);
    expect(addDays("2026-12-31", 1)).toBe("2027-01-01");
  });
});

it("says why a publishing component is waiting", () => {
  const beat = (component: string, state: string) => ({ component, state, age_s: 1 });
  const st = { dispatch_enabled: true, config_problem: null, pauses: [], components: [beat("sweep", "idle:schema_not_at_head"), beat("worker", "running")] } as unknown as DispatchStatus;
  const h = dispatcherHealth(st);
  expect(h.state).toBe("degraded");
  expect(h.parts.find((p) => p.name === "sweep")).toMatchObject({ ok: false, reason: "schema_not_at_head" });
  expect(h.parts.find((p) => p.name === "worker")).toMatchObject({ ok: true, reason: null });
});
