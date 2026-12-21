// Types and fixed copy for the Instagram connection panel. Nothing here echoes text taken from the
// URL: the callback redirect carries only short codes, and each one maps to a fixed message.

export type Capability = { allowed: boolean; reason: string | null };

export type Connection = {
  id: string;
  simulated: boolean;
  environment: string;
  provider: string;
  status: string;
  username: string | null;
  account_type: string | null;
  page_name: string | null;
  granted_scopes: string[];
  capabilities: Record<string, Capability>;
  token_class: string | null;
  token_expires_at: string | null;
  token_expiry_known: boolean;
  data_access_expires_at: string | null;
  generation: number;
  connected_at: string | null;
  last_health_at: string | null;
  last_health_status: string | null;
};

export type Candidate = {
  handle: string | null;
  username: string | null;
  account_type: string | null;
  page_name: string | null;
  eligible: boolean;
  reason: string | null;
  reason_message: string | null;
  capabilities: Record<string, Capability>;
};

export type Selection = {
  attempt_id: string;
  expires_at: string;
  candidates: Candidate[];
  skipped_incomplete: number;
  replaces_username: string | null;
};

export type ConnectionState = "disabled" | "not_connected" | "connected" | "temporarily_unavailable" | "reconnect_required";

export type ConnectionStatus = {
  client_id: string;
  provider_mode: "disabled" | "simulated" | "live";
  provider_label: string;
  live_publishing_enabled: boolean;
  state: ConnectionState;
  connection: Connection | null;
  selection: Selection | null;
  last_attempt: { attempt_id: string; status: string; failure_code: string | null; message: string | null; missing_scopes: string[] } | null;
  allowed_actions: string[];
};

export type HealthResult = {
  status: "ok" | "temporarily_unavailable" | "reconnect_required";
  attempts: number;
  message: string;
  connection: Connection;
};

export const STATE_LABELS: Record<ConnectionState, string> = {
  disabled: "Not set up",
  not_connected: "Not connected",
  connected: "Connected",
  temporarily_unavailable: "Temporarily unavailable",
  reconnect_required: "Reconnect required",
};

export const CAPABILITY_LABELS: Record<string, string> = {
  feed_image: "Feed image posts",
  story: "Stories",
};

const REASON_MESSAGES: Record<string, string> = {
  cancelled: "You cancelled on the consent screen. Nothing was connected.",
  provider_denied: "The provider did not authorize the request. Nothing was connected.",
  denied: "The provider refused the authorization request. Nothing was connected.",
  missing_permissions: "Some required permissions were not granted, so nothing was connected. Start again and allow every requested permission.",
  missing_code: "The provider returned without an authorization code. Start again.",
  no_pages: "No Pages were shared during consent. Start again and select the Page linked to the Instagram account.",
  invalid_state: "This connection link is not valid (unknown or already used). Start again from this page.",
  replayed: "This connection link was already used. Start again from this page.",
  expired: "The connection attempt expired. Start again.",
  session_expired: "Your sign-in expired during the connection. Sign in and start again.",
  session_mismatch: "The connection was started from a different sign-in. Start again from this browser.",
  client_changed: "You switched clients during the connection. Start again from the client you want to connect.",
  attempt_invalidated: "This attempt was stopped by a disconnect, sign-out or client switch. Start again.",
  not_authorized: "Your role does not allow connecting accounts for this client.",
  rate_limited: "Too many attempts. Wait a minute and start again.",
  invalid_grant: "The authorization code was rejected (already used or expired). Start again.",
  upstream_unavailable: "The provider is temporarily unavailable. Try again shortly.",
  timeout: "The provider did not answer in time. Try again shortly.",
  malformed: "The provider returned a response this app could not understand. Start again.",
  pagination_loop: "The provider's account list did not finish. Start again.",
  too_many_pages: "The provider returned more pages than this app reads. Start again.",
  config: "The provider connection is not configured correctly on this server.",
  token_key_unavailable: "Connection features are unavailable: the token encryption key is not configured on this server.",
};

const has = (code: string) => Object.prototype.hasOwnProperty.call(REASON_MESSAGES, code);

const GENERIC_FAILURE = "The connection did not complete. Nothing was changed. Start again.";

export type Banner = { tone: "info" | "error"; text: string };

/** Map the callback's ?result=&reason= codes to fixed copy. Unknown codes get a generic message. */
export function callbackBanner(result: string | null, reason: string | null): Banner | null {
  if (!result) return null;
  if (result === "choose") return { tone: "info", text: "Consent received. Choose the Instagram account to connect below." };
  if (result === "cancelled") return { tone: "error", text: REASON_MESSAGES.cancelled };
  if (result === "error") {
    const text = reason && has(reason) ? REASON_MESSAGES[reason] : GENERIC_FAILURE;
    return { tone: "error", text };
  }
  return null;
}

export function reasonMessage(code: string | null | undefined): string {
  return code && has(code) ? REASON_MESSAGES[code] : GENERIC_FAILURE;
}

export function expiryText(at: string | null, known: boolean): string {
  if (!known || !at) return "unknown (the provider did not say)";
  return new Date(at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}
