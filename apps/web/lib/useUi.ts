"use client";

import { useEffect, useRef, useSyncExternalStore, type RefObject } from "react";

/** Follows a media query. Used only by pages that render after the session has loaded, so never on the server. */
export function useMedia(query: string): boolean {
  return useSyncExternalStore((changed) => {
    const m = window.matchMedia(query);
    m.addEventListener("change", changed);
    return () => m.removeEventListener("change", changed);
  }, () => window.matchMedia(query).matches, () => false);
}

/** Closes a menu or popover on a press outside it or on Escape. */
export function useDismiss(open: boolean, box: RefObject<HTMLElement | null>, close: (byKey: boolean) => void): void {
  const latest = useRef(close);
  useEffect(() => { latest.current = close; });
  useEffect(() => {
    if (!open) return;
    const away = (e: PointerEvent) => { if (!box.current?.contains(e.target as Node)) latest.current(false); };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") { e.preventDefault(); latest.current(true); } };
    document.addEventListener("pointerdown", away);
    document.addEventListener("keydown", key);
    return () => { document.removeEventListener("pointerdown", away); document.removeEventListener("keydown", key); };
  }, [open, box]);
}
