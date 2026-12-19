// Prompt 4: scheduling and monthly import helpers (pure; unit-tested in schedule.test.ts).
// Nothing here publishes. PENDING means a saved schedule only.

export const SIM_BADGE = "Simulation only · publishing disabled";

export type ScheduleView = {
  local_date: string; local_time: string; timezone: string; utc_offset: string; utc: string;
  display: { local_date: string; local_time: string; timezone: string; utc_offset: string; utc: string } | null;
};
export type Destination = {
  connection_id: string; environment: string; account_id: string; connection_generation: number;
  handle: string | null; current: boolean;
};
export type When = { local_date: string; local_time: string; timezone: string; utc_offset?: string };
export type Problem = {
  code: string; field: string; message: string; fix: string; severity: "error" | "warning";
  options?: unknown; rows?: number[];
};

export type PreviewRow = {
  row: number; line: number; external_id: string; format: string; post_format: string | null; selected: boolean;
  outcome: "create" | "unchanged" | "kept_cancelled" | "kept_edited" | "error" | "not_selected";
  problems: Problem[]; warnings: Problem[];
  media: { position: number; name: string; asset_id?: string; kind?: string; width?: number; height?: number }[];
  caption: string; caption_stats: { characters: number; utf16_units: number; hashtags: number; lines: number };
  local: { local_date: string; local_time: string; timezone: string; utc_offset: string } | null;
  utc: string | null; display: ScheduleView["display"]; raw: Record<string, string>;
};
export type Preview = {
  id: string; status: string; file_name: string | null; content_hash: string; can_commit: boolean;
  counts: Record<string, number>;
  destination: { connection_id: string; environment: string; account_id: string; connection_generation: number; handle: string | null };
  requires_approval: boolean; status_after_commit: "PENDING" | "AWAITING_APPROVAL"; expires_at: string;
  rows: PreviewRow[]; rows_total: number; limit: number; offset: number; posts_created: 0; simulation_only: true;
};
export type Batch = {
  id: string; preview_id: string; idempotency_key: string; file_name: string | null; requires_approval: boolean;
  counts: { rows: number; created: number; unchanged: number; kept: number }; committed_at: string;
  destination: Preview["destination"] & { handle?: string | null };
};

export const CSV_HEADER = ["external_id", "format", "asset_names", "caption", "hashtags", "local_date", "local_time",
  "timezone", "utc_offset"] as const;

/** RFC 4180 writer used to rebuild the file after in-page row corrections. Values are sent as data;
 *  the server never evaluates them. */
