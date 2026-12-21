"use client";

// Prompt 4: schedule / submit / approve / reschedule / cancel for one post. The destination shown is the
// one the server will bind; the operator confirms it explicitly. Nothing is sent: PENDING = saved only.
// Prompt 5: the background-dispatch state and the allowed time change come from the server.

import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import DispatchState from "@/components/DispatchState";
import { Alert, ConfirmDialog, StatusPill } from "@/components/ui";
import { api, ApiError, newIdempotencyKey, type Draft, type Membership } from "@/lib/api";
import type { ConnectionStatus } from "@/lib/instagram";
import { dayLabel, timeLabel } from "@/lib/posts";
import { livePublishing, modeBadge } from "@/lib/mode";
import { ambiguousOffsets, describeWhen, type Problem, type When } from "@/lib/schedule";

type Msg = { kind: "ok" | "err"; text: string; problems?: Problem[] };

export default function SchedulePanel({ draft, client, onChange, unsaved = false, suggestedDate }: {
  draft: Draft; client: Membership; onChange: (d: Draft) => void;
  /** The composer has edits that are not saved: scheduling would use the last saved revision. */
  unsaved?: boolean;
  /** The calendar day this post was started from. Only fills in the date field; the person still confirms. */
  suggestedDate?: string;
}) {
  const canEdit = client.role === "editor" || client.role === "admin";
  const canApprove = client.role === "approver" || client.role === "admin";
  const [status, setStatus] = useState<ConnectionStatus | null>(null);
  const [when, setWhen] = useState<When>(() => draft.schedule
    ? { local_date: draft.schedule.local_date, local_time: draft.schedule.local_time, timezone: draft.schedule.timezone }
    : { local_date: suggestedDate ?? "", local_time: "09:00", timezone: client.timezone });
  const [offsets, setOffsets] = useState<string[]>([]);
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [cancelling, setCancelling] = useState(false);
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

  // The server compares connection generations: the same account connected again is a new destination to confirm.
  const destinationNote = !draft.destination || draft.destination.current ? ""
    : conn && conn.username === draft.destination.handle ? (scheduled ? ". The account was connected again since: reschedule to confirm it." : "")
    : ", no longer connected";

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

  const zones = useMemo(() => [...new Set([client.timezone, when.timezone, "UTC", ...Intl.supportedValuesOf("timeZone")])], [client.timezone, when.timezone]);
  const cancel = () => { setCancelling(false); void run("cancel", { expected_version: draft.version }, "Cancelled. History is kept."); };
  // Said next to the button, so a disabled button is never a riddle.
  const missing = !schedulable || unsaved ? null : !when.local_date ? "Choose a date." : !confirmed ? "Tick the account to confirm where this goes." : null;

  const timeBody = () => ({
    expected_version: draft.version,
    when: { ...when, ...(when.utc_offset ? { utc_offset: when.utc_offset } : {}) },
    destination: { connection_id: conn!.id, connection_generation: conn!.generation },
  });

  return (
    <section data-testid="schedule-panel">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5">
        <h2 className="h2 flex-1">Schedule</h2>
        {!(draft.dispatch && draft.status !== "DRAFT") && <StatusPill status={draft.status} />}
      </div>
      <p data-testid="sim-only" className={`mt-0.5 text-xs ${livePublishing() ? "text-ok-ink" : "text-warn-ink"}`}>{modeBadge()}</p>
      {draft.schedule ? (
        <div className="mt-3" data-testid="saved-schedule">
          <p className="text-lg leading-7 font-[650] tracking-[-0.01em] tabular-nums">{dayLabel(draft.schedule.local_date)}, {timeLabel(draft.schedule.local_time)}</p>
          <p className="text-[13px] leading-[18px] text-muted" title={describeWhen(draft.schedule)}>
            {draft.schedule.timezone.replaceAll("_", " ")} (UTC{draft.schedule.utc_offset}){draft.destination && <> · to <strong className="font-semibold text-ink">@{draft.destination.handle ?? "unknown"}</strong>{destinationNote}</>}
          </p>
        </div>
      ) : (
        <p className="mt-3 text-muted">Not scheduled yet. This stays a draft until you pick a time.</p>
      )}
      {draft.dispatch && draft.status !== "DRAFT" && (
        <div className="mt-3">
          <DispatchState view={draft.dispatch} timeZone={client.timezone}
            extra={draft.schedule ? `${describeWhen(draft.schedule)}${draft.destination ? ` · ${draft.destination.environment} account, connection generation ${draft.destination.connection_generation}` : ""}` : undefined}
            reconcile={{ clientId: client.client_id, draftId: draft.id, version: draft.version,
              onDone: () => { void api<Draft>(base).then(onChange).catch(() => undefined); } }} />
        </div>
      )}

      {canEdit && (draft.status === "DRAFT" || scheduled) && (
        <div className="mt-5 space-y-4">
          <div className="grid grid-cols-2 gap-3">
            <label className="field">Date
              <input type="date" aria-label="Schedule date" value={when.local_date} onChange={(e) => setWhen({ ...when, local_date: e.target.value })} className="input" />
            </label>
            <label className="field">Time
              <input type="time" aria-label="Schedule time" value={when.local_time} onChange={(e) => setWhen({ ...when, local_time: e.target.value })} className="input" />
            </label>
            <label className="field col-span-2">Time zone
              <select aria-label="Time zone" value={when.timezone} onChange={(e) => setWhen({ ...when, timezone: e.target.value, utc_offset: undefined })} className="input w-full">
                {zones.map((z) => <option key={z} value={z}>{z.replaceAll("_", " ")}{z === client.timezone ? " (client)" : ""}</option>)}
              </select>
            </label>
            {offsets.length > 0 && (
              <label className="field col-span-2">The clocks change, so this time happens twice. Which one?
                <select aria-label="UTC offset" value={when.utc_offset ?? ""} onChange={(e) => setWhen({ ...when, utc_offset: e.target.value || undefined })} className="input">
                  <option value="">Choose…</option>
                  {offsets.map((o) => <option key={o} value={o}>UTC{o}</option>)}
                </select>
              </label>
            )}
          </div>
          {schedulable ? (
            <label className={`flex items-start gap-2.5 rounded-xl border p-3 transition-colors duration-150 ${confirmed ? "border-brand bg-selected" : "border-line-strong hover:bg-hover"}`} data-testid="destination-confirm">
              <input type="checkbox" className="mt-0.5" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
              <span className="min-w-0"><span className="block font-semibold break-words">Publish to @{conn!.username}</span>
                <span className="block text-xs leading-4 text-muted">{real ? "Real Instagram account. The post goes live there at this time." : "Simulated account. Nothing reaches Instagram."}</span></span>
            </label>
          ) : (
            <div className="rounded-xl bg-warn-soft p-3 text-warn-ink" data-testid="no-destination">
              {status?.state === "reconnect_required"
                ? "The Instagram account needs to be reconnected before you can schedule. Drafts stay available."
                : real ? "Real publishing is switched off on this server, so nothing can be scheduled to this account yet. Drafts stay available."
                : <>No {status?.provider_mode === "simulated" ? "simulated " : ""}account is connected, so nothing can be scheduled yet. Drafts stay available.</>}{" "}
              <Link href="/settings/instagram" className="font-bold underline underline-offset-2">Open connected accounts</Link>
            </div>
          )}
          {unsaved && <p className="rounded-xl bg-warn-soft p-3 text-warn-ink" data-testid="unsaved-note">Save your changes first. Scheduling uses the last saved version.</p>}
          <div className="flex flex-wrap items-center gap-2">
            {draft.status === "DRAFT" && (
              <button type="button" disabled={busy || unsaved || !schedulable || !confirmed || !when.local_date}
                onClick={() => void run(client.requires_approval ? "submit" : "schedule", timeBody(),
                  client.requires_approval ? "Submitted for approval." : livePublishing() ? "Scheduled. The post is published on Instagram at that time." : "Scheduled in practice mode. Nothing is sent to Instagram.")}
                className="btn btn-primary flex-1">
                {client.requires_approval ? "Submit for approval" : "Schedule"}
              </button>
            )}
            {scheduled && (
              <button type="button" disabled={busy || unsaved || !schedulable || !confirmed || !when.local_date}
                onClick={() => void run("reschedule", timeBody(), "Rescheduled. Any earlier approval no longer applies.")}
                className="btn btn-primary flex-1">Reschedule</button>
            )}
            {draft.status !== "CANCELLED" && draft.allowed_actions.includes("cancel") && (
              <button type="button" disabled={busy} onClick={() => setCancelling(true)} className="btn btn-danger">Cancel post</button>
            )}
          </div>
          {missing && <p className="hint">{missing}</p>}
        </div>
      )}
      {/* Held posts (missed, needs review): only the ways out the server offers for this role and status. */}
      {draft.status !== "DRAFT" && !scheduled && (draft.allowed_actions.includes("cancel") || draft.allowed_actions.includes("reschedule")) && (
        <div className="mt-4 flex flex-wrap gap-2">
          {draft.allowed_actions.includes("reschedule") && (
            <button type="button" disabled={busy} className="btn btn-primary"
              onClick={() => void run("transitions", { action: "reschedule", expected_version: draft.version }, "Moved back to draft. Choose a new time.")}>
              Move back to draft
            </button>
          )}
          {draft.allowed_actions.includes("cancel") && <button type="button" disabled={busy} className="btn btn-danger" onClick={() => setCancelling(true)}>Cancel post</button>}
        </div>
      )}
      {canApprove && draft.status === "AWAITING_APPROVAL" && (
        <button type="button" disabled={busy} data-testid="approve"
          onClick={() => void run("approve", { expected_version: draft.version, revision_no: draft.revision }, `Approved revision ${draft.revision}.`)}
          className="btn btn-primary mt-4 w-full">Approve revision {draft.revision}</button>
      )}
      {msg && (
        <Alert tone={msg.kind === "ok" ? "ok" : "error"} className="mt-4">
          {msg.text}
          {msg.problems && msg.problems.length > 0 && (
            <ul className="mt-1 list-disc pl-4">{msg.problems.map((p) => <li key={p.code + p.field}>{p.message} {p.fix}</li>)}</ul>
          )}
        </Alert>
      )}
      {cancelling && (
        <ConfirmDialog title="Cancel this post?" confirm="Yes, cancel it" cancel="Keep it" onConfirm={cancel} onCancel={() => setCancelling(false)}>
          It will not be published{draft.schedule ? ` on ${dayLabel(draft.schedule.local_date)}` : ""}. The post and its history stay in your list.
        </ConfirmDialog>
      )}
    </section>
  );
}
