"use client";

// Small shared pieces: icons, status pill, post thumbnail, empty state, alert.

import { useState } from "react";
import type { Draft } from "@/lib/api";
import { FORMAT_LABELS } from "@/lib/media";
import { statusInfo } from "@/lib/posts";
import { toneClass } from "@/lib/schedule";

const PATHS = {
  home: "M3 10.5 12 3l9 7.5M5 9v11h5v-6h4v6h5V9",
  calendar: "M4 6h16v14H4zM4 10h16M8 3v4M16 3v4",
  posts: "M5 4h14v16H5zM8 8h8M8 12h8M8 16h5",
  upload: "M12 16V4M7 9l5-5 5 5M4 16v4h16v-4",
  download: "M12 4v12M7 11l5 5 5-5M4 20h16",
  link: "M10 14a4 4 0 0 0 5.7 0l3-3A4 4 0 0 0 13 5.3l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3A4 4 0 0 0 11 18.7l1-1",
  plus: "M12 5v14M5 12h14",
  users: "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7M2.500 20a6.500 6.500 0 0 1 13 0M16 4.300a3.500 3.500 0 0 1 0 6.400M18 14.200a6.500 6.500 0 0 1 3.500 5.800",
  left: "m15 5-7 7 7 7",
  right: "m9 5 7 7-7 7",
  close: "M6 6l12 12M18 6 6 18",
  image: "M4 5h16v14H4zM4 16l5-5 4 4 2-2 5 4M15.5 9h.01",
  video: "M4 5h16v14H4zM10 9l5 3-5 3z",
  layers: "M8 8h12v12H8zM4 16V4h12",
  text: "M5 6h14M5 11h14M5 16h9",
  check: "m5 12 5 5L20 7",
  alert: "M12 4 2.5 20h19zM12 10v4M12 17h.01",
  clock: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18M12 7v5l3 2",
  shield: "M12 3 5 6v5c0 5 3 8 7 10 4-2 7-5 7-10V6z",
  signout: "M10 4H5v16h5M14 8l4 4-4 4M18 12H9",
  heart: "M12 20S4 15 4 9a4 4 0 0 1 8-1 4 4 0 0 1 8 1c0 6-8 11-8 11",
  comment: "M4 5h16v11H9l-5 4z",
  send: "M21 3 10 14M21 3l-7 18-4-7-7-4z",
  bookmark: "M6 4h12v16l-6-4-6 4z",
} as const;
export type IconName = keyof typeof PATHS;

export function Icon({ name, className = "h-4 w-4" }: { name: IconName; className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round"
      aria-hidden="true" className={`flex-none ${className}`}><path d={PATHS[name]} /></svg>
  );
}

export function Logo({ className = "h-8 w-8" }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" aria-hidden="true" className={`flex-none ${className}`}>
      <rect width="32" height="32" rx="9" fill="var(--color-brand-600)" />
      <path d="M8 21.5c4.5 0 4.5-11 9-11 3 0 3.6 3 6.500 3" fill="none" stroke="#fff" strokeWidth="2.6" strokeLinecap="round" />
      <circle cx="23" cy="21.500" r="2.300" fill="#fff" />
    </svg>
  );
}

export function StatusPill({ status }: { status: string }) {
  const s = statusInfo(status);
  return <span className={`pill ${toneClass(s.tone)}`} data-status={status}>{s.label}</span>;
}

export const formatIcon = (d: Pick<Draft, "format" | "media">): IconName =>
  d.format === "REEL" || d.media[0]?.kind === "VIDEO" ? "video" : d.format === "CAROUSEL" ? "layers" : d.media.length ? "image" : "text";

export const formatLabel = (d: Pick<Draft, "format" | "media">): string =>
  d.format ? `${FORMAT_LABELS[d.format]}${d.media.length > 1 ? ` (${d.media.length} items)` : ""}` : "Caption only";

/** First media item as a small square. Videos show an icon (never downloaded for a list); an image that
 *  cannot be loaded falls back to the format icon. Size and rounding come from the caller. */
export function PostThumb({ clientId, post, className = "h-10 w-10 rounded-lg" }: {
  clientId: string; post: Pick<Draft, "format" | "media">; className?: string;
}) {
  const m = post.media[0];
  const [failed, setFailed] = useState<string | null>(null);
  const image = m && m.kind === "IMAGE" && m.status === "READY" && failed !== m.asset_id;
  return (
    <span className={`relative flex flex-none items-center justify-center overflow-hidden ${m?.kind === "VIDEO" ? "bg-zinc-800 text-white" : "bg-zinc-100 text-zinc-500"} ${className}`}>
      {image
        ? <img src={`/api/clients/${clientId}/assets/${m.asset_id}/preview`} alt="" loading="lazy" decoding="async"
            onError={() => setFailed(m.asset_id)} className="h-full w-full object-cover" />
        : <Icon name={formatIcon(post)} className="h-1/2 max-h-5 w-1/2 max-w-5" />}
    </span>
  );
}

export function EmptyState({ icon, title, children, action, testId }: {
  icon: IconName; title: string; children?: React.ReactNode; action?: React.ReactNode; testId?: string;
}) {
  return (
    <div className="flex flex-col items-center px-6 py-10 text-center" data-testid={testId}>
      <span className="flex h-10 w-10 items-center justify-center rounded-full bg-brand-50 text-brand-600"><Icon name={icon} className="h-5 w-5" /></span>
      <p className="mt-3 text-sm font-semibold">{title}</p>
      {children && <p className="mt-1 max-w-sm text-sm text-zinc-500">{children}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

const ALERT = {
  error: "border-red-200 bg-red-50 text-red-800", warn: "border-amber-200 bg-amber-50 text-amber-900",
  ok: "border-teal-200 bg-teal-50 text-teal-900", info: "border-sky-200 bg-sky-50 text-sky-900",
} as const;
export function Alert({ tone, children, testId, className = "" }: {
  tone: keyof typeof ALERT; children: React.ReactNode; testId?: string; className?: string;
}) {
  return (
    <div role={tone === "error" || tone === "warn" ? "alert" : "status"} data-testid={testId}
      className={`rounded-lg border px-3 py-2 text-sm ${ALERT[tone]} ${className}`}>{children}</div>
  );
}
