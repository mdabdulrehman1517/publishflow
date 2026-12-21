"use client";

// One post's background-dispatch state, exactly as the server rendered it. The first lines answer "what
// happened, and why"; planned and observed times, containers and codes are one step away under "Technical
// details". Simulated publications carry the fixed "simulation · no real Instagram post" badge; a live post
// is "published" only once Instagram confirmed it.

import { useState } from "react";
import { Icon, Tag } from "@/components/ui";
import { api, errorText } from "@/lib/api";
import { inZone, reasonText, stageText, whenIn, type DispatchView } from "@/lib/schedule";

export function DispatchBadge({ view }: { view: DispatchView }) {
  return <Tag tone={view.tone} data-testid="dispatch-state" data-state={view.state} data-tone={view.tone} className="max-w-full whitespace-normal">{view.label.replace(": no real Instagram post", "")}</Tag>;  // said right beside it by the simulation note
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
      setMsg("Requested. The status is read again; nothing is sent twice.");
      onDone?.();
    } catch (e) {
      setMsg(errorText(e, "Could not request the check."));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2">
      <button type="button" disabled={busy} onClick={() => void go()} data-testid="reconcile-button" className="btn btn-sm">Check again (read-only)</button>
      {msg && <span role="status" data-testid="reconcile-message" className="text-muted">{msg}</span>}
    </div>
  );
}

export default function DispatchState({ view, timeZone, compact = false, extra, reconcile }: {
  view: DispatchView; timeZone: string; compact?: boolean;
  /** Shown with the step times under "Technical details". */
  extra?: string;
  /** Present only where the draft's id, client and version are known (list rows and the inspector). */
  reconcile?: { clientId: string; draftId: string; version: number; onDone?: () => void };
}) {
  const reason = reasonText(view.reason ?? view.publish_reason ?? null);
  const real = !view.simulated;
  const publishing = !!view.publish_mode;
  const confirmed = view.tone === "success";
  const rows: [string, string | null, string | null][] = [
    ["Preparation", view.prepare_at, view.prepared_at],
    ["Due", view.due_at, view.handed_off_at],
  ];
  if (view.missed_at) rows.push(["Deadline", view.deadline_at, view.missed_at]);
  return (
    <div className="text-[13px] leading-[18px]" data-testid="dispatch-view">
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
        <DispatchBadge view={view} />
        <span data-testid="simulation-badge" className="text-xs text-muted">
          {real ? (confirmed ? "published on Instagram" : "Instagram · not published yet") : publishing ? "simulation · no real Instagram post" : "simulation · not published"}
        </span>
        {!view.dispatcher_enabled && <span className="text-xs text-muted">· the publishing service is off</span>}
      </div>
      {reason && <p className="mt-1.5" data-testid="dispatch-reason">{reason}.</p>}
      {confirmed && (
        <p className="mt-1.5 text-muted" data-testid="publish-confirmed">
          {real ? "Confirmed by Instagram" : "Confirmed in the simulator"} {whenIn(view.published_at ?? view.publish_confirmed_at ?? null, timeZone)}
          {view.provider_media_id ? <span className="text-subtle"> · {real ? "media id" : "simulated id"} <span className="break-all">{view.provider_media_id}</span></span> : " · id not yet available"}
          {real && view.permalink?.startsWith("https://www.instagram.com/") && (
            <> · <a href={view.permalink} target="_blank" rel="noopener noreferrer" className="link" data-testid="permalink">View on Instagram</a></>
          )}
        </p>
      )}
      {view.can_reconcile && (
        <>
          <p className="mt-1.5 text-muted" data-testid="reconcile-budget">Read-only checks used: {view.reconcile_reads ?? 0} of {view.reconcile_budget ?? 0}</p>
          {reconcile && <ReconcileButton {...reconcile} />}
        </>
      )}
      {!compact && (
        <details className="mt-1.5">
          <summary className="inline-flex min-h-6 items-center gap-1 rounded-md text-xs font-semibold text-muted hover:text-ink pointer-coarse:min-h-11"><Icon name="right" className="chevron size-3.5" />Technical details</summary>
          <div className="mt-1 space-y-1.5 rounded-xl bg-sunken p-3 text-xs leading-[18px] text-muted">
            <div className="overflow-x-auto">
              <table className="w-full text-left tabular-nums" data-testid="dispatch-times">
                <thead><tr>{["Step", "Planned", "Observed"].map((h) => <th key={h} scope="col" className="pr-3 pb-1 font-semibold">{h}</th>)}</tr></thead>
                <tbody>
                  {rows.map(([name, planned, observed]) => (
                    <tr key={name}><th scope="row" className="pr-3 font-normal">{name}</th><td className="pr-3 whitespace-nowrap text-ink">{inZone(planned, timeZone)}</td>
                      <td className="whitespace-nowrap text-ink">{inZone(observed, timeZone)}</td></tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p>Times in {timeZone}.</p>
            {extra && <p className="break-words">{extra}</p>}
            {publishing && view.publish_stage && <p data-testid="publish-stage">Stage: {stageText(view.publish_stage)}</p>}
            {publishing && !real && (view.containers?.length ?? 0) > 0 && (
              <p data-testid="publish-containers">
                Containers (simulated): {view.containers!.map((c) => `${c.ordinal === 0 ? "parent" : `item ${c.ordinal}`} ${c.status.toLowerCase()}${c.build > 1 ? ` (build ${c.build})` : ""}`).join(" · ")}
              </p>
            )}
            {publishing && !real && view.intent && (
              <p data-testid="publish-intent">Final intent {view.intent.status.toLowerCase()} at {inZone(view.intent.committed_at, timeZone)}{view.intent.outcome_code && ` · ${view.intent.outcome_code}`}</p>
            )}
            {view.last_error_code && view.last_error_code !== view.reason && (
              <p data-testid="dispatch-error">
                Last {view.last_step?.toLowerCase() ?? "step"} result: {view.last_error_code}
                {view.attempts > 0 && ` · attempts ${view.attempts}`}{view.retry_at && ` · next try ${inZone(view.retry_at, timeZone)}`}
              </p>
            )}
            {view.next_action && !real && <p>Next: {view.next_action.toLowerCase()}{view.next_action_at ? ` at ${inZone(view.next_action_at, timeZone)}` : ""}</p>}
          </div>
        </details>
      )}
    </div>
  );
}
