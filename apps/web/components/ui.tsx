"use client";

// Shared pieces of the design system (docs/ui-ux/design-system.md): icons, marks, status, thumbnails, messages, dialogs.

import { useEffect, useRef, useState } from "react";
import type { Draft } from "@/lib/api";
import { FORMAT_LABELS } from "@/lib/media";
import { statusInfo } from "@/lib/posts";
import { DOT_CLASS, toneClass, type DispatchTone } from "@/lib/schedule";

const PATHS = {
  home: "M4 10.5 12 4l8 6.500V20h-5.500v-5.500h-5V20H4z",
  calendar: "M5 5.500h14a1 1 0 0 1 1 1V19a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6.500a1 1 0 0 1 1-1M4 10h16M8 3.500v4M16 3.500v4",
  posts: "M6 4h12a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1M8.500 8.500h7M8.500 12h7M8.500 15.500h4",
  upload: "M12 15.500V4.500M7.500 9 12 4.500 16.500 9M4.500 15.500V19a1 1 0 0 0 1 1h13a1 1 0 0 0 1-1v-3.500",
  download: "M12 4.500v11M7.500 11l4.500 4.500 4.500-4.500M4.500 19.500h15",
  link: "M10 14a4 4 0 0 0 5.700 0l3-3A4 4 0 0 0 13 5.300l-1 1M14 10a4 4 0 0 0-5.700 0l-3 3A4 4 0 0 0 11 18.700l1-1",
  plus: "M12 5.500v13M5.500 12h13",
  users: "M9 11a3.500 3.500 0 1 0 0-7 3.500 3.500 0 0 0 0 7M2.500 20a6.500 6.500 0 0 1 13 0M16 4.300a3.500 3.500 0 0 1 0 6.400M18 14.200a6.500 6.500 0 0 1 3.500 5.800",
  left: "m14.500 6-6 6 6 6",
  right: "m9.500 6 6 6-6 6",
  up: "m6 14.500 6-6 6 6",
  down: "m6 9.500 6 6 6-6",
  close: "M6.500 6.500l11 11M17.500 6.500l-11 11",
  image: "M5 5h14a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1M4.500 16.500l5-5 4 4 2-2 4 3.500M15.500 9h.01",
  video: "M5 5h14a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1M10 9l5 3-5 3z",
  layers: "M8.500 8.500h11v11h-11zM4.500 15.500v-11h11",
  text: "M5 6.500h14M5 11.500h14M5 16.500h9",
  check: "m5.500 12.500 4.500 4.500 8.500-9.500",
  alert: "M12 4.500l-9 15h18zM12 10.500v4M12 17h.01",
  info: "M12 3.500a8.500 8.500 0 1 0 0 17 8.500 8.500 0 0 0 0-17M12 11v5M12 8h.01",
  clock: "M12 3.500a8.500 8.500 0 1 0 0 17 8.500 8.500 0 0 0 0-17M12 7.500V12l3 2",
  shield: "M12 3.500L5.500 6v5c0 4.700 2.800 7.500 6.500 9.500 3.700-2 6.500-4.800 6.500-9.500V6z",
  signout: "M10 4.500H5.500v15H10M14.500 8.500L18 12l-3.500 3.500M18 12H9.500",
  heart: "M12 19.500S4 15 4 9.200a4 4 0 0 1 8-1 4 4 0 0 1 8 1c0 5.800-8 10.300-8 10.300",
  comment: "M12 4.500a7.500 7.500 0 1 0 3.800 14l3.700 1-1-3.600A7.500 7.500 0 0 0 12 4.500",
  send: "M20.500 3.500l-10 10M20.500 3.500l-6.500 17-3.500-7-7-3.500z",
  bookmark: "M6.500 4.500h11v15l-5.500-4-5.500 4z",
  menu: "M4.500 7h15M4.500 12h15M4.500 17h15",
  sidebar: "M5 5h14a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1M9.500 5v14",
  sun: "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8M12 2.500v2M12 19.500v2M2.500 12h2M19.500 12h2M5.300 5.300l1.400 1.400M17.300 17.300l1.400 1.400M5.300 18.700l1.400-1.400M17.300 6.700l1.400-1.400",
  moon: "M20 14.500A8.500 8.500 0 0 1 9.500 4 8.500 8.500 0 1 0 20 14.500",
  monitor: "M4 5h16v11H4zM9 20h6M12 16v4",
  eye: "M2.500 12S6 5.500 12 5.500 21.500 12 21.500 12 18 18.500 12 18.500 2.500 12 2.500 12M12 9.500a2.500 2.500 0 1 0 0 5 2.500 2.500 0 0 0 0-5",
  eyeoff: "M4 4l16 16M9.900 5.700a9 9 0 0 1 2.100-.2c6 0 9.500 6.500 9.500 6.500a17 17 0 0 1-3 3.700M6.500 7.500a16 16 0 0 0-4 4.500S6 18.500 12 18.500c1.600 0 3-.4 4.200-1",
  settings: "M4.500 7.500h8M16.500 7.500h3M4.500 16.500h3M11.500 16.500h8M14.500 5.500a2 2 0 1 0 0 4 2 2 0 0 0 0-4M9.500 14.500a2 2 0 1 0 0 4 2 2 0 0 0 0-4",
  grid: "M5 5h5.500v5.500H5zM13.500 5H19v5.500h-5.500zM5 13.500h5.500V19H5zM13.500 13.500H19V19h-5.500z",
  list: "M9 6.500h11M9 12h11M9 17.500h11M4.500 6.500h.01M4.500 12h.01M4.500 17.500h.01",
  search: "M10.500 4.500a6 6 0 1 0 0 12 6 6 0 0 0 0-12M15 15l4.500 4.500",
  copy: "M8.500 8.500h11v11h-11zM4.500 15.500v-11h11",
  music: "M9 17.500V6l10-2v11.500M9 17.500a2.500 2.500 0 1 1-5 0 2.500 2.500 0 0 1 5 0M19 15.500a2.500 2.500 0 1 1-5 0 2.500 2.500 0 0 1 5 0",
  trash: "M5 7h14M10 7V4.500h4V7M7 7l.7 12.500h8.600L17 7",
  play: "M8 5.500L18.500 12 8 18.500z",
  pause: "M8.500 6v12M15.500 6v12",
} as const;
export type IconName = keyof typeof PATHS;

