import { describe, expect, it } from "vitest";
import { ambiguousOffsets, describeWhen, inZone, nextMonth, pendingCommit, reasonText, runBounded, stageText, TONE_CLASS, toCsv, toneClass, whenIn } from "./schedule";

describe("schedule helpers", () => {
  it("rebuilds a CSV that keeps commas, quotes, line breaks and emoji", () => {
    const csv = toCsv([{ external_id: "a-1", format: "IMAGE", asset_names: "x.jpg", caption: 'Hi, "you"\nline ☕',
      hashtags: "#a", local_date: "2027-01-01", local_time: "09:00", timezone: "UTC", utc_offset: "" }]);
    expect(csv.split("\r\n")[0]).toBe("external_id,format,asset_names,caption,hashtags,local_date,local_time,timezone,utc_offset");
    expect(csv).toContain('"Hi, ""you""\nline ☕"');
  });

  it("finds next month in the client's zone, across the year end", () => {
    const at = new Date("2026-12-31T19:00:00Z"); // already 1 January in Kolkata
    expect(nextMonth(at, "UTC")).toBe("2027-01");
    expect(nextMonth(at, "Asia/Kolkata")).toBe("2027-02");
  });

  it("never runs more than the limit at once and keeps result order", async () => {
    let inFlight = 0, peak = 0;
    const out = await runBounded([5, 1, 4, 2, 3], 2, async (n) => {
      inFlight++; peak = Math.max(peak, inFlight);
      await new Promise((r) => setTimeout(r, n));
      inFlight--;
      return n * 10;
    });
    expect(peak).toBe(2);
    expect(out).toEqual([50, 10, 40, 20, 30]);
  });

  it("keeps the commit key per client until cleared", () => {
    const m = new Map<string, string>();
    const store = { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v), removeItem: (k: string) => void m.delete(k) };
    pendingCommit.set(store, "c1", { key: "k", previewId: "p", contentHash: "h", startedAt: "t" });
    expect(pendingCommit.get(store, "c1")?.key).toBe("k");
    expect(pendingCommit.get(store, "c2")).toBeNull();
    pendingCommit.clear(store, "c1");
    expect(pendingCommit.get(store, "c1")).toBeNull();
  });

  it("describes a time and reads ambiguous offsets", () => {
    expect(describeWhen({ local_date: "2027-01-01", local_time: "00:15", timezone: "Asia/Kolkata", utc_offset: "+05:30", utc: "2026-12-31T18:45:00Z" }))
      .toBe("2027-01-01 00:15 Asia/Kolkata (UTC+05:30) = 2026-12-31 18:45Z");
    expect(ambiguousOffsets({ code: "ambiguous_local_time", field: "utc_offset", message: "", fix: "", severity: "error", options: ["+01:00", "+00:00"] }))
      .toEqual(["+01:00", "+00:00"]);
  });

  it("has exactly one success tone, reserved for SIMULATED publications", () => {
    expect(Object.keys(TONE_CLASS).sort()).toEqual(["error", "info", "neutral", "success", "warn"]);
    for (const [tone, c] of Object.entries(TONE_CLASS)) if (tone !== "success") expect(c).not.toMatch(/green|emerald|teal/);
    expect(toneClass("success")).toBe(TONE_CLASS.success);
    expect(toneClass("bogus")).toBe(TONE_CLASS.neutral);
  });

  it("explains publish reasons and stages, and leaves unknown codes as the code itself", () => {
    expect(reasonText("quota_exhausted")).toMatch(/quota/);
    expect(stageText("sending")).toBe("publish request in flight");
    expect(stageText("brand_new_stage")).toBe("brand_new_stage");
    expect(stageText(null)).toBeNull();
  });

  it("shows instants in the chosen zone and explains reason codes", () => {
    expect(inZone("2027-01-05T09:00:00Z", "Asia/Kolkata")).toBe("2027-01-05 14:30:00");
    expect(inZone("2027-07-01T12:00:00Z", "Europe/London")).toBe("2027-07-01 13:00:00");
    expect(inZone(null, "UTC")).toBe("—");
    expect(whenIn("2027-01-05T19:00:00Z", "Asia/Kolkata")).toMatch(/^Wed, Jan 6, 12:30\sAM$/);
    expect([whenIn(null, "UTC"), whenIn("not a date", "UTC")]).toEqual(["—", "—"]);
    expect(reasonText("paused_client")).toBe("Dispatch is paused for this client");
    expect(reasonText("some_new_code")).toBe("some_new_code");
    expect(reasonText(null)).toBeNull();
  });
});
