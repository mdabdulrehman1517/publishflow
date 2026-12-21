"use client";

// One post's background-dispatch state, exactly as the server rendered it. Times are shown in the chosen
// zone, planned next to observed. Prompt 6: a post authorized to publish shows its simulated containers,
// the final intent and the read-only reconcile action. Every publish state carries the same fixed
// "simulation · no real Instagram post" badge: nothing here ever talks to Instagram.

import { useState } from "react";
import { api, ApiError } from "@/lib/api";
import { inZone, reasonText, stageText, toneClass, type DispatchView } from "@/lib/schedule";

export function DispatchBadge({ view }: { view: DispatchView }) {
  return (
    <span data-testid="dispatch-state" data-state={view.state} data-tone={view.tone}
      className={`rounded px-1.5 py-0.5 text-xs ${toneClass(view.tone)}`}>
      {view.label}
    </span>
  );
}

/** The read-only reconcile request (UNKNOWN_PUBLISH / PUBLISHED_ID_PENDING only; admins only). It asks the
 *  dispatcher for more READS of the exact container. It cannot publish, retry or assert an outcome. */
function ReconcileButton({ clientId, draftId, version, onDone }: {
  clientId: string; draftId: string; version: number; onDone?: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  async function go() {
    setBusy(true);
    setMsg(null);
    try {
      await api(`/clients/${clientId}/drafts/${draftId}/reconcile`, {
        method: "POST", body: { expected_version: version, note: "operator requested read-only checks" },
      });
      setMsg("Requested: the dispatcher will read the simulated container again. Nothing is re-sent.");
      onDone?.();
    } catch (e) {
      setMsg(e instanceof ApiError ? e.message : "Could not request the check.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="mt-1">
      <button disabled={busy} onClick={() => void go()} data-testid="reconcile-button"
        className="rounded border border-stone-400 px-2 py-0.5 disabled:opacity-40">
        Check again (read-only)
      </button>
      {msg && <span role="status" data-testid="reconcile-message" className="ml-2 text-stone-700">{msg}</span>}
    </div>
  );
}

export default function DispatchState({ view, timeZone, compact = false, reconcile }: {
  view: DispatchView; timeZone: string; compact?: boolean;
  /** Present only where the draft's id, client and version are known (list rows and the inspector). */
  reconcile?: { clientId: string; draftId: string; version: number; onDone?: () => void };
}) {
  const reason = reasonText(view.reason ?? view.publish_reason ?? null);
  const publishing = view.publish_mode === "simulated";
  const confirmed = view.tone === "success";
  const rows: [string, string | null, string | null][] = [
    ["Local preparation", view.prepare_at, view.prepared_at],
    ["Due (handoff gate)", view.due_at, view.handed_off_at],
  ];
  return (
    <div className="text-xs" data-testid="dispatch-view">
      <div className="flex flex-wrap items-center gap-2">
        <DispatchBadge view={view} />
        <span data-testid="simulation-badge" className="rounded bg-violet-50 px-1.5 py-0.5 text-violet-900">
          {publishing ? "simulation · no real Instagram post" : "simulation · not published"}
        </span>
        {!view.dispatcher_enabled && <span className="text-stone-500">background dispatcher is off</span>}
      </div>
      {reason && <p className="mt-1 text-stone-700" data-testid="dispatch-reason">Why: {reason}</p>}
      {publishing && view.publish_stage && (
        <p className="mt-1 text-stone-600" data-testid="publish-stage">Stage: {stageText(view.publish_stage)}</p>
      )}
      {view.last_error_code && view.last_error_code !== view.reason && (
        <p className="mt-1 text-stone-600" data-testid="dispatch-error">
          Last {view.last_step?.toLowerCase() ?? "step"} result: <code>{view.last_error_code}</code>
          {view.attempts > 0 && <> · attempts {view.attempts}</>}
          {view.retry_at && <> · next try {inZone(view.retry_at, timeZone)}</>}
        </p>
      )}
      {publishing && !compact && (view.containers?.length ?? 0) > 0 && (
        <p className="mt-1 text-stone-600" data-testid="publish-containers">
          Containers (simulated):{" "}
          {view.containers!.map((c) => `${c.ordinal === 0 ? "parent" : `item ${c.ordinal}`} ${c.status.toLowerCase()}${c.build > 1 ? ` (build ${c.build})` : ""}`).join(" · ")}
        </p>
      )}
      {publishing && !compact && view.intent && (
        <p className="mt-1 text-stone-600" data-testid="publish-intent">
          Final intent {view.intent.status.toLowerCase()} at {inZone(view.intent.committed_at, timeZone)}
          {view.intent.outcome_code && <> · <code>{view.intent.outcome_code}</code></>}
        </p>
      )}
      {confirmed && (
        <p className="mt-1 text-teal-900" data-testid="publish-confirmed">
          Confirmed in the simulator {inZone(view.published_at ?? view.publish_confirmed_at ?? null, timeZone)}
          {view.provider_media_id ? <> · simulated id <code>{view.provider_media_id}</code></> : <> · id not yet available</>}
        </p>
      )}
      {view.can_reconcile && (
        <>
          <p className="mt-1 text-stone-600" data-testid="reconcile-budget">
            Read-only checks used: {view.reconcile_reads ?? 0} of {view.reconcile_budget ?? 0}
          </p>
          {reconcile && <ReconcileButton {...reconcile} />}
        </>
      )}
      {!compact && (
        <table className="mt-1 text-left" data-testid="dispatch-times">
          <thead><tr className="text-stone-500"><th className="pr-3 font-normal">Step</th><th className="pr-3 font-normal">Planned ({timeZone})</th><th className="font-normal">Observed</th></tr></thead>
          <tbody>
            {rows.map(([name, planned, observed]) => (
              <tr key={name}><td className="pr-3">{name}</td><td className="pr-3 font-mono">{inZone(planned, timeZone)}</td>
                <td className="font-mono">{observed ? inZone(observed, timeZone) : "—"}</td></tr>
            ))}
            {view.missed_at && <tr><td className="pr-3">Missed</td><td className="pr-3 font-mono">{inZone(view.deadline_at, timeZone)}</td>
              <td className="font-mono">{inZone(view.missed_at, timeZone)}</td></tr>}
          </tbody>
        </table>
      )}
      {view.next_action && (
        <p className="mt-1 text-stone-600">Next: {view.next_action.toLowerCase()}{view.next_action_at ? ` at ${inZone(view.next_action_at, timeZone)}` : ""}</p>
      )}
    </div>
  );
}
