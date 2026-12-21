import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { applyNav, applyTheme, NAV_KEY, PREFS_SCRIPT, readNav, readTheme, resolveTheme, syncFromStorage, THEME_KEY } from "./theme";

function fakeRoot() {
  const a = new Map<string, string>();
  return { getAttribute: (k: string) => a.get(k) ?? null, setAttribute: (k: string, v: string) => void a.set(k, v), removeAttribute: (k: string) => void a.delete(k) };
}
function fakeStore(init: Record<string, string> = {}) {
  const m = new Map(Object.entries(init));
  return { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v), removeItem: (k: string) => void m.delete(k) };
}
const blocked = () => { throw new Error("SecurityError"); };
const runScript = (root: ReturnType<typeof fakeRoot>, storage: () => unknown) => {
  const scope = Object.defineProperty({ document: { documentElement: root } }, "localStorage", { get: storage });
  new Function("scope", `with (scope) { ${PREFS_SCRIPT} }`)(scope);
};

describe("theme persistence", () => {
  it("saves light and dark, and removes the saved value for system", () => {
    const root = fakeRoot(), store = fakeStore();
    applyTheme("dark", root, () => store);
    expect([readTheme(root), store.getItem(THEME_KEY)]).toEqual(["dark", "dark"]);
    applyTheme("light", root, () => store);
    expect([readTheme(root), store.getItem(THEME_KEY)]).toEqual(["light", "light"]);
    applyTheme("system", root, () => store);
    expect([readTheme(root), store.getItem(THEME_KEY), root.getAttribute("data-theme")]).toEqual(["system", null, null]);
  });
  it("still applies the choice when storage is blocked", () => {
    const root = fakeRoot();
    expect(() => applyTheme("dark", root, blocked)).not.toThrow();
    expect(() => applyNav("rail", root, blocked)).not.toThrow();
    expect([readTheme(root), readNav(root)]).toEqual(["dark", "rail"]);
  });
  it("keeps the sidebar width choice", () => {
    const root = fakeRoot(), store = fakeStore();
    applyNav("rail", root, () => store);
    expect([readNav(root), store.getItem(NAV_KEY)]).toEqual(["rail", "rail"]);
    applyNav("full", root, () => store);
    expect([readNav(root), store.getItem(NAV_KEY)]).toEqual(["full", null]);
  });
});

describe("system preference", () => {
  it("follows the device only while the choice is system", () => {
    expect([resolveTheme("system", true), resolveTheme("system", false)]).toEqual(["dark", "light"]);
    expect([resolveTheme("light", true), resolveTheme("dark", false)]).toEqual(["light", "dark"]);
  });
  it("follows a change made in another tab and ignores other keys and unknown values", () => {
    const root = fakeRoot();
    syncFromStorage(THEME_KEY, "dark", root);
    expect(readTheme(root)).toBe("dark");
    syncFromStorage("something-else", "light", root);
    expect(readTheme(root)).toBe("dark");
    syncFromStorage(THEME_KEY, "purple", root);
    expect(readTheme(root)).toBe("system");
  });
});

describe("script that runs before first paint", () => {
  it("applies saved choices", () => {
    const root = fakeRoot();
    runScript(root, () => fakeStore({ [THEME_KEY]: "dark", [NAV_KEY]: "rail" }));
    expect([readTheme(root), readNav(root)]).toEqual(["dark", "rail"]);
  });
  it("ignores unknown values and survives blocked storage", () => {
    const root = fakeRoot();
    runScript(root, () => fakeStore({ [THEME_KEY]: "<b>", [NAV_KEY]: "wide" }));
    expect([readTheme(root), readNav(root)]).toEqual(["system", "full"]);
    expect(() => runScript(root, blocked)).not.toThrow();
  });
});

// The palette itself: every text and control pair stays readable in both themes.
describe("token contrast", () => {
  const css = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");
  const pair = (name: string): [string, string] => {
    const m = css.match(new RegExp(`--color-${name}: (?:light-dark\\((#\\w{6}), (#\\w{6})\\)|(#\\w{6}));`));
    if (!m) throw new Error(`no token ${name}`);
    return m[3] ? [m[3], m[3]] : [m[1], m[2]];
  };
  const lum = (hex: string) => {
    const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const ratio = (a: string, b: string) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
  const layers = ["shell", "sunken", "surface", "raised"];
  const tones = ["neutral", "info", "ok", "warn", "bad"];
  const text: [string, string][] = [
    ...["ink", "muted", "subtle", "brand-ink"].flatMap((t) => layers.map((l): [string, string] => [t, l])),
    ...["ink", "muted"].flatMap((t) => ["hover", "selected"].map((l): [string, string] => [t, l])),
    ...tones.map((t): [string, string] => [`${t}-ink`, `${t}-soft`]),
    ["on-brand", "brand"], ["on-brand", "brand-hover"], ["on-brand", "bad-solid"],
  ];
  it.each(text)("%s on %s is at least 4.5:1", (a, b) => {
    for (const i of [0, 1]) expect(ratio(pair(a)[i], pair(b)[i])).toBeGreaterThanOrEqual(4.5);
  });
  const marks: [string, string][] = [["field", "surface"], ["field", "raised"], ["focus", "surface"], ["focus", "shell"], ...tones.map((t): [string, string] => [`${t}-dot`, "surface"])];
  it.each(marks)("%s against %s is at least 3:1", (a, b) => {
    for (const i of [0, 1]) expect(ratio(pair(a)[i], pair(b)[i])).toBeGreaterThanOrEqual(3);
  });
});
