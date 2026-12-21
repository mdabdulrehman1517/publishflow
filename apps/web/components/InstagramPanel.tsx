"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { useApp } from "@/components/AppShell";
import { Alert, ConfirmDialog, EmptyState, Icon, Tag } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import {
  callbackBanner, CAPABILITY_LABELS, expiryText, reasonMessage, STATE_LABELS,
  type Banner, type Capability, type ConnectionStatus, type HealthResult,
} from "@/lib/instagram";
import type { DispatchTone } from "@/lib/schedule";

const RETURN_PATH = "/settings/instagram";

const STATE_TONES: Record<ConnectionStatus["state"], DispatchTone> = {
  disabled: "neutral", not_connected: "neutral", connected: "success", temporarily_unavailable: "warn", reconnect_required: "error",
};
const HEALTH_LABELS: Record<string, string> = { ok: "Working", temporarily_unavailable: "Temporarily unavailable", reconnect_required: "Needs reconnecting", auth_revoked: "Access was withdrawn" };
const shortTime = (iso: string) => new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
const words = (scope: string) => scope.replaceAll("_", " ");

function Capabilities({ caps }: { caps: Record<string, Capability> }) {
  const entries = Object.entries(caps);
  if (entries.length === 0) return <span className="text-subtle">none reported</span>;
  return (
    <ul className="flex flex-wrap gap-x-5 gap-y-1">
      {entries.map(([k, c]) => (
        <li key={k} data-testid={`cap-${k}`} className={`flex items-center gap-1.5 ${c.allowed ? "" : "text-subtle"}`}>
          <Icon name={c.allowed ? "check" : "close"} className={`size-4 ${c.allowed ? "text-ok-ink" : ""}`} /><span className="sr-only">{c.allowed ? "Allowed:" : "Not allowed:"}</span>
          {CAPABILITY_LABELS[k] ?? k}{!c.allowed && c.reason ? ` · ${c.reason}` : ""}
        </li>
      ))}
    </ul>
  );
}

