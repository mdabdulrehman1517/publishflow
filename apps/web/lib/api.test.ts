import { describe, expect, it } from "vitest";
import { ApiError, buildHeaders, parseError } from "./api";

describe("buildHeaders", () => {
  it("adds CSRF and idempotency headers only to mutations", () => {
    expect(buildHeaders("GET", "tok", "k")).toEqual({ Accept: "application/json" });
    expect(buildHeaders("POST", "tok", "k")).toMatchObject({ "X-CSRF-Token": "tok", "Idempotency-Key": "k" });
    expect(buildHeaders("PATCH", null)).not.toHaveProperty("X-CSRF-Token");
  });
});

describe("parseError", () => {
  it("maps the API error envelope", async () => {
    const body = { error: { code: "revision_conflict", message: "stale", fields: [], request_id: "r1", details: { current_revision: 5 } } };
    const e = await parseError(new Response(JSON.stringify(body), { status: 409 }));
    expect(e).toBeInstanceOf(ApiError);
    expect([e.status, e.code, e.requestId, e.details?.current_revision]).toEqual([409, "revision_conflict", "r1", 5]);
  });
  it("survives a non-JSON failure", async () => {
    const e = await parseError(new Response("boom", { status: 502 }));
    expect(e.code).toBe("unknown");
  });
});
