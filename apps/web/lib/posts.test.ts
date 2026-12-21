import { describe, expect, it } from "vitest";
import type { Draft } from "./api";
import { dispatcherHealth, fetchMonth, groupByDay, groupCounts, monthGrid, shiftMonth, statusInfo, timeLabel, todayIn, type ScheduleList } from "./posts";
import type { DispatchStatus } from "./schedule";

const post = (id: string, utc: string, date: string, time: string) =>
  ({ id, status: "PENDING", schedule: { utc, display: { local_date: date, local_time: time } } }) as unknown as Draft;

describe("status", () => {
  it("never shows an unknown outcome or an unknown code as a success", () => {
    for (const s of ["UNKNOWN_PUBLISH", "PUBLISHING", "SOMETHING_NEW"]) expect(statusInfo(s).tone).not.toBe("success");
    expect(statusInfo("UNKNOWN_PUBLISH").group).toBe("attention");
    expect(statusInfo("SOMETHING_NEW").group).toBe("attention");
  });
  it("splits the scheduled total into pending, published and attention", () => {
    const g = groupCounts({ PENDING: 5, AWAITING_APPROVAL: 1, PUBLISHED: 2, MISSED: 1, UNKNOWN_PUBLISH: 1, CANCELLED: 4 });
    expect(g).toMatchObject({ scheduled: 10, pending: 6, published: 2, attention: 2, cancelled: 4 });
  });
});

describe("calendar", () => {
  it("builds Monday-first weeks", () => {
    const g = monthGrid("2027-01");                       // 1 January 2027 is a Friday
    expect(g[0][0]).toBe("2026-12-28");
    expect(g[0][4]).toBe("2027-01-01");
    expect(g.at(-1)![6]).toBe("2027-01-31");
    expect(monthGrid("2027-02")).toHaveLength(4);         // starts on a Monday, 28 days
  });
  it("crosses years", () => {
    expect(shiftMonth("2026-12", 1)).toBe("2027-01");
    expect(shiftMonth("2027-01", -1)).toBe("2026-12");
  });
  it("groups by the server's display date, not the UTC date", () => {
    const g = groupByDay([post("b", "2027-01-02T03:30:00Z", "2027-01-01", "22:30"), post("a", "2027-01-01T14:00:00Z", "2027-01-01", "09:00")]);
    expect([...g.keys()]).toEqual(["2027-01-01"]);
    expect(g.get("2027-01-01")!.map((d) => d.id)).toEqual(["a", "b"]);
  });
  it("finds today in the zone", () => {
    expect(todayIn("America/New_York", new Date("2027-01-01T03:00:00Z"))).toBe("2026-12-31");
  });
  it("formats wall times", () => {
    expect([timeLabel("00:05"), timeLabel("12:00"), timeLabel("18:30")]).toEqual(["12:05 AM", "12:00 PM", "6:30 PM"]);
  });
});

describe("fetchMonth", () => {
  it("loads every page", async () => {
    const all = Array.from({ length: 230 }, (_, i) => post(`p${i}`, "2027-01-01T00:00:00Z", "2027-01-01", "00:00"));
    const offsets: number[] = [];
    const get = async <T,>(path: string) => {
      const offset = Number(new URLSearchParams(path.split("?")[1]).get("offset"));
      offsets.push(offset);
      return { items: all.slice(offset, offset + 100), total: all.length, counts: {} } as unknown as T;
    };
    const r: ScheduleList = await fetchMonth("c", "2027-01", "UTC", get);
    expect(r.items).toHaveLength(230);
    expect(offsets).toEqual([0, 100, 200]);
  });
});

describe("dispatcherHealth", () => {
  const status = (over: Partial<DispatchStatus>) => ({
    dispatch_enabled: true, config_problem: null, pauses: [],
    components: ["sweep", "relay", "worker", "watchdog"].map((component) => ({ component, state: "running", age_s: 3 })), ...over,
  }) as unknown as DispatchStatus;
  it("uses the freshest heartbeat and reports trouble", () => {
    const base = status({});
    expect(dispatcherHealth({ ...base, components: [{ component: "sweep", state: "running", age_s: 9000 }, ...base.components] }).state).toBe("running");
    expect(dispatcherHealth(status({ config_problem: "broker_not_configured" })).state).toBe("running");
    expect(dispatcherHealth(status({ config_problem: "live_flag" })).state).toBe("off");
    expect(dispatcherHealth({ ...base, components: base.components.map((c) => ({ ...c, state: "idle:broker_not_configured" })) }).state).toBe("degraded");
    expect(dispatcherHealth(status({ components: [] })).state).toBe("degraded");
    expect(dispatcherHealth(status({ dispatch_enabled: false })).state).toBe("off");
    expect(dispatcherHealth(status({ pauses: [{ scope: "CLIENT", since: "", account: null }] })).state).toBe("paused");
  });
});
