import { describe, expect, it } from "vitest";
import { callbackBanner, expiryText, reasonMessage, STATE_LABELS } from "./instagram";

describe("callbackBanner", () => {
  it("maps known codes to fixed copy", () => {
    expect(callbackBanner("choose", null)?.tone).toBe("info");
    expect(callbackBanner("cancelled", null)?.text).toMatch(/cancelled/);
    expect(callbackBanner("error", "replayed")?.text).toMatch(/already used/);
    expect(callbackBanner("error", "missing_permissions")?.text).toMatch(/permissions/);
  });
  it("never reflects unknown or hostile URL text", () => {
    const hostile = "<script>alert(1)</script>";
    expect(callbackBanner("error", hostile)?.text).not.toContain("script");
    expect(callbackBanner("error", "constructor")?.text).toMatch(/did not complete/);
    expect(callbackBanner(hostile, null)).toBeNull();
    expect(callbackBanner(null, "replayed")).toBeNull();
    expect(reasonMessage("__proto__")).toMatch(/did not complete/);
  });
});

describe("labels", () => {
  it("covers every connection state", () => {
    expect(Object.values(STATE_LABELS)).toEqual(
      ["Not set up", "Not connected", "Connected", "Temporarily unavailable", "Reconnect required"]);
  });
  it("never invents an expiry", () => {
    expect(expiryText(null, false)).toMatch(/unknown/);
    expect(expiryText("2030-01-01T00:00:00Z", false)).toMatch(/unknown/);
  });
});