/** One instance per client (the page keys it by client id), so nothing pending leaks across clients. */
export default function InstagramPanel() {
  const { client } = useApp();
  const router = useRouter();
  const base = `/clients/${client.client_id}/instagram`;
  const [status, setStatus] = useState<ConnectionStatus | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [banner, setBanner] = useState<Banner | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [handle, setHandle] = useState<string | null>(null);
  const [confirmReplace, setConfirmReplace] = useState(false);
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);
  const inFlight = useRef(false);

  const load = useCallback(async () => {
    try {
      setStatus(await api<ConnectionStatus>(base));
      setLoadError(null);
    } catch (e) {
      setLoadError(e instanceof ApiError && e.status === 404 ? "Not available for this client." : "Could not load the connection status.");
    }
  }, [base]);

  useEffect(() => {
    // The callback lands here with ?result=&reason= codes only. Show fixed copy, then clean the URL.
    const q = new URLSearchParams(window.location.search);
    const b = callbackBanner(q.get("result"), q.get("reason"));
    if (b) setBanner(b);
    if (window.location.search) router.replace(RETURN_PATH);
    void load();
  }, [load, router]);

  /** Runs one mutation at a time: double clicks and parallel buttons are ignored while one is in flight. */
  async function run(name: string, fn: () => Promise<void>, keepBusy = false) {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(name);
    try {
      await fn();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) await load();
      setBanner({ tone: "error", text: e instanceof ApiError ? e.message : "Something went wrong. Nothing was changed." });
      keepBusy = false;
    } finally {
      if (!keepBusy) {
        inFlight.current = false;
        setBusy(null);
      }
    }
  }

  const connect = () => run("connect", async () => {
    setBanner(null);
    const r = await api<{ authorize_url: string }>(`${base}/connect`, { method: "POST", body: { return_path: RETURN_PATH } });
    window.location.assign(r.authorize_url);
  }, true);

  const choose = () => run("select", async () => {
    if (!status?.selection || !handle) return;
    const s = await api<ConnectionStatus>(`${base}/attempts/${status.selection.attempt_id}/select`, {
      method: "POST", body: { handle, confirm_replace: confirmReplace },
    });
    setStatus(s);
    setHandle(null);
    setConfirmReplace(false);
    setBanner({ tone: "info", text: `Connected @${s.connection?.username ?? "account"} for ${client.name}.` });
  });

  const cancelChoice = () => run("cancel", async () => {
    if (!status?.selection) return;
    setStatus(await api<ConnectionStatus>(`${base}/attempts/${status.selection.attempt_id}/cancel`, { method: "POST", body: {} }));
    setHandle(null);
    setBanner({ tone: "info", text: "Account choice cancelled. Nothing was changed." });
  });

  const check = () => run("check", async () => {
    const h = await api<HealthResult>(`${base}/check`, { method: "POST", body: {} });
    setBanner({ tone: h.status === "ok" ? "info" : "error", text: h.message });
    await load();
  });

  const disconnect = () => run("disconnect", async () => {
    if (!status?.connection) return;
    setStatus(await api<ConnectionStatus>(`${base}/disconnect`, {
      method: "POST", body: { expected_generation: status.connection.generation, confirm: true },
    }));
    setConfirmDisconnect(false);
    setBanner({ tone: "info", text: "Disconnected. Drafts for this client were not changed." });
  });

  if (loadError) return <div className="page max-w-[64rem]"><h1 className="h1">Instagram account</h1><Alert tone="error" className="mt-5">{loadError} <button type="button" className="font-bold underline underline-offset-2" onClick={() => void load()}>Try again</button></Alert></div>;
  if (!status) return <div className="page max-w-[64rem]" role="status" aria-label="Loading"><h1 className="h1">Instagram account</h1><div className="skeleton mt-6 h-64 rounded-2xl" /></div>;

  const can = (a: string) => status.allowed_actions.includes(a);
  const conn = status.connection;
  const sel = status.selection;
  const simulated = status.provider_mode === "simulated";
  const needsReconnect = status.state === "reconnect_required";
  const act = (action: string, name: string, on: () => void, idle: string, active: string, className = "btn") => can(action) && (
    <button type="button" onClick={on} disabled={busy !== null} className={className}>{busy === name ? active : idle}</button>
  );

  return (
    <section className="page max-w-[64rem]" data-testid="instagram-panel">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <h1 className="h1">Instagram account</h1>
        <Tag tone={STATE_TONES[status.state]} data-testid="connection-state">{STATE_LABELS[status.state]}</Tag>
      </div>
      <p className="mt-1 text-muted">Scheduled posts for {client.name} go to this one account.</p>
      {simulated && (
        <p className="mt-1 text-xs leading-[18px] font-semibold text-warn-ink"><span data-testid="simulated-badge">Simulated provider · not a real Instagram account</span><span data-testid="provider-label" className="font-medium text-subtle"> · {status.provider_label}</span></p>
      )}

      {banner && <Alert tone={banner.tone === "error" ? "error" : "info"} testId="banner" className="mt-5">{banner.text}</Alert>}
      {status.last_attempt?.failure_code && !sel && (
        <Alert tone="warn" testId="last-attempt" className="mt-5">Last attempt: {status.last_attempt.message ?? reasonMessage(status.last_attempt.failure_code)}
          {status.last_attempt.missing_scopes.length > 0 && <span className="mt-1 block">Missing permissions: {status.last_attempt.missing_scopes.map(words).join(", ")}</span>}
        </Alert>
      )}

      {conn && !sel && (
        <div className="panel mt-6">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-4 p-5">
            <span aria-hidden="true" className={`flex size-14 flex-none items-center justify-center rounded-full bg-neutral-soft text-xl font-bold text-neutral-ink uppercase ring-2 ring-offset-3 ring-offset-surface ${status.state === "connected" ? "ring-ok-dot" : needsReconnect ? "ring-bad-dot" : "ring-line-strong"}`}>{(conn.username ?? "?")[0]}</span>
            <div className="min-w-0 flex-1 basis-52">
              <p className="truncate text-lg leading-6 font-[650]" data-testid="connected-username">@{conn.username ?? "unknown"}{conn.simulated && <span className="text-sm font-medium text-subtle"> (simulated)</span>}</p>
              <p className="mt-0.5 text-[13px] leading-[18px] text-muted">{conn.page_name ?? "Page unknown"}{conn.account_type && <> · <span className="capitalize">{conn.account_type.toLowerCase()}</span> account</>}{conn.simulated && " · does not exist on Instagram"}</p>
            </div>
            <div className="flex flex-wrap gap-2">
              {act("reconnect", "connect", () => void connect(), "Reconnect", "Opening consent…", needsReconnect ? "btn btn-primary" : "btn")}
              {act("check", "check", () => void check(), "Check connection", "Checking…")}
              {act("disconnect", "disconnect", () => setConfirmDisconnect(true), "Disconnect…", "Disconnecting…", "btn btn-danger")}
            </div>
          </div>
          {needsReconnect && <p className="border-t border-line px-5 py-3 text-bad-ink">Posts for this client cannot be scheduled until the account is reconnected. Drafts are not affected.</p>}
          <dl className="grid gap-x-6 gap-y-3 border-t border-line p-5 sm:grid-cols-[9rem_minmax(0,1fr)] [&>dt]:text-muted max-sm:[&>dt:not(:first-child)]:mt-1 max-sm:gap-y-0.5" data-testid="connection-details">
            <dt>Can publish</dt><dd><Capabilities caps={conn.capabilities} /></dd>
            <dt>Last check</dt><dd>{conn.last_health_at ? `${HEALTH_LABELS[conn.last_health_status ?? ""] ?? conn.last_health_status ?? ""} · ${shortTime(conn.last_health_at)}` : "never"}</dd>
            <dt>Access expires</dt><dd data-testid="token-expiry">{expiryText(conn.token_expires_at, conn.token_expiry_known)}</dd>
            <dt>Permissions</dt><dd className="break-words first-letter:capitalize">{conn.granted_scopes.map(words).join(", ") || "none"}</dd>
          </dl>
        </div>
      )}

      {!conn && !sel && (
        <div className="panel mt-6">
          <EmptyState icon="link" title={status.state === "disabled" ? "Instagram is not set up on this server yet" : "No account connected"}
            action={act("connect", "connect", () => void connect(), simulated ? "Connect simulated account" : "Connect", "Opening consent…", "btn btn-primary")}>
            {status.state === "disabled" ? "You can already write posts and prepare media. Ask your administrator to finish the setup."
              : simulated ? "Connect a practice account to try scheduling. Nothing reaches Instagram." : "Connect the client's Business or Creator account to schedule posts to it."}
          </EmptyState>
        </div>
      )}
      {conn && !sel && can("connect") && !can("reconnect") && <div className="mt-4">{act("connect", "connect", () => void connect(), simulated ? "Connect simulated account" : "Connect", "Opening consent…", "btn btn-primary")}</div>}

      {sel && (
        <form className="panel mt-6 p-5" data-testid="chooser" onSubmit={(e) => { e.preventDefault(); void choose(); }}>
          <fieldset>
            <legend className="h2">Choose the Instagram account for {client.name}</legend>
            <p className="mt-0.5 text-[13px] text-muted">This choice expires at {new Date(sel.expires_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}.</p>
            <ul className="mt-4 space-y-2">
              {sel.candidates.map((c, i) => (
                <li key={c.handle ?? `ineligible-${i}`}>
                  <label className={`flex items-start gap-3 rounded-xl border p-3.5 transition-colors duration-150 ${c.eligible ? "border-line-strong hover:bg-hover has-checked:border-brand has-checked:bg-selected" : "border-line bg-sunken text-muted"}`}>
                    <input type="radio" name="candidate" disabled={!c.eligible || !c.handle} checked={handle !== null && handle === c.handle} className="mt-0.5"
                      onChange={() => setHandle(c.handle)} aria-label={`@${c.username ?? "unknown"}`} />
                    <span className="min-w-0 flex-1">
                      <span className="block font-semibold">@{c.username ?? "unknown"}</span>
                      <span className="block text-[13px] leading-[18px] text-muted">{c.page_name ?? "Page unknown"} · <span className="capitalize">{c.account_type?.toLowerCase() ?? "account type not given"}</span></span>
                      {c.eligible ? <span className="mt-1.5 block text-[13px]"><Capabilities caps={c.capabilities} /></span>
                        : <span className="mt-1.5 block text-[13px]" data-testid="ineligible-reason">{c.reason_message}</span>}
                    </span>
                  </label>
                </li>
              ))}
            </ul>
          </fieldset>
          {sel.skipped_incomplete > 0 && <p className="hint mt-3">{sel.skipped_incomplete} result(s) were incomplete and are not shown.</p>}
          {sel.replaces_username && (
            <label className="mt-4 flex items-start gap-2.5">
              <input type="checkbox" checked={confirmReplace} onChange={(e) => setConfirmReplace(e.target.checked)} className="mt-0.5" />
              Replace the current connection (@{sel.replaces_username}). Drafts stay where they are.
            </label>
          )}
          <div className="mt-5 flex flex-wrap gap-2">
            <button disabled={busy !== null || !handle || (!!sel.replaces_username && !confirmReplace)} className="btn btn-primary">{busy === "select" ? "Connecting…" : "Connect selected account"}</button>
            <button type="button" onClick={() => void cancelChoice()} disabled={busy !== null} className="btn">Cancel</button>
          </div>
        </form>
      )}

      {confirmDisconnect && conn && (
        <ConfirmDialog title={`Disconnect @${conn.username ?? "this account"}?`} confirm={busy === "disconnect" ? "Disconnecting…" : "Yes, disconnect"} cancel="Keep connection" busy={busy !== null}
          onConfirm={() => void disconnect()} onCancel={() => setConfirmDisconnect(false)}>
          {client.name} will have no Instagram account. Stored credentials are deleted. Drafts are not moved or deleted.
        </ConfirmDialog>
      )}

      {status.allowed_actions.length === 0 && status.state !== "disabled" && (
        <p className="mt-4 text-muted" data-testid="role-note">Your role ({client.role}) can view this connection but not change it.</p>
      )}
      <p className="mt-4 text-[13px] text-subtle">
        Connecting an account never schedules or publishes anything.{status.live_publishing_enabled ? " Posts you schedule to this account are published on Instagram." : " Publishing is switched off for now."}
      </p>
    </section>
  );
}
