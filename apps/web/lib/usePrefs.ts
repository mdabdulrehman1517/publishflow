"use client";

import { useSyncExternalStore } from "react";
import { applyNav, applyTheme, DARK_QUERY, PREFS_EVENT, readNav, readTheme, resolveTheme, syncFromStorage, type NavChoice, type ThemeChoice } from "./theme";

function subscribe(changed: () => void): () => void {
  const media = window.matchMedia(DARK_QUERY);
  const other = (e: StorageEvent) => { syncFromStorage(e.key, e.newValue, document.documentElement); changed(); };
  media.addEventListener("change", changed);
  window.addEventListener("storage", other);
  window.addEventListener(PREFS_EVENT, changed);
  return () => {
    media.removeEventListener("change", changed);
    window.removeEventListener("storage", other);
    window.removeEventListener(PREFS_EVENT, changed);
  };
}
const store = () => window.localStorage;
const announce = () => window.dispatchEvent(new Event(PREFS_EVENT));

/** The saved choices and what is on screen now. The server renders the defaults. */
export function usePrefs() {
  const theme = useSyncExternalStore(subscribe, () => readTheme(document.documentElement), () => "system" as ThemeChoice);
  const nav = useSyncExternalStore(subscribe, () => readNav(document.documentElement), () => "full" as NavChoice);
  const systemDark = useSyncExternalStore(subscribe, () => window.matchMedia(DARK_QUERY).matches, () => false);
  return {
    theme, nav, shown: resolveTheme(theme, systemDark),
    setTheme: (t: ThemeChoice) => { applyTheme(t, document.documentElement, store); announce(); },
    setNav: (n: NavChoice) => { applyNav(n, document.documentElement, store); announce(); },
  };
}