export function Icon({ name, className = "size-4" }: { name: IconName; className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round"
      aria-hidden="true" className={`flex-none ${className}`}><path d={PATHS[name]} /></svg>
  );
}

export function Logo({ className = "size-8" }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" aria-hidden="true" className={`flex-none ${className}`}>
      <rect width="32" height="32" rx="9" fill="var(--color-brand)" />
      <path d="M8 21.5c4.5 0 4.5-11 9-11 3 0 3.6 3 6.5 3" fill="none" stroke="#fff" strokeWidth="2.6" strokeLinecap="round" />
      <circle cx="23" cy="21.5" r="2.3" fill="#fff" />
    </svg>
  );
}

const initials = (name: string) => name.replace(/\(.*?\)/g, "").trim().split(/\s+/).slice(0, 2).map((w) => w[0]).join("").toUpperCase() || "?";
// White text keeps at least 4.5:1 on each. None of them is violet or a status colour.
const MARKS = ["#7a3b22", "#2f5d46", "#8a2f4b", "#2b5777", "#6b5310", "#4d5663"];

/** A client's own colour: always the same for the same client, so a switch is visible at a glance. */
export function ClientMark({ id, name, className = "size-8 rounded-[9px] text-xs" }: { id: string; name: string; className?: string }) {
  const n = [...id].reduce((h, c) => (h * 31 + c.charCodeAt(0)) >>> 0, 7);
  return (
    <span aria-hidden="true" style={{ backgroundColor: MARKS[n % MARKS.length] }}
      className={`flex flex-none items-center justify-center font-bold text-white ${className}`}>{initials(name)}</span>
  );
}
export function PersonMark({ name, className = "size-8 text-xs" }: { name: string; className?: string }) {
  return <span aria-hidden="true" className={`flex flex-none items-center justify-center rounded-full bg-selected font-bold text-brand-ink ${className}`}>{initials(name)}</span>;
}

/** The tone always comes with words; the dot only helps people who can see it. */
export function Tag({ tone, children, className = "", ...rest }: { tone: DispatchTone } & React.HTMLAttributes<HTMLSpanElement>) {
  return (
    <span {...rest} className={`pill ${toneClass(tone)} ${className}`}>
      <span aria-hidden="true" className={`size-1.5 flex-none rounded-full ${DOT_CLASS[tone]}`} />{children}
    </span>
  );
}
export function StatusPill({ status }: { status: string }) {
  const s = statusInfo(status);
  return <Tag tone={s.tone} data-status={status}>{s.label}</Tag>;
}

export const formatIcon = (d: Pick<Draft, "format" | "media">): IconName =>
  d.format === "REEL" || d.media[0]?.kind === "VIDEO" ? "video" : d.format === "CAROUSEL" ? "layers" : d.media.length ? "image" : "text";

export const formatLabel = (d: Pick<Draft, "format" | "media">): string =>
  d.format ? `${FORMAT_LABELS[d.format]}${d.media.length > 1 ? ` (${d.media.length} items)` : ""}` : "Caption only";

/** First media item. Videos show an icon (never downloaded for a list); an image that cannot be loaded falls
 *  back to the format icon. Size and rounding come from the caller. A theme never recolours media. */
