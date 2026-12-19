"use client";

// Prompt 4: monthly import wizard. 1) template + CSV + media (each file its own bounded upload),
// 2) server preview (creates nothing) with per-row problems and in-page corrections, 3) explicit
// destination confirmation, 4) ONE commit whose key is kept until a receipt is seen, so a reload after
// an uncertain commit asks for the receipt with the same key instead of committing again.

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import AppShell, { useApp } from "@/components/AppShell";
import { api, ApiError, newIdempotencyKey } from "@/lib/api";
import { declaredType, formatBytes, putFile, type Upload } from "@/lib/media";
import {
  CSV_HEADER, OUTCOME_LABELS, pendingCommit, runBounded, SIM_BADGE, toCsv,
  type Batch, type Preview, type PreviewRow,
} from "@/lib/schedule";

const UPLOAD_CONCURRENCY = 3;
type FileState = { name: string; size: number; state: "waiting" | "uploading" | "verifying" | "ready" | "rejected" | "failed"; percent: number; assetId?: string; error?: string };
type Step = "select" | "review" | "done";

function Wizard() {
  const { client } = useApp();
  const cid = client.client_id;
  const canImport = client.role === "editor" || client.role === "admin";
  const alive = useRef(true);
  const [step, setStep] = useState<Step>("select");
  const [csvName, setCsvName] = useState<string | null>(null);
  const [csvText, setCsvText] = useState<string | null>(null);
  const [files, setFiles] = useState<FileState[]>([]);
  const [uploading, setUploading] = useState(false);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [rows, setRows] = useState<PreviewRow[]>([]);
  const [dis, setDis] = useState<Record<string, string>>({});
  const [editing, setEditing] = useState<Record<number, Record<string, string>>>({});
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ kind: "ok" | "err" | "warn"; text: string } | null>(null);
  const [batch, setBatch] = useState<Batch | null>(null);
  const [uncertain, setUncertain] = useState<string | null>(null);

  useEffect(() => {
    alive.current = true;
    const p = pendingCommit.get(sessionStorage, cid);
    if (p) void checkReceipt(p.key, true);  // recover after a reload during an uncertain commit
    return () => { alive.current = false; };  // client switch / navigation: ignore late responses
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cid]);

  const setFile = (i: number, patch: Partial<FileState>) => {
    if (alive.current) setFiles((prev) => prev.map((f, j) => (j === i ? { ...f, ...patch } : f)));
  };

  async function uploadAll(list: File[]) {
    const start = files.length;
    setFiles((prev) => [...prev, ...list.map((f) => ({ name: f.name, size: f.size, state: "waiting" as const, percent: 0 }))]);
    setUploading(true);
    await runBounded(list, UPLOAD_CONCURRENCY, async (file, k) => {
      const i = start + k;
      try {
        const u = await api<Upload>(`/clients/${cid}/media/uploads`, {
          method: "POST", body: { filename: file.name, content_type: declaredType(file.name, file.type), size: file.size, purpose: "CAROUSEL" },
        });
        if (!alive.current || !u.put) return;
        setFile(i, { state: "uploading" });
        await putFile(file, u.put, (sent, total) => setFile(i, { percent: (sent / total) * 100 })).promise;
        if (!alive.current) return;
        setFile(i, { state: "verifying", percent: 100 });
        let st = await api<Upload>(`/clients/${cid}/media/uploads/${u.upload_id}/complete`, { method: "POST" });
        for (let n = 0; alive.current && !["READY", "REJECTED", "FAILED", "EXPIRED", "CANCELLED"].includes(st.status) && n < 120; n++) {
          await new Promise((r) => setTimeout(r, Math.min(500 + n * 250, 3000)));
          st = await api<Upload>(`/clients/${cid}/media/uploads/${u.upload_id}`);
        }
        if (st.status === "READY" && st.asset) setFile(i, { state: "ready", assetId: st.asset.id });
        else setFile(i, { state: "rejected", error: st.error?.message ?? `Upload ${st.status.toLowerCase()}.` });
      } catch (e) {
        setFile(i, { state: "failed", error: e instanceof Error ? e.message : "Upload failed." });
      }
    });
    if (alive.current) setUploading(false);
  }

  async function runPreview(text: string | null = csvText) {
    if (!text) return;
    setBusy(true);
    setMsg(null);
    try {
      const assetIds = files.filter((f) => f.state === "ready" && f.assetId).map((f) => f.assetId!);
      const p = await api<Preview>(`/clients/${cid}/imports/previews`, {
        method: "POST", body: { csv_text: text, file_name: csvName, asset_ids: assetIds, disambiguation: dis },
      });
      let all = p.rows;
      if (p.rows_total > all.length) {
        const rest = await api<Preview>(`/clients/${cid}/imports/previews/${p.id}?limit=500`);
        all = rest.rows;
      }
      if (!alive.current) return;
      setPreview(p);
      setRows(all);
      setEditing({});
      setConfirmed(false);
      setStep("review");
    } catch (e) {
      if (!alive.current) return;
      setMsg({ kind: "err", text: e instanceof ApiError ? `${e.message}${e.details?.fix ? ` ${e.details.fix}` : ""}` : "Could not preview the file." });
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  function applyEdits() {
    const raw = rows.map((r) => editing[r.row] ?? r.raw);
    const text = toCsv(raw);
    setCsvText(text);
    void runPreview(text);  // a corrected file is a new explicit preview, never a silent change
  }

  async function checkReceipt(key: string, onLoad = false) {
    try {
      const b = await api<Batch>(`/clients/${cid}/imports/batches?idempotency_key=${encodeURIComponent(key)}`);
      if (!alive.current) return;
      pendingCommit.clear(sessionStorage, cid);
      setBatch(b);
      setUncertain(null);
      setStep("done");
      setMsg({ kind: "ok", text: onLoad ? "Recovered the receipt of your earlier commit." : "The commit had gone through; here is its receipt." });
    } catch (e) {
      if (!alive.current) return;
      if (e instanceof ApiError && e.status === 404) {
        setUncertain(key);
        setMsg({ kind: "warn", text: "No receipt for that commit yet: it did not go through. You can retry it safely with the same key." });
      } else {
        setUncertain(key);
        setMsg({ kind: "warn", text: "Still cannot reach the server. Nothing will be duplicated; check again in a moment." });
      }
    }
  }

  async function commit(existingKey?: string) {
    if (!preview) return;
    const saved = pendingCommit.get(sessionStorage, cid);
    const key = existingKey ?? (saved && saved.previewId === preview.id ? saved.key : newIdempotencyKey());
    pendingCommit.set(sessionStorage, cid, { key, previewId: preview.id, contentHash: preview.content_hash, startedAt: new Date().toISOString() });
    setBusy(true);
    setMsg(null);
    try {
      const b = await api<Batch>(`/clients/${cid}/imports/commits`, {
        method: "POST", idempotencyKey: key,
        body: { preview_id: preview.id, content_hash: preview.content_hash,
          destination: { connection_id: preview.destination.connection_id, connection_generation: preview.destination.connection_generation } },
      });
      if (!alive.current) return;
      pendingCommit.clear(sessionStorage, cid);
      setBatch(b);
      setStep("done");
      setMsg({ kind: "ok", text: "Scheduled. These are saved schedules only; nothing is sent." });
    } catch (e) {
      if (!alive.current) return;
      if (e instanceof ApiError) {
        pendingCommit.clear(sessionStorage, cid);  // a definite answer: nothing was written
        const reason = (e.details?.reason as string | undefined) ?? e.code;
        setMsg({ kind: "err", text: `${e.message} (${reason})` });
      } else {
        setUncertain(key);  // the answer was lost: never commit blindly again, ask for the receipt
        setMsg({ kind: "warn", text: "The connection dropped before the answer arrived. Check the result before doing anything else." });
      }
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  const ambiguous = rows.flatMap((r) => r.problems.filter((p) => p.code === "ambiguous_asset_name").map((p) => ({ row: r, p })));

  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="text-lg font-semibold">Import a month</h1>
        <span data-testid="sim-only" className="rounded bg-violet-100 px-2 py-0.5 text-xs font-medium text-violet-900">{SIM_BADGE}</span>
      </div>
      {!canImport && <p className="mt-2 text-sm text-stone-600">Your role can view imports but not create them.</p>}
      {msg && <p role={msg.kind === "ok" ? "status" : "alert"} data-testid="import-msg"
        className={`mt-3 text-sm ${msg.kind === "ok" ? "text-green-800" : msg.kind === "warn" ? "text-amber-800" : "text-red-700"}`}>{msg.text}</p>}
      {uncertain && (
        <div className="mt-2 flex gap-2 text-sm">
          <button onClick={() => void checkReceipt(uncertain)} className="rounded border px-2 py-1" data-testid="check-receipt">Check result</button>
          <button onClick={() => void commit(uncertain)} className="rounded border px-2 py-1">Retry with the same key</button>
        </div>
      )}

      {step === "select" && canImport && (
        <section className="mt-4 space-y-3 text-sm">
          <p>1. <a className="underline" href={`/api/clients/${cid}/imports/template.csv`} download data-testid="template-link">Download the CSV template</a>{" "}
            (columns: <code className="text-xs">{CSV_HEADER.join(", ")}</code>). Name each file exactly as uploaded; separate carousel files with |.</p>
          <label className="block">2. CSV file:{" "}
            <input type="file" accept=".csv,text/csv" data-testid="csv-input" onChange={async (e) => {
              const f = e.target.files?.[0];
              if (!f) return;
              setCsvName(f.name);
              setCsvText(await f.text());
            }} />
          </label>
          <label className="block">3. Media files (each uploads on its own, {UPLOAD_CONCURRENCY} at a time):{" "}
            <input type="file" multiple accept="image/jpeg,image/png,video/mp4,video/quicktime" data-testid="media-input"
              onChange={(e) => { if (e.target.files?.length) void uploadAll(Array.from(e.target.files)); e.target.value = ""; }} />
          </label>
          {files.length > 0 && (
            <ul className="rounded border border-stone-200 bg-white text-xs" data-testid="import-files">
              {files.map((f, i) => (
                <li key={i} className="flex gap-2 px-2 py-0.5" data-state={f.state}>
                  <span className="flex-1 truncate">{f.name}</span><span>{formatBytes(f.size)}</span>
                  <span>{f.state === "uploading" ? `${Math.round(f.percent)}%` : f.state}{f.error ? `: ${f.error}` : ""}</span>
                </li>
              ))}
            </ul>
          )}
          <button disabled={!csvText || uploading || busy} onClick={() => void runPreview()} data-testid="preview-btn"
            className="rounded bg-stone-900 px-3 py-1.5 text-white disabled:opacity-40">4. Preview (creates nothing)</button>
        </section>
      )}

      {step === "review" && preview && (
        <section className="mt-4 space-y-3 text-sm" data-testid="preview">
          <p data-testid="preview-counts">
            {preview.counts.rows} rows · {preview.counts.create} to schedule · {preview.counts.unchanged} unchanged ·{" "}
            {preview.counts.kept_cancelled + preview.counts.kept_edited} kept · <strong>{preview.counts.errors} with errors</strong> ·{" "}
            {preview.counts.warnings} with warnings · posts created so far: {preview.posts_created}
          </p>
          {preview.counts.errors > 0 && (
            <p><a className="underline" href={`/api/clients/${cid}/imports/previews/${preview.id}/errors.csv`} download>Download problems (CSV)</a></p>
          )}
          {ambiguous.map(({ row, p }) => (
            <label key={`${row.row}${p.field}`} className="block">Row {row.row}: which “{row.media.find((m) => `asset_names[${m.position}]` === p.field)?.name}”?{" "}
              <select onChange={(e) => setDis({ ...dis, [row.media.find((m) => `asset_names[${m.position}]` === p.field)!.name]: e.target.value })}>
                <option value="">Choose…</option>
                {(p.options as { asset_id: string; byte_size: number; created_at: string }[]).map((o) => (
                  <option key={o.asset_id} value={o.asset_id}>{formatBytes(o.byte_size)} uploaded {o.created_at}</option>
                ))}
              </select>
            </label>
          ))}
          <div className="max-h-[32rem] overflow-auto rounded border border-stone-200 bg-white">
            <table className="w-full text-xs" data-testid="preview-table">
              <thead className="sticky top-0 bg-stone-100 text-left">
                <tr><th className="p-1">Row</th><th>ID</th><th>Result</th><th>Format · media (order)</th><th>Local time</th><th>UTC</th><th>Caption</th><th>Problems / fixes</th></tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.row} data-testid="preview-row" data-outcome={r.outcome} className={`border-t align-top ${r.problems.length ? "bg-red-50" : r.warnings.length ? "bg-amber-50" : ""}`}>
                    <td className="p-1">{r.row}</td>
                    <td className="font-mono">{r.external_id}</td>
                    <td>{OUTCOME_LABELS[r.outcome]}</td>
                    <td>{r.format} · {r.media.map((m) => `${m.position}. ${m.name}`).join(", ")}</td>
                    <td>{r.local ? `${r.local.local_date} ${r.local.local_time} ${r.local.timezone} (UTC${r.local.utc_offset})` : `${r.raw.local_date} ${r.raw.local_time}`}</td>
                    <td className="font-mono">{r.utc ?? "—"}</td>
                    <td className="max-w-48 whitespace-pre-wrap">{r.caption.slice(0, 120)}{r.caption.length > 120 ? "…" : ""}
                      <span className="block text-stone-500">{r.caption_stats.characters} chars · {r.caption_stats.hashtags} tags</span></td>
                    <td>
                      {[...r.problems, ...r.warnings].map((p, k) => (
                        <span key={k} className={`block ${p.severity === "error" ? "text-red-800" : "text-amber-800"}`}>
                          <b>{p.field}</b>: {p.message} <em>{p.fix}</em>
                        </span>
                      ))}
                      {r.problems.length > 0 && !editing[r.row] && (
                        <button className="underline" onClick={() => setEditing({ ...editing, [r.row]: { ...r.raw } })}>Correct this row</button>
                      )}
                      {editing[r.row] && (
                        <span className="mt-1 block space-y-0.5">
                          {CSV_HEADER.map((h) => (
                            <label key={h} className="block">{h}{" "}
                              <input aria-label={`Row ${r.row} ${h}`} value={editing[r.row][h] ?? ""} className="w-40 rounded border px-1"
                                onChange={(e) => setEditing({ ...editing, [r.row]: { ...editing[r.row], [h]: e.target.value } })} />
                            </label>
                          ))}
                        </span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="flex flex-wrap gap-2">
            <button onClick={() => setStep("select")} className="rounded border px-3 py-1.5">Back: add files</button>
            <button disabled={busy} onClick={applyEdits} data-testid="repreview-btn" className="rounded border px-3 py-1.5">
              Apply corrections and preview again
            </button>
          </div>
          {preview.can_commit ? (
            <div className="rounded border border-stone-300 bg-white p-3" data-testid="confirm-box">
              <p>Destination: <strong>@{preview.destination.handle}</strong> ({preview.destination.environment} account, connection generation {preview.destination.connection_generation}).</p>
              <p>{preview.counts.create} new posts will be saved as <strong>{preview.status_after_commit}</strong>{preview.requires_approval ? " (each needs approval)" : ""}; {preview.counts.unchanged + preview.counts.kept_cancelled + preview.counts.kept_edited} existing posts stay as they are. Review expires {preview.expires_at}.</p>
              <label className="mt-2 flex items-center gap-2">
                <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} data-testid="confirm-check" />
                I reviewed the rows, local times and destination.
              </label>
              <button disabled={!confirmed || busy || !!uncertain} onClick={() => void commit()} data-testid="commit-btn"
                className="mt-2 rounded bg-stone-900 px-3 py-1.5 text-white disabled:opacity-40">Confirm and schedule {preview.counts.selected} rows</button>
            </div>
          ) : (
            <p className="text-red-800" data-testid="cannot-commit">Fix the rows marked in red, then preview again. Nothing has been scheduled.</p>
          )}
        </section>
      )}

      {step === "done" && batch && (
        <section className="mt-4 text-sm" data-testid="receipt">
          <p><strong>Receipt</strong> {batch.id}</p>
          <p data-testid="receipt-counts">{batch.counts.rows} rows: {batch.counts.created} created, {batch.counts.unchanged} unchanged, {batch.counts.kept} kept.</p>
          <p>Destination: {batch.destination.environment} account (generation {batch.destination.connection_generation}). Committed {batch.committed_at}.</p>
          <p className="mt-2"><Link className="underline" href="/schedule">Open the schedule list</Link></p>
        </section>
      )}
    </>
  );
}

function Keyed() {
  const { client } = useApp();
  return <Wizard key={client.client_id} />;  // client switch: every piece of wizard state starts fresh
}

export default function ImportsPage() {
  return <AppShell><Keyed /></AppShell>;
}
