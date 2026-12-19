import { describe, expect, it } from "vitest";
import caps from "./fixtures/media-capabilities.json";
import {
  declaredType, move, phaseFromUpload, phaseLabel, precheck, putTarget, StaleGuard, type Capabilities,
} from "./media";

const C = caps as unknown as Capabilities;

describe("precheck agrees with the server's published limits (server-generated fixture)", () => {
  it("accepts exactly the maximum and refuses one byte more", () => {
    const img = C.max_bytes.IMAGE;
    const vid = C.max_bytes.VIDEO;
    expect(precheck(C, { size: img, type: "image/jpeg" }, "FEED_IMAGE")).toBeNull();
    expect(precheck(C, { size: img + 1, type: "image/jpeg" }, "FEED_IMAGE")?.code).toBe("too_large");
    expect(precheck(C, { size: vid, type: "video/mp4" }, "REEL")).toBeNull();
    expect(precheck(C, { size: vid + 1, type: "video/mp4" }, "REEL")?.code).toBe("too_large");
  });
  it("mirrors the server's type, empty and purpose rules", () => {
    expect(precheck(C, { size: 0, type: "image/png" }, "CAROUSEL")?.code).toBe("empty_file");
    expect(precheck(C, { size: 10, type: "image/gif" }, "CAROUSEL")?.code).toBe("unsupported_type");
    expect(precheck(C, { size: 10, type: "image/jpeg" }, "REEL")?.code).toBe("kind_not_allowed");
    expect(precheck(C, { size: 10, type: "video/mp4" }, "FEED_IMAGE")?.code).toBe("kind_not_allowed");
    expect(precheck(C, { size: 10, type: "image/png" }, "FEED_IMAGE")).toBeNull();  // PNG is converted server-side
    expect(C.formats.CAROUSEL.max_items).toBe(10);
  });
  it("declares the browser's type and never trusts a name over it", () => {
    expect(declaredType("photo.jpg", "image/png")).toBe("image/png");
    expect(declaredType("clip.MOV", "")).toBe("video/quicktime");
    expect(declaredType("x.exe", "")).toBe("application/octet-stream");
  });
});

describe("progress is not verification", () => {
  it("never shows 100% or 'Verified' for a finished transfer", () => {
    expect(phaseLabel("uploading", 100)).toBe("Uploading 99%");
    expect(phaseLabel("finishing", 100)).not.toMatch(/verified/i);
    expect(phaseFromUpload({ status: "RECEIVED" })).toBe("verifying");
    expect(phaseFromUpload({ status: "VERIFYING" })).toBe("verifying");
    expect(phaseFromUpload({ status: "READY" })).toBe("ready");
  });
});

describe("reorder", () => {
  it("moves within bounds only", () => {
    expect(move(["a", "b", "c"], 2, -1)).toEqual(["a", "c", "b"]);
    expect(move(["a", "b", "c"], 0, -1)).toEqual(["a", "b", "c"]);
    expect(move(["a", "b", "c"], 2, 1)).toEqual(["a", "b", "c"]);
  });
});

describe("StaleGuard discards late responses", () => {
  it("after a client switch", () => {
    const g = new StaleGuard();
    g.bind({ clientId: "acme", draftId: "d1", revision: 1 });
    const t = g.ticket();
    g.reset();  // user switched to Birch
    g.bind({ clientId: "birch", draftId: "d9", revision: 1 });
    expect(g.isCurrent(t)).toBe(false);
    expect(g.sameScope(t)).toBe(false);
  });
  it("after a newer revision of the same draft, while keeping the draft scope", () => {
    const g = new StaleGuard();
    g.bind({ clientId: "acme", draftId: "d1", revision: 1 });
    const t = g.ticket();
    g.bind({ clientId: "acme", draftId: "d1", revision: 2 });
    expect(g.isCurrent(t)).toBe(false);
    expect(g.sameScope(t)).toBe(true);
    const t2 = g.ticket();
    g.bind({ clientId: "acme", draftId: "d1", revision: 2 });
    expect(g.isCurrent(t2)).toBe(true);
  });
});

describe("putTarget", () => {
  it("uses local capability URLs same-origin and leaves storage URLs alone", () => {
    expect(putTarget("http://localhost:3000/api/media/uploads/u1/content?exp=1&sig=x")).toBe("/api/media/uploads/u1/content?exp=1&sig=x");
    const r2 = "https://acct.r2.cloudflarestorage.com/b/staging/k?X-Amz-Signature=x";
    expect(putTarget(r2)).toBe(r2);
  });
});