export function PostThumb({ clientId, post, className = "size-10 rounded-lg", words }: {
  clientId: string; post: Pick<Draft, "format" | "media">; className?: string;
  /** Large tiles only: a post without media shows its own caption. */
  words?: string;
}) {
  const m = post.media[0];
  const [failed, setFailed] = useState<string | null>(null);
  const image = m && m.kind === "IMAGE" && m.status === "READY" && failed !== m.asset_id;
  return (
    <span className={`relative flex flex-none items-center justify-center overflow-hidden ${m?.kind === "VIDEO" ? "bg-[#26232f] text-white" : "bg-neutral-soft text-subtle"} ${className}`}>
      {image
        ? <img src={`/api/clients/${clientId}/assets/${m.asset_id}/preview`} alt="" loading="lazy" decoding="async"
            onError={() => setFailed(m.asset_id)} className="size-full object-cover" />
        : !m && words
          ? <span className="absolute inset-0 p-3.5 text-left text-[15px] leading-[21px] font-medium text-muted"><span className="line-clamp-6 break-words">{words}</span></span>
          : <Icon name={formatIcon(post)} className="h-1/2 max-h-6 w-1/2 max-w-6" />}
    </span>
  );
}

export function EmptyState({ icon, title, children, action, testId, heading = false }: {
  icon: IconName; title: string; children?: React.ReactNode; action?: React.ReactNode; testId?: string;
  /** The message is the whole page, so its title is the page heading. */
  heading?: boolean;
}) {
  const Title = heading ? "h1" : "p";
  return (
    <div className="flex flex-col items-center px-6 py-12 text-center" data-testid={testId}>
      <span className="flex size-11 items-center justify-center rounded-xl border border-line bg-sunken text-muted"><Icon name={icon} className="size-5" /></span>
      <Title className="mt-4 text-[15px] font-[650]">{title}</Title>
      {children && <p className="mt-1 max-w-sm text-muted">{children}</p>}
      {action && <div className="mt-5 flex flex-wrap justify-center gap-2">{action}</div>}
    </div>
  );
}

const ALERT = {
  error: { box: "bg-bad-soft text-bad-ink", icon: "alert" }, warn: { box: "bg-warn-soft text-warn-ink", icon: "alert" },
  ok: { box: "bg-ok-soft text-ok-ink", icon: "check" }, info: { box: "bg-info-soft text-info-ink", icon: "info" },
} as const;
export function Alert({ tone, children, testId, className = "" }: {
  tone: keyof typeof ALERT; children: React.ReactNode; testId?: string; className?: string;
}) {
  return (
    <div role={tone === "error" || tone === "warn" ? "alert" : "status"} data-testid={testId}
      className={`flex gap-2.5 rounded-xl px-3.5 py-2.5 ${ALERT[tone].box} ${className}`}>
      <Icon name={ALERT[tone].icon} className="mt-0.5 size-4" /><div className="min-w-0 flex-1 break-words">{children}</div>
    </div>
  );
}
/** An action inside the sentence of an alert. */
export function AlertAction({ className = "", ...rest }: React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return <button type="button" {...rest} className={`font-bold underline underline-offset-2 disabled:opacity-60 ${className}`} />;
}

/** Without a value it shows activity only: no percentage is invented. */
export function Progress({ value, label }: { value?: number; label: string }) {
  return (
    <span role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={value === undefined ? undefined : Math.round(value)}
      className="progress" data-busy={value === undefined ? "" : undefined}><span style={value === undefined ? undefined : { width: `${value}%` }} /></span>
  );
}

const TIP_AT = {
  bottom: "top-full left-1/2 mt-1.5 -translate-x-1/2", right: "top-1/2 left-full ml-2 -translate-y-1/2", end: "top-full right-0 mt-1.5",
} as const;
/** Icon-only button; its name also shows on hover and keyboard focus. */
export function IconButton({ icon, label, tip = "bottom", className = "", iconClass, ...rest }: {
  icon: IconName; label: string; tip?: keyof typeof TIP_AT | null; iconClass?: string;
} & React.ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button type="button" aria-label={label} {...rest} className={`btn btn-icon relative ${className}`}>
      <Icon name={icon} className={iconClass} />{tip && <span aria-hidden="true" className={`tip ${TIP_AT[tip]}`}>{label}</span>}
    </button>
  );
}

/** Asks before something that is hard to undo. Focus starts on the safe choice; Escape and the backdrop cancel. */
export function ConfirmDialog({ title, children, confirm, cancel = "Cancel", busy = false, onConfirm, onCancel }: {
  title: string; children: React.ReactNode; confirm: string; cancel?: string; busy?: boolean; onConfirm: () => void; onCancel: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const back = document.activeElement as HTMLElement | null;
    const el = ref.current;
    el?.showModal();
    return () => { el?.close(); back?.focus?.(); };
  }, []);
  return (
    <dialog ref={ref} role="alertdialog" aria-label={title} className="modal"
      onCancel={(e) => { e.preventDefault(); if (!busy) onCancel(); }} onClick={(e) => { if (e.target === ref.current && !busy) onCancel(); }}>
      <h2 className="text-lg leading-7 font-[650]">{title}</h2>
      <div className="mt-1.5 text-muted">{children}</div>
      <div className="mt-6 flex flex-wrap justify-end gap-2">
        <button type="button" autoFocus className="btn" disabled={busy} onClick={onCancel}>{cancel}</button>
        <button type="button" className="btn btn-danger-solid" disabled={busy} onClick={onConfirm}>{confirm}</button>
      </div>
    </dialog>
  );
}
