"use client";

// Replaces the root layout when that itself fails, so it brings its own document, styles and theme.

import { useEffect } from "react";
import { NAV_KEY, syncFromStorage, THEME_KEY } from "@/lib/theme";
import ErrorPage from "./error";
import "./globals.css";

export default function GlobalError(props: { error: unknown; retry: () => void }) {
  useEffect(() => {
    try {
      for (const k of [THEME_KEY, NAV_KEY]) syncFromStorage(k, localStorage.getItem(k), document.documentElement);
    } catch { /* storage is blocked: follow the system */ }
  }, []);
  return (
    <html lang="en" suppressHydrationWarning>
      <head><title>Something went wrong · PublishFlow</title></head>
      <body><ErrorPage {...props} /></body>
    </html>
  );
}
