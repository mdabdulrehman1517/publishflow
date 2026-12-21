import { describe, expect, it } from "vitest";
import { activeNav, keepsPageOnClientChange, NAV, pageTitle } from "./nav";

describe("navigation", () => {
  it("keeps every route that existed before the redesign", () => {
    const hrefs = NAV.flatMap((g) => g.items.map((n) => n.href));
    for (const h of ["/dashboard", "/calendar", "/drafts", "/schedule", "/imports", "/settings/instagram", "/settings/team"]) expect(hrefs).toContain(h);
    expect(new Set(hrefs).size).toBe(hrefs.length);
  });
  it("marks one item active, including for pages below it", () => {
    expect(activeNav("/calendar")?.testId).toBe("nav-calendar");
    expect(activeNav("/drafts/abc")?.testId).toBe("nav-drafts");
    expect(activeNav("/draftsman")).toBeUndefined();
  });
  it("titles pages", () => {
    expect([pageTitle("/drafts"), pageTitle("/drafts/abc"), pageTitle("/nowhere")]).toEqual(["Posts and drafts", "Edit post", "PublishFlow"]);
  });
  it("never keeps another client's post open after a switch", () => {
    expect(keepsPageOnClientChange("/drafts/abc")).toBe(false);
    expect(keepsPageOnClientChange("/calendar")).toBe(true);
  });
});
