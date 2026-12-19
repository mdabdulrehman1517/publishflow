// Prompt 5: one post's background-dispatch state, exactly as the server rendered it. Times are shown in
// the chosen zone, planned next to observed. There is no green "Published": nothing here publishes.

import { inZone, reasonText, toneClass, type DispatchView } from "@/lib/schedule";

export function DispatchBadge({ view }: { view: DispatchView }) {
  return (
    <span data-testid="dispatch-state" data-state={view.state} data-tone={view.tone}
      className={`rounded px-1.5 py-0.5 text-xs ${toneClass(view.tone)}`}>
      {view.label}
    </span>
  );
}

export default function DispatchState({ view, timeZone, compact = false }: {
  view: DispatchView; timeZone: string; compact?: boolean;
}) {
  const reason = reasonText(view.reason);
  const rows: [string, string | null, string | null][] = [
    ["Local preparation", view.prepare_at, view.prepared_at],
    ["Due (handoff gate)", view.due_at, view.handed_off_at],
  ];
  return (
    <div className="text-xs" data-testid="dispatch-view">
      <div className="flex flex-wrap items-center gap-2">
        <DispatchBadge view={view} />
        <span className="rounded bg-violet-50 px-1.5 py-0.5 text-violet-900">simulation · not published</span>
        {!view.dispatcher_enabled && <span className="text-stone-500">background dispatcher is off</span>}
      </div>
      {reason && <p className="mt-1 text-stone-700" data-testid="dispatch-reason">Why: {reason}</p>}
      {view.last_error_code && view.last_error_code !== view.reason && (
        <p className="mt-1 text-stone-600" data-testid="dispatch-error">
          Last {view.last_step?.toLowerCase() ?? "step"} result: <code>{view.last_error_code}</code>
          {view.attempts > 0 && <> · attempts {view.attempts}</>}
          {view.retry_at && <> · next try {inZone(view.retry_at, timeZone)}</>}
        </p>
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
