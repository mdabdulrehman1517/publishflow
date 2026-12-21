"use client";

// Prompt 4: schedule / submit / approve / reschedule / cancel for one post. The destination shown is the
// one the server will bind; the operator confirms it explicitly. Nothing is sent: PENDING = saved only.
// Prompt 5: the background-dispatch state and the allowed time change come from the server.

import { useEffect, useRef, useState } from "react";
import DispatchState from "@/components/DispatchState";
import { StatusPill } from "@/components/ui";
import { api, ApiError, newIdempotencyKey, type Draft, type Membership } from "@/lib/api";
import type { ConnectionStatus } from "@/lib/instagram";
import { dayLabel, timeLabel } from "@/lib/posts";
import { livePublishing, modeBadge } from "@/lib/mode";
import { ambiguousOffsets, describeWhen, type Problem, type When } from "@/lib/schedule";

type Msg = { kind: "ok" | "err"; text: string; problems?: Problem[] };

export default function SchedulePanel({ draft, client, onChange, unsaved = false }: {
  draft: Draft; client: Membership; onChange: (d: Draft) => void;
  /** The composer has edits that are not saved: scheduling would use the last saved revision. */
  unsaved?: boolean;
}) {
  const canEdit = client.role === "editor" || client.role === "admin";
  const canApprove = client.role === "approver" || client.role === "admin";
  const [status, setStatus] = useState<ConnectionStatus | null>(null);
  const [when, setWhen] = useState<When>(() => draft.schedule
    ? { local_date: draft.schedule.local_date, local_time: draft.schedule.local_time, timezone: draft.schedule.timezone }
    : { local_date: "", local_time: "09:00", timezone: client.timezone });
  const [offsets, setOffsets] = useState<string[]>([]);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<Msg | null>(null);
  const epoch = useRef(0);
  const base = `/clients/${client.client_id}/drafts/${draft.id}`;

  useEffect(() => {
    const mine = ++epoch.current;
    api<ConnectionStatus>(`/clients/${client.client_id}/instagram`)
      .then((s) => { if (mine === epoch.current) setStatus(s); })
      .catch(() => { if (mine === epoch.current) setStatus(null); });
    return () => { epoch.current++; };  // client switch / unmount: ignore late answers
  }, [client.client_id]);

  const conn = status?.state === "connected" || status?.state === "temporarily_unavailable" ? status.connection : null;
  const schedulable = !!conn && (conn.simulated ? status?.provider_mode === "simulated"
    : status?.provider_mode === "live" && status.live_publishing_enabled);
  const real = !!conn && !conn.simulated;
  // Server-rendered when available (it knows the dispatch-held statuses too); Prompt 4 rule otherwise.
  const scheduled = draft.dispatch ? draft.dispatch.allowed.includes("change_time")
    : draft.status === "PENDING" || draft.status === "AWAITING_APPROVAL";

  async function run(path: string, body: unknown, done: string) {
    const mine = epoch.current;
    setBusy(true);
    setMsg(null);
    try {
      const d = await api<Draft>(`${base}/${path}`, { method: "POST", body, idempotencyKey: newIdempotencyKey() });
      if (mine !== epoch.current) return;
      onChange(d);
      setOffsets([]);
      setConfirmed(false);
      setMsg({ kind: "ok", text: done });
    } catch (e) {
      if (mine !== epoch.current) return;
      if (e instanceof ApiError) {
        const problems = (e.details?.problems as Problem[] | undefined) ?? [];
        setOffsets(ambiguousOffsets(problems.find((p) => p.code === "ambiguous_local_time")));
        setMsg({ kind: "err", text: e.message, problems });
      } else {
        setMsg({ kind: "err", text: "Could not reach the server. Nothing was changed; try again." });
      }
    } finally {
      if (mine === epoch.current) setBusy(false);
    }
  }

  const timeBody = () => ({
    expected_version: draft.version,
    when: { ...when, ...(when.utc_offset ? { utc_offset: when.utc_offset } : {}) },
    destination: { connection_id: conn!.id, connection_generation: conn!.generation },
  });

  return (
    <section className="card p-5 text-sm" data-testid="schedule-panel">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="flex-1 font-semibold">Schedule</h2>
        <StatusPill status={draft.status} />
        <span data-testid="sim-only" className="pill bg-amber-50 text-amber-900">{modeBadge()}</span>
      </div>
      {draft.schedule ? (
        <div className="mt-3 rounded-lg bg-zinc-50 p-3" data-testid="saved-schedule">
          <p className="text-xs text-zinc-500">{draft.status === "PENDING" ? "Saved schedule" : draft.status === "AWAITING_APPROVAL" ? "Awaiting approval" : "Last schedule"}</p>
          <p className="text-base font-semibold">{dayLabel(draft.schedule.local_date)} at {timeLabel(draft.schedule.local_time)}</p>
          <p className="text-xs text-zinc-500">{describeWhen(draft.schedule)}</p>
          {draft.destination && (
            <p className="mt-1.5 text-xs text-zinc-600">To <strong>@{draft.destination.handle ?? "?"}</strong> ({draft.destination.environment}, connection generation {draft.destination.connection_generation}{draft.destination.current ? "" : ", no longer connected"})</p>
          )}
        </div>
      ) : (
        <p className="mt-2 text-zinc-600">Not scheduled. Drafts never need an Instagram account.</p>
      )}
      {draft.dispatch && draft.status !== "DRAFT" && (
        <div className="mt-3">
          <DispatchState view={draft.dispatch} timeZone={client.timezone}
            reconcile={{ clientId: client.client_id, draftId: draft.id, version: draft.version,
              onDone: () => { void api<Draft>(base).then(onChange).catch(() => undefined); } }} />
        </div>
      )}

      {canEdit && (draft.status === "DRAFT" || scheduled) && (
        <div className="mt-4 space-y-3 border-t border-zinc-100 pt-4">
          <div className="grid grid-cols-2 gap-3">
            <label className="field">Date
              <input type="date" aria-label="Schedule date" value={when.local_date} onChange={(e) => setWhen({ ...when, local_date: e.target.value })}
                className="input" />
            </label>
            <label className="field">Time
              <input type="time" aria-label="Schedule time" value={when.local_time} onChange={(e) => setWhen({ ...when, local_time: e.target.value })}
                className="input" />
            </label>
            <label className="field col-span-2">Time zone (IANA)
              <input list="iana-zones" aria-label="Time zone" value={when.timezone} onChange={(e) => setWhen({ ...when, timezone: e.target.value, utc_offset: undefined })}
                className="input" />
            </label>
            <datalist id="iana-zones">{Intl.supportedValuesOf("timeZone").map((z) => <option key={z} value={z} />)}</datalist>
            {offsets.length > 0 && (
              <label className="field col-span-2">This time happens twice: which one?
                <select aria-label="UTC offset" value={when.utc_offset ?? ""} onChange={(e) => setWhen({ ...when, utc_offset: e.target.value || undefined })}
                  className="input">
                  <option value="">Choose…</option>
                  {offsets.map((o) => <option key={o} value={o}>UTC{o}</option>)}
                </select>
              </label>
            )}
          </div>
          {schedulable ? (
            <label className="flex items-start gap-2 rounded-lg border border-zinc-200 p-3" data-testid="destination-confirm">
              <input type="checkbox" className="mt-0.5 accent-brand-600" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
              <span>Destination: <strong>@{conn!.username}</strong><span className="block text-xs text-zinc-500">{real ? "Real Instagram account: the post is published there at the chosen time" : "Simulated account"}, connection generation {conn!.generation}. Tick to confirm.</span></span>
            </label>
          ) : (
            <p className="rounded-lg bg-amber-50 p-3 text-amber-900" data-testid="no-destination">
              {status?.state === "reconnect_required"
                ? "The account needs to be reconnected under Connected Accounts before you can schedule; drafts stay available."
                : real ? "Real publishing is switched off on this server, so nothing can be scheduled to this account yet. Drafts stay available."
                : <>No {status?.provider_mode === "simulated" ? "simulated " : ""}account is connected. Connect one under Connected Accounts to schedule; drafts stay available.</>}
            </p>
          )}
          {unsaved && <p className="rounded-lg bg-amber-50 p-3 text-amber-900" data-testid="unsaved-note">You have unsaved changes. Save them first; scheduling uses the last saved revision.</p>}
          <div className="flex flex-wrap gap-2">
            {draft.status === "DRAFT" && (
              <button disabled={busy || unsaved || !schedulable || !confirmed || !when.local_date}
                onClick={() => void run(client.requires_approval ? "submit" : "schedule", timeBody(),
                  client.requires_approval ? "Submitted for approval." : livePublishing() ? "Scheduled. The post is published on Instagram at that time." : "Saved as PENDING (a saved schedule; nothing is sent).")}
                className="btn btn-primary">
                {client.requires_approval ? "Submit for approval" : "Schedule"}
              </button>
            )}
            {scheduled && (
              <button disabled={busy || unsaved || !schedulable || !confirmed || !when.local_date}
                onClick={() => void run("reschedule", timeBody(), "Rescheduled. Any earlier approval no longer applies.")}
                className="btn btn-primary">Reschedule</button>
            )}
            {draft.status !== "CANCELLED" && draft.allowed_actions.includes("cancel") && (
              <button disabled={busy} onClick={() => void run("cancel", { expected_version: draft.version }, "Cancelled. History is kept.")}
                className="btn btn-danger">Cancel post</button>
            )}
          </div>
        </div>
      )}
      {/* Held posts (missed, needs review): only the ways out the server offers for this role and status. */}
      {draft.status !== "DRAFT" && !scheduled && (draft.allowed_actions.includes("cancel") || draft.allowed_actions.includes("reschedule")) && (
        <div className="mt-4 flex flex-wrap gap-2 border-t border-zinc-100 pt-4">
          {draft.allowed_actions.includes("reschedule") && (
            <button disabled={busy} className="btn btn-primary"
              onClick={() => void run("transitions", { action: "reschedule", expected_version: draft.version }, "Moved back to draft. Choose a new time.")}>
              Move back to draft
            </button>
          )}
          {draft.allowed_actions.includes("cancel") && (
            <button disabled={busy} className="btn btn-danger"
              onClick={() => void run("cancel", { expected_version: draft.version }, "Cancelled. History is kept.")}>Cancel post</button>
          )}
        </div>
      )}
      {canApprove && draft.status === "AWAITING_APPROVAL" && (
        <button disabled={busy} data-testid="approve"
          onClick={() => void run("approve", { expected_version: draft.version, revision_no: draft.revision }, `Approved revision ${draft.revision}.`)}
          className="btn btn-primary mt-3">Approve revision {draft.revision}</button>
      )}
      {msg && (
        <div role={msg.kind === "ok" ? "status" : "alert"} className={`mt-3 rounded-lg p-3 ${msg.kind === "ok" ? "bg-teal-50 text-teal-900" : "bg-red-50 text-red-800"}`}>
          {msg.text}
          {msg.problems && msg.problems.length > 0 && (
            <ul className="mt-1 list-disc pl-5">{msg.problems.map((p) => <li key={p.code + p.field}>{p.message} <em>{p.fix}</em></li>)}</ul>
          )}
        </div>
      )}
    </section>
  );
}
