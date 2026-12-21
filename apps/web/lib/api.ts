import type { AudioChoice } from "./audio";
import type { DraftMedia, MediaCheck, PostFormat } from "./media";
import type { ProviderMode } from "./mode";
import type { Destination, DispatchView, ScheduleView } from "./schedule";

export type FieldError = { path: string; code: string; message: string };

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public fields: FieldError[] = [],
    public requestId?: string,
    public details?: Record<string, unknown>,
  ) {
    super(message);
  }
}

/** The server's message with its field details, or ``fallback`` when the server was not reached. */
export const errorText = (e: unknown, fallback: string): string =>
  e instanceof ApiError ? [...new Set([e.message, ...e.fields.map((f) => f.message)])].join(" ") : fallback;

export type Membership = {
  client_id: string; name: string; slug: string; timezone: string; requires_approval: boolean; role: string;
};
export type Session = {
  user: { id: string; email: string; display_name: string };
  memberships: Membership[];
  active_client_id: string | null;
  csrf_token: string;
  mode: "local-only";
  live_publishing_enabled: boolean;
  instagram_provider_mode: ProviderMode;
  facebook_available: boolean; facebook_linked: boolean; facebook_only: boolean;
};
export type Draft = {
  id: string; client_id: string; status: string; caption: string; revision: number; version: number;
  approved_revision: number | null; target_connection_id: string | null; scheduled_at: string | null;
  allowed_actions: string[]; created_at: string; updated_at: string;
  // Prompt 3: ordered, verified media of the current revision and its composition check.
  format: PostFormat | null; media: DraftMedia[]; media_check: MediaCheck;
  // Prompt 4: saved schedule (original wall time + zone + offset + UTC) and the bound destination.
  schedule: ScheduleView | null; destination: Destination | null; generation: number;
  scheduled_revision: number | null; approved_generation: number | null; external_id: string | null;
  simulation_only: boolean;
  /** The chosen sound; null = the media as uploaded. */
  audio?: AudioChoice | null;
  // Prompt 5: what the background dispatcher did / will do (server-rendered labels and allowed actions).
  dispatch?: DispatchView | null;
};

/** Fired on a 401 from any call except sign-in and the session check, so the shell can say so once. */
export const SESSION_EXPIRED_EVENT = "publishflow:session-expired";

// Where to go after signing in again. Only this app's own page paths are stored or honoured.
const RETURN_KEY = "publishflow.return";
const isPagePath = (p: string | null): p is string => !!p && /^\/(dashboard|calendar|drafts|schedule|imports|settings)(\/[\w-]+)*$/.test(p);
export function rememberReturnPath(path: string): void {
  if (isPagePath(path)) sessionStorage.setItem(RETURN_KEY, path);
}
export function takeReturnPath(): string {
  const p = sessionStorage.getItem(RETURN_KEY);
  sessionStorage.removeItem(RETURN_KEY);
  return isPagePath(p) ? p : "/dashboard";
}

let csrfToken: string | null = null;
export const setCsrf = (t: string | null) => { csrfToken = t; };

export const newIdempotencyKey = () => crypto.randomUUID();

export function buildHeaders(method: string, csrf: string | null, idempotencyKey?: string): Record<string, string> {
  const h: Record<string, string> = { Accept: "application/json" };
  if (method !== "GET") {
    h["Content-Type"] = "application/json";
    if (csrf) h["X-CSRF-Token"] = csrf;
    if (idempotencyKey) h["Idempotency-Key"] = idempotencyKey;
  }
  return h;
}

export async function parseError(res: Response): Promise<ApiError> {
  try {
    const { error } = await res.json();
    return new ApiError(res.status, error.code, error.message, error.fields ?? [], error.request_id, error.details);
  } catch {
    return new ApiError(res.status, "unknown", `Request failed (${res.status}).`);
  }
}

export async function api<T>(
  path: string,
  opts: { method?: string; body?: unknown; idempotencyKey?: string } = {},
): Promise<T> {
  const method = opts.method ?? "GET";
  const res = await fetch(`/api${path}`, {
    method,
    credentials: "same-origin",
    headers: buildHeaders(method, csrfToken, opts.idempotencyKey),
    body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
  });
  if (res.status === 204) return undefined as T;
  if (!res.ok) {
    if (res.status === 401 && typeof window !== "undefined" && !path.startsWith("/auth/")) {
      window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT));
    }
    throw await parseError(res);
  }
  return (await res.json()) as T;
}
