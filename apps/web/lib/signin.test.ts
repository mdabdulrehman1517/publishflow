import { describe, expect, it } from "vitest";
import { facebookMessage } from "./signin";

describe("facebookMessage", () => {
  it("says nothing without a problem", () => {
    expect(facebookMessage("")).toBeNull();
    expect(facebookMessage("?facebook=linked")).toBeNull();
  });
  it("explains known codes and never echoes an unknown one", () => {
    expect(facebookMessage("?facebook=no_access")).toContain("invite link");
    expect(facebookMessage("?facebook=<b>x</b>")).toBe(facebookMessage("?facebook=failed"));
    expect(facebookMessage("?facebook=constructor")).toBe(facebookMessage("?facebook=failed"));
  });
});
