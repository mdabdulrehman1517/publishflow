"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorText } from "./api";

const REFRESH_MS = 20_000;
export type Load<T> = { data: T | null; error: string | null; reload: () => void };

/** One section's data. Loads on mount and when `path` changes, then quietly every REFRESH_MS while the tab is
 *  visible. A late answer for an older path is dropped; a failed refresh keeps the last good data and reports
 *  the error next to it. */
export function useRead<T>(path: string | null): Load<T> {
  const [state, setState] = useState<{ data: T | null; error: string | null }>({ data: null, error: null });
  const seq = useRef(0);
  const load = useCallback(async () => {
    if (!path) return;
    const mine = ++seq.current;
    try {
      const data = await api<T>(path);
      if (mine === seq.current) setState({ data, error: null });
    } catch (e) {
      if (mine === seq.current) setState((s) => ({ data: s.data, error: errorText(e, "The server could not be reached.") }));
    }
  }, [path]);
  useEffect(() => {
    setState({ data: null, error: null });
    void load();
    const t = setInterval(() => { if (document.visibilityState === "visible") void load(); }, REFRESH_MS);
    return () => { seq.current++; clearInterval(t); };
  }, [load]);
  return { ...state, reload: () => void load() };
}
