// Per-browser interface preferences: theme and sidebar width. The preference is an attribute on <html>;
// "system" is the absence of one, so CSS (color-scheme: light dark) follows the computer by itself.

export type ThemeChoice = "system" | "light" | "dark";
export type NavChoice = "full" | "rail";
export const THEME_KEY = "pf-theme";
export const NAV_KEY = "pf-nav";
export const PREFS_EVENT = "publishflow:prefs";
export const DARK_QUERY = "(prefers-color-scheme: dark)";

type KV = Pick<Storage, "getItem" | "setItem" | "removeItem">;
type Root = Pick<HTMLElement, "getAttribute" | "setAttribute" | "removeAttribute">;

/** Runs in <head> before first paint. Constant text, so a future CSP can allow it by hash. */
export const PREFS_SCRIPT = `(function(){try{var d=document.documentElement,s=localStorage,t=s.getItem("${THEME_KEY}");if(t==="light"||t==="dark")d.setAttribute("data-theme",t);if(s.getItem("${NAV_KEY}")==="rail")d.setAttribute("data-nav","rail")}catch(e){}})()`;

// The attribute is the source of truth while the page is open: a choice still works when storage is blocked.
export function readTheme(root: Root): ThemeChoice {
  const t = root.getAttribute("data-theme");
  return t === "light" || t === "dark" ? t : "system";
}
export const readNav = (root: Root): NavChoice => (root.getAttribute("data-nav") === "rail" ? "rail" : "full");

function save(store: () => KV, key: string, value: string | null): void {
  try {
    if (value === null) store().removeItem(key); else store().setItem(key, value);
  } catch { /* private mode or blocked storage: the choice lasts until the page is closed */ }
}
export function applyTheme(choice: ThemeChoice, root: Root, store: () => KV): void {
  if (choice === "system") root.removeAttribute("data-theme"); else root.setAttribute("data-theme", choice);
  save(store, THEME_KEY, choice === "system" ? null : choice);
}
export function applyNav(choice: NavChoice, root: Root, store: () => KV): void {
  if (choice === "rail") root.setAttribute("data-nav", "rail"); else root.removeAttribute("data-nav");
  save(store, NAV_KEY, choice === "rail" ? "rail" : null);
}
export const resolveTheme = (choice: ThemeChoice, systemDark: boolean): "light" | "dark" =>
  choice === "system" ? (systemDark ? "dark" : "light") : choice;

/** Another tab changed a preference: bring this tab's attribute in line. */
export function syncFromStorage(key: string | null, value: string | null, root: Root): void {
  if (key === THEME_KEY) {
    if (value === "light" || value === "dark") root.setAttribute("data-theme", value); else root.removeAttribute("data-theme");
  }
  if (key === NAV_KEY) { if (value === "rail") root.setAttribute("data-nav", "rail"); else root.removeAttribute("data-nav"); }
}
