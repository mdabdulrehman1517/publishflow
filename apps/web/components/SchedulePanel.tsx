"use client";

// Prompt 4: schedule / submit / approve / reschedule / cancel for one post. The destination shown is the
// one the server will bind; the operator confirms it explicitly. Nothing is sent: PENDING = saved only.
// Prompt 5: the background-dispatch state and the allowed time change come from the server.

import { useEffect, useRef, useState } from "react";
import DispatchState from "@/components/DispatchState";
import { api, ApiError, newIdempotencyKey, type Draft, type Membership } from "@/lib/api";
import type { ConnectionStatus } from "@/lib/instagram";
import { ambiguousOffsets, describeWhen, SIM_BADGE, type Problem, type When } from "@/lib/schedule";

type Msg = { kind: "ok" | "err"; text: string; problems?: Problem[] };

export default function SchedulePanel({ draft, client, onChange }: {
  draft: Draft; client: Membership; onChange: (d: Draft) => void;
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
  const schedulable = !!conn && conn.simulated && status?.provider_mode === "simulated";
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
    <section className="mt-6 rounded border border-stone-200 bg-white p-3 text-sm" data-testid="schedule-panel">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="font-semibold">Schedule</h2>
        <span data-testid="sim-only" className="rounded bg-violet-100 px-2 py-0.5 text-xs font-medium text-violet-900">{SIM_BADGE}</span>
      </div>
      {draft.schedule ? (
        <p className="mt-2" data-testid="saved-schedule">
          <strong>{draft.status === "PENDING" ? "Saved schedule" : draft.status === "AWAITING_APPROVAL" ? "Awaiting approval" : "Last schedule"}:</strong>{" "}
          {describeWhen(draft.schedule)}
          {draft.destination && <> · to <strong>@{draft.destination.handle ?? "?"}</strong> ({draft.destination.environment}, connection generation {draft.destination.connection_generation}{draft.destination.current ? "" : ", no longer connected"})</>}
          <span className="block text-xs text-stone-500">PENDING means a saved schedule only. Nothing is sent to Instagram.</span>
        </p>
      ) : (
        <p className="mt-2 text-stone-600">Not scheduled. Drafts never need an Instagram account.</p>
      )}
      {draft.dispatch && draft.status !== "DRAFT" && (
        <div className="mt-2">
          <DispatchState view={draft.dispatch} timeZone={client.timezone}
            reconcile={{ clientId: client.client_id, draftId: draft.id, version: draft.version,
              onDone: () => { void api<Draft>(base).then(onChange).catch(() => undefined); } }} />
        </div>
      )}

      {canEdit && (draft.status === "DRAFT" || scheduled) && (
        <div className="mt-3 space-y-2">
          <div className="flex flex-wrap gap-2">
            <label className="flex flex-col text-xs">Date
              <input type="date" aria-label="Schedule date" value={when.local_date} onChange={(e) => setWhen({ ...when, local_date: e.target.value })}
                className="rounded border border-stone-300 px-2 py-1 text-sm" />
            </label>
            <label className="flex flex-col text-xs">Time
              <input type="time" aria-label="Schedule time" value={when.local_time} onChange={(e) => setWhen({ ...when, local_time: e.target.value })}
                className="rounded border border-stone-300 px-2 py-1 text-sm" />
            </label>
            <label className="flex flex-col text-xs">Time zone (IANA)
              <input aria-label="Time zone" value={when.timezone} onChange={(e) => setWhen({ ...when, timezone: e.target.value, utc_offset: undefined })}
                className="rounded border border-stone-300 px-2 py-1 text-sm" />
            </label>
            {offsets.length > 0 && (
              <label className="flex flex-col text-xs">This time happens twice: which one?
                <select aria-label="UTC offset" value={when.utc_offset ?? ""} onChange={(e) => setWhen({ ...when, utc_offset: e.target.value || undefined })}
                  className="rounded border border-stone-300 px-2 py-1 text-sm">
                  <option value="">Choose…</option>
                  {offsets.map((o) => <option key={o} value={o}>UTC{o}</option>)}
                </select>
              </label>
            )}
          </div>
          {schedulable ? (
            <label className="flex items-center gap-2" data-testid="destination-confirm">
              <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
              Destination: <strong>@{conn!.username}</strong> (simulated account, connection generation {conn!.generation})
            </label>
          ) : (
            <p className="text-amber-800" data-testid="no-destination">
              No simulated account is connected{status?.provider_mode === "disabled" ? " (provider disabled)" : ""}. Connect one under Instagram settings to schedule; drafts stay available.
            </p>
          )}
          <div className="flex flex-wrap gap-2">
            {draft.status === "DRAFT" && (
              <button disabled={busy || !schedulable || !confirmed || !when.local_date}
                onClick={() => void run(client.requires_approval ? "submit" : "schedule", timeBody(),
                  client.requires_approval ? "Submitted for approval." : "Saved as PENDING (a saved schedule; nothing is sent).")}
                className="rounded bg-stone-900 px-3 py-1.5 text-white disabled:opacity-40">
                {client.requires_approval ? "Submit for approval" : "Schedule"}
              </button>
            )}
            {scheduled && (
              <button disabled={busy || !schedulable || !confirmed || !when.local_date}
                onClick={() => void run("reschedule", timeBody(), "Rescheduled. Any earlier approval no longer applies.")}
                className="rounded border border-stone-400 px-3 py-1.5 disabled:opacity-40">Reschedule</button>
            )}
            {draft.status !== "CANCELLED" && draft.allowed_actions.includes("cancel") && (
              <button disabled={busy} onClick={() => void run("cancel", { expected_version: draft.version }, "Cancelled. History is kept.")}
                className="rounded border border-red-300 px-3 py-1.5 text-red-800 disabled:opacity-40">Cancel post</button>
            )}
          </div>
        </div>
      )}
      {canApprove && draft.status === "AWAITING_APPROVAL" && (
        <button disabled={busy} data-testid="approve"
          onClick={() => void run("approve", { expected_version: draft.version, revision_no: draft.revision }, `Approved revision ${draft.revision}.`)}
          className="mt-3 rounded bg-green-800 px-3 py-1.5 text-white disabled:opacity-40">Approve revision {draft.revision}</button>
      )}
      {msg && (
        <div role={msg.kind === "ok" ? "status" : "alert"} className={msg.kind === "ok" ? "mt-2 text-green-800" : "mt-2 text-red-700"}>
          {msg.text}
          {msg.problems && msg.problems.length > 0 && (
            <ul className="mt-1 list-disc pl-5">{msg.problems.map((p) => <li key={p.code + p.field}>{p.message} <em>{p.fix}</em></li>)}</ul>
          )}
        </div>
      )}
    </section>
  );
}