export function toCsv(rows: Record<string, string>[]): string {
  const q = (v: string) => (/[",\r\n]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v);
  return [CSV_HEADER.join(","), ...rows.map((r) => CSV_HEADER.map((h) => q(r[h] ?? "")).join(","))].join("\r\n") + "\r\n";
}

/** Next calendar month as YYYY-MM, in the given zone, from an instant. */
export function nextMonth(now: Date, timeZone: string): string {
  const parts = new Intl.DateTimeFormat("en-CA", { timeZone, year: "numeric", month: "2-digit" }).formatToParts(now);
  const y = Number(parts.find((p) => p.type === "year")!.value);
  const m = Number(parts.find((p) => p.type === "month")!.value);
  return m === 12 ? `${y + 1}-01` : `${y}-${String(m + 1).padStart(2, "0")}`;
}

/** Run ``fn`` over items with at most ``limit`` in flight (one request per file, never one big upload). */
export async function runBounded<T, R>(items: readonly T[], limit: number, fn: (item: T, index: number) => Promise<R>): Promise<R[]> {
  const out: R[] = new Array(items.length);
  let next = 0;
  async function worker() {
    while (next < items.length) {
      const i = next++;
      out[i] = await fn(items[i], i);
    }
  }
  await Promise.all(Array.from({ length: Math.max(1, Math.min(limit, items.length)) }, worker));
  return out;
}

/** The commit's Idempotency-Key is kept per client until a receipt is seen, so a reload after an
 *  uncertain commit asks for the receipt with the ORIGINAL key instead of committing again. */
export type PendingCommit = { key: string; previewId: string; contentHash: string; startedAt: string };
const pendingKey = (clientId: string) => `flipos.import.pending.${clientId}`;
type KV = Pick<Storage, "getItem" | "setItem" | "removeItem">;
export const pendingCommit = {
  get(store: KV, clientId: string): PendingCommit | null {
    try { return JSON.parse(store.getItem(pendingKey(clientId)) ?? "null"); } catch { return null; }
  },
  set(store: KV, clientId: string, p: PendingCommit): void { store.setItem(pendingKey(clientId), JSON.stringify(p)); },
  clear(store: KV, clientId: string): void { store.removeItem(pendingKey(clientId)); },
};

export const OUTCOME_LABELS: Record<PreviewRow["outcome"], string> = {
  create: "Will be scheduled", unchanged: "Already scheduled (unchanged)", kept_cancelled: "Kept cancelled",
  kept_edited: "Kept (edited in FlipOS)", error: "Needs a fix", not_selected: "Not selected",
};

export function describeWhen(v: { local_date: string; local_time: string; timezone: string; utc_offset: string; utc: string }): string {
  return `${v.local_date} ${v.local_time} ${v.timezone} (UTC${v.utc_offset}) = ${v.utc.replace("T", " ").replace(":00Z", "Z")}`;
}

export function ambiguousOffsets(p: Problem | undefined): string[] {
  return p && p.code === "ambiguous_local_time" && Array.isArray(p.options) ? (p.options as string[]) : [];
}

// ---- Prompt 5: background dispatch view (server-rendered; the UI only formats it) --------------------
export type DispatchTone = "neutral" | "info" | "warn" | "error";
export type DispatchView = {
  state: string; label: string; tone: DispatchTone; simulated: true;
  prepare_at: string | null; due_at: string | null; deadline_at: string | null;
  prepared_at: string | null; handed_off_at: string | null; missed_at: string | null;
  next_action: string | null; next_action_at: string | null; reason: string | null;
  last_step: string | null; last_step_status: string | null; last_error_code: string | null;
  attempts: number; deliveries: number; retry_at: string | null; allowed: string[]; dispatcher_enabled: boolean;
};
export type DispatchStatus = {
  simulation_only: true; publishing_disabled: true; dispatch_enabled: boolean; config_problem: string | null;
  posts_by_status: Record<string, number>; oldest_due_age_s: number | null; actions_by_status: Record<string, number>;
  expired_claims: number; outbox_by_status: Record<string, number>; oldest_unsent_outbox_age_s: number | null;
  missed: number; blocked: number; needs_review: number; retry_wait: number; reconciliation_required: number;
  pauses: { scope: string; since: string; account: string | null }[];
  components: { component: string; state: string; age_s: number | null }[]; can_pause: boolean;
};

/** Tailwind classes per tone. There is deliberately NO green/success style: nothing here publishes, and a
 *  simulated handoff must never look like a published post. */
export const TONE_CLASS: Record<DispatchTone, string> = {
  neutral: "bg-stone-100 text-stone-800",
  info: "bg-sky-100 text-sky-900",
  warn: "bg-amber-100 text-amber-900",
  error: "bg-red-100 text-red-900",
};
export const toneClass = (t: string): string => TONE_CLASS[(t in TONE_CLASS ? t : "neutral") as DispatchTone];

/** An instant (ISO, UTC) shown in the given IANA zone as "YYYY-MM-DD HH:MM:SS". */
export function inZone(iso: string | null, timeZone: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-CA", {
    timeZone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
    hourCycle: "h23",
  }).formatToParts(d).map((x) => [x.type, x.value]));
  return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}:${p.second}`;
}

const REASONS: Record<string, string> = {
  paused_global: "All dispatch is paused by an operator", paused_client: "Dispatch is paused for this client",
  paused_account: "Dispatch is paused for this account", missed_deadline: "Not handed off within the grace period",
  target_unavailable: "The Instagram account needs to be reconnected",
  target_temporarily_unavailable: "The account is temporarily unavailable; waiting",
  connection_generation_changed: "The account was reconnected; reschedule to confirm it",
  approval_missing: "Needs approval", storage_unavailable: "Media storage was unavailable",
  delivery_exhausted: "Could not be delivered to a worker", attempts_exhausted: "Preparation kept failing",
};
/** Plain-language reason for a server code; unknown codes are shown as the code itself (never raw data). */
export const reasonText = (code: string | null): string | null => (code ? REASONS[code] ?? code : null);
