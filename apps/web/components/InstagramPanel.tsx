"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { useApp } from "@/components/AppShell";
import { api, ApiError } from "@/lib/api";
import {
  callbackBanner, CAPABILITY_LABELS, expiryText, reasonMessage, STATE_LABELS,
  type Banner, type Capability, type ConnectionStatus, type HealthResult,
} from "@/lib/instagram";

const RETURN_PATH = "/settings/instagram";

const STATE_STYLES: Record<string, string> = {
  disabled: "bg-zinc-200 text-zinc-800",
  not_connected: "bg-zinc-100 text-zinc-700",
  connected: "bg-emerald-100 text-emerald-900",
  temporarily_unavailable: "bg-amber-100 text-amber-900",
  reconnect_required: "bg-red-100 text-red-900",
};

function Capabilities({ caps }: { caps: Record<string, Capability> }) {
  const entries = Object.entries(caps);
  if (entries.length === 0) return <span className="text-zinc-500">none reported</span>;
  return (
    <ul className="space-y-0.5">
      {entries.map(([k, c]) => (
        <li key={k} data-testid={`cap-${k}`}>
          {c.allowed ? "✓" : "✗"} {CAPABILITY_LABELS[k] ?? k}
          {!c.allowed && c.reason ? <span className="text-zinc-500"> · {c.reason}</span> : null}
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

  if (loadError) return <p role="alert" className="text-red-700">{loadError}</p>;
  if (!status) return <p className="text-zinc-500">Loading…</p>;

  const can = (a: string) => status.allowed_actions.includes(a);
  const conn = status.connection;
  const sel = status.selection;
  const simulated = status.provider_mode === "simulated";

  return (
    <section className="max-w-3xl space-y-4" data-testid="instagram-panel">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="text-2xl font-semibold tracking-tight">Instagram account</h1>
        <span data-testid="connection-state" className={`pill ${STATE_STYLES[status.state]}`}>
          {STATE_LABELS[status.state]}
        </span>
        {simulated && (
          <span data-testid="simulated-badge" className="pill bg-amber-50 text-amber-900">
            Simulated provider · not a real Instagram account
          </span>
        )}
        <span className={`pill ${status.live_publishing_enabled ? "bg-teal-100 text-teal-900" : "bg-amber-100 text-amber-900"}`}>{status.live_publishing_enabled ? "Publishing on" : "Publishing disabled"}</span>
      </div>
      {simulated && <p className="text-sm text-zinc-600" data-testid="provider-label">{status.provider_label}</p>}

      {banner && (
        <p role={banner.tone === "error" ? "alert" : "status"} data-testid="banner"
          className={`rounded-lg border p-3 text-sm ${banner.tone === "error" ? "border-red-200 bg-red-50 text-red-800" : "border-sky-200 bg-sky-50 text-sky-900"}`}>
          {banner.text}
        </p>
      )}

      {status.state === "disabled" && (
        <p className="card p-4 text-sm text-zinc-600">
          Instagram is not set up on this server yet. You can already write posts and prepare media. Ask your administrator
          to finish the setup.
        </p>
      )}

      {status.last_attempt?.failure_code && !sel && (
        <div className="card p-4 text-sm" data-testid="last-attempt">
          <p>Last attempt: {status.last_attempt.message ?? reasonMessage(status.last_attempt.failure_code)}</p>
          {status.last_attempt.missing_scopes.length > 0 && (
            <p className="mt-1 text-zinc-600">Missing permissions: {status.last_attempt.missing_scopes.join(", ")}</p>
          )}
        </div>
      )}

      {conn && (
        <div className="card">
        <div className="flex items-center gap-3 border-b border-zinc-100 p-5">
          <span aria-hidden="true" className="flex h-12 w-12 items-center justify-center rounded-full bg-brand-600 text-lg font-semibold text-white uppercase">{(conn.username ?? "?")[0]}</span>
          <div>
            <p className="font-semibold">{conn.page_name ?? conn.username ?? "Instagram account"}</p>
            <p className="text-sm text-zinc-500">{conn.simulated ? "Simulated account for demonstration. It does not exist on Instagram." : "Instagram account"}</p>
          </div>
        </div>
        <dl className="grid grid-cols-[max-content_1fr] gap-x-6 gap-y-2.5 p-5 text-sm" data-testid="connection-details">
          <dt className="text-zinc-500">Account</dt>
          <dd data-testid="connected-username">@{conn.username ?? "unknown"}{conn.simulated ? " (simulated)" : ""}</dd>
          <dt className="text-zinc-500">Type</dt><dd className="capitalize">{conn.account_type?.toLowerCase() ?? "unknown"}</dd>
          <dt className="text-zinc-500">Page</dt><dd>{conn.page_name ?? "unknown"}</dd>
          <dt className="text-zinc-500">Allowed actions</dt><dd><Capabilities caps={conn.capabilities} /></dd>
          <dt className="text-zinc-500">Permissions</dt><dd>{conn.granted_scopes.join(", ") || "none"}</dd>
          <dt className="text-zinc-500">Access expires</dt><dd data-testid="token-expiry">{expiryText(conn.token_expires_at, conn.token_expiry_known)}</dd>
          <dt className="text-zinc-500">Last check</dt>
          <dd>{conn.last_health_at ? `${conn.last_health_status ?? ""} · ${new Date(conn.last_health_at).toLocaleString()}` : "never"}</dd>
        </dl>
        </div>
      )}

      {sel && (
        <form className="card space-y-4 p-5" data-testid="chooser"
          onSubmit={(e) => { e.preventDefault(); void choose(); }}>
          <fieldset>
            <legend className="mb-2 font-medium">Choose the Instagram account for {client.name}</legend>
            <ul className="space-y-2">
              {sel.candidates.map((c, i) => (
                <li key={c.handle ?? `ineligible-${i}`} className={`rounded-lg border p-3 text-sm ${c.eligible ? "border-zinc-200" : "border-zinc-100 bg-zinc-50 text-zinc-500"}`}>
                  <label className="flex items-start gap-2">
                    <input type="radio" name="candidate" disabled={!c.eligible || !c.handle} checked={handle !== null && handle === c.handle}
                      onChange={() => setHandle(c.handle)} aria-label={`@${c.username ?? "unknown"}`} />
                    <span>
                      <strong>@{c.username ?? "unknown"}</strong> · {c.account_type ?? "unknown type"} · Page: {c.page_name ?? "unknown"}
                      {c.eligible ? <span className="mt-1 block"><Capabilities caps={c.capabilities} /></span>
                        : <span className="mt-1 block" data-testid="ineligible-reason">{c.reason_message}</span>}
                    </span>
                  </label>
                </li>
              ))}
            </ul>
          </fieldset>
          {sel.skipped_incomplete > 0 && (
            <p className="text-xs text-zinc-500">{sel.skipped_incomplete} result(s) were incomplete and are not shown.</p>
          )}
          {sel.replaces_username && (
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={confirmReplace} onChange={(e) => setConfirmReplace(e.target.checked)} />
              Replace the current connection (@{sel.replaces_username}). Drafts stay where they are.
            </label>
          )}
          <div className="flex gap-2">
            <button disabled={busy !== null || !handle || (!!sel.replaces_username && !confirmReplace)}
              className="btn btn-primary">
              {busy === "select" ? "Connecting…" : "Connect selected account"}
            </button>
            <button type="button" onClick={() => void cancelChoice()} disabled={busy !== null}
              className="btn">Cancel</button>
          </div>
          <p className="text-xs text-zinc-500">This choice expires at {new Date(sel.expires_at).toLocaleTimeString()}.</p>
        </form>
      )}

      {!sel && (
        <div className="flex flex-wrap gap-2">
          {can("connect") && (
            <button onClick={() => void connect()} disabled={busy !== null}
              className="btn btn-primary">
              {busy === "connect" ? "Opening consent…" : simulated ? "Connect simulated account" : "Connect"}
            </button>
          )}
          {can("reconnect") && (
            <button onClick={() => void connect()} disabled={busy !== null}
              className="btn">
              {busy === "connect" ? "Opening consent…" : "Reconnect"}
            </button>
          )}
          {can("check") && (
            <button onClick={() => void check()} disabled={busy !== null}
              className="btn">
              {busy === "check" ? "Checking…" : "Check connection"}
            </button>
          )}
          {can("disconnect") && !confirmDisconnect && (
            <button onClick={() => setConfirmDisconnect(true)} disabled={busy !== null}
              className="btn btn-danger">Disconnect…</button>
          )}
        </div>
      )}

      {confirmDisconnect && conn && (
        <div role="alertdialog" aria-label="Confirm disconnect" className="space-y-3 rounded-xl border border-red-200 bg-red-50 p-4 text-sm">
          <p>Disconnect @{conn.username} from {client.name}? Stored credentials are deleted. Drafts are not moved or deleted.</p>
          <div className="flex gap-2">
            <button onClick={() => void disconnect()} disabled={busy !== null}
              className="btn border-red-700 bg-red-700 text-white hover:bg-red-800">
              {busy === "disconnect" ? "Disconnecting…" : "Yes, disconnect"}
            </button>
            <button onClick={() => setConfirmDisconnect(false)} disabled={busy !== null}
              className="btn">Keep connection</button>
          </div>
        </div>
      )}

      {status.allowed_actions.length === 0 && status.state !== "disabled" && (
        <p className="text-sm text-zinc-600" data-testid="role-note">
          Your role ({client.role}) can view this connection but not change it.
        </p>
      )}
      <p className="text-xs text-zinc-500">
        Connecting an account never schedules or publishes anything.{status.live_publishing_enabled ? " Posts you schedule to this account are published on Instagram." : " Publishing is switched off for now."}
      </p>
    </section>
  );
}
