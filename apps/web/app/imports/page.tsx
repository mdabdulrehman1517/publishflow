"use client";

// Prompt 4: monthly import wizard. 1) template + CSV + media (each file its own bounded upload),
// 2) server preview (creates nothing) with per-row problems and in-page corrections, 3) explicit
// destination confirmation, 4) ONE commit whose key is kept until a receipt is seen, so a reload after
// an uncertain commit asks for the receipt with the same key instead of committing again.

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import AppShell, { useApp } from "@/components/AppShell";
import { Alert, Icon, PostThumb, Progress, Tag, type IconName } from "@/components/ui";
import { api, ApiError, newIdempotencyKey } from "@/lib/api";
import { declaredType, formatBytes, putFile, type Upload } from "@/lib/media";
import { livePublishing, modeBadge } from "@/lib/mode";
import { dayLabel, isDate } from "@/lib/posts";
import {
  CSV_HEADER, OUTCOME_LABELS, pendingCommit, runBounded, toCsv, whenIn,
  type Batch, type DispatchTone, type Preview, type PreviewRow, type Problem,
} from "@/lib/schedule";

const UPLOAD_CONCURRENCY = 3;
type FileState = { name: string; size: number; state: "waiting" | "uploading" | "verifying" | "ready" | "rejected" | "failed"; percent: number; assetId?: string; error?: string };
type Step = "select" | "review" | "done";
type Filter = "all" | "error" | "warning" | "create";
const FILE_LABELS: Record<FileState["state"], string> = { waiting: "Waiting", uploading: "Uploading", verifying: "Checking", ready: "Verified", rejected: "Not accepted", failed: "Failed" };
const OUTCOME_TONE: Record<PreviewRow["outcome"], DispatchTone> = { create: "info", unchanged: "neutral", kept_cancelled: "neutral", kept_edited: "neutral", error: "error", not_selected: "neutral" };

const STEPS = ["Template", "Files", "Check", "Confirm", "Receipt"];
function Steps({ at }: { at: number }) {
  return (
    <ol className="mt-6 flex gap-1.5 sm:gap-3" aria-label="Import progress">
      {STEPS.map((label, i) => (
        <li key={label} aria-current={i === at ? "step" : undefined} className={`flex-1 border-t-[3px] pt-2 text-[13px] leading-[18px] font-semibold ${i <= at ? "border-brand" : "border-line"} ${i === at ? "text-ink" : "text-subtle"}`}>
          <span className="flex items-center gap-1.5">{i < at && <Icon name="check" className="size-3.5 text-brand-ink" />}{label}{i < at && <span className="sr-only"> (done)</span>}</span>
        </li>
      ))}
    </ol>
  );
}

function Totals({ items }: { items: [label: string, n: number, bad?: boolean][] }) {
  return (
    <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-2xl border border-line bg-line sm:grid-cols-4">
      {items.map(([label, n, bad]) => (
        <div key={label} className="flex flex-col-reverse bg-surface px-4 py-3">
          <dt className="text-[13px] leading-[18px] text-muted">{label}</dt>
          <dd className={`text-2xl leading-8 font-[650] tabular-nums ${n === 0 ? "text-disabled" : bad ? "text-bad-ink" : ""}`}>{n}</dd>
        </div>
      ))}
    </dl>
  );
}

function FileZone({ icon, title, note, noteId, onFiles, ...input }: {
  icon: IconName; title: string; note: string; noteId?: string; onFiles: (files: File[]) => void;
} & Omit<React.InputHTMLAttributes<HTMLInputElement>, "onChange" | "title">) {
  const [over, setOver] = useState(false);
  return (
    <label onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
      onDrop={(e) => { e.preventDefault(); setOver(false); if (e.dataTransfer.files.length) onFiles(Array.from(e.dataTransfer.files)); }}
      className={`flex flex-col items-center rounded-2xl border border-dashed px-6 py-8 text-center transition-colors duration-150 has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-focus ${over ? "border-brand bg-selected" : "border-field bg-sunken hover:border-brand hover:bg-selected"}`}>
      <Icon name={icon} className="size-6 text-brand-ink" />
      <span className="mt-2.5 font-semibold">{title}</span>
      <span className="mt-0.5 max-w-full truncate text-[13px] leading-[18px] text-muted" data-testid={noteId}>{note}</span>
      <input {...input} type="file" className="sr-only" onChange={(e) => { if (e.target.files?.length) onFiles(Array.from(e.target.files)); e.target.value = ""; }} />
    </label>
  );
}

function Row({ clientId, r, edit, onEdit }: { clientId: string; r: PreviewRow; edit?: Record<string, string>; onEdit: (raw: Record<string, string>) => void }) {
  const day = r.local?.local_date ?? r.raw.local_date;
  const time = r.local ? `${r.local.local_time} ${r.local.timezone} (UTC${r.local.utc_offset})` : r.raw.local_time;
  return (
    <li data-testid="preview-row" data-outcome={r.outcome} aria-label={`Row ${r.row}`}
      className="grid grid-cols-[2rem_minmax(0,1fr)] gap-x-3 gap-y-2.5 py-4 lg:grid-cols-[2rem_minmax(0,1fr)_16rem_13.5rem] lg:gap-x-5">
      <span className="pt-0.5 text-[13px] font-semibold text-subtle tabular-nums">{r.row}</span>
      <div className="min-w-0 gap-3.5 sm:flex">
        {r.media.some((m) => m.asset_id) && (
          <span className="mb-2 flex flex-none flex-wrap content-start gap-1 sm:max-w-34">{r.media.filter((m) => m.asset_id).map((m) => (
            <PostThumb key={m.position} clientId={clientId} className="size-11 rounded-lg" post={{ format: null, media: [{
              position: m.position, asset_id: m.asset_id!, status: "READY", kind: m.kind === "VIDEO" ? "VIDEO" : "IMAGE", content_type: "", byte_size: 0,
              width: null, height: null, rotation: null, duration_ms: null, converted_from: null, display_filename: m.name }] }} />
          ))}</span>
        )}
        <div className="min-w-0">
          <p className="line-clamp-2 break-words">{r.caption || <span className="text-subtle">(no caption)</span>}</p>
          <p className="mt-0.5 text-xs leading-[18px] break-words text-subtle">{r.format} · {r.media.map((m) => `${m.position}. ${m.name}`).join(", ")}</p>
          <p className="text-xs leading-[18px] break-words text-subtle">{r.external_id} · {r.caption_stats.characters} characters · {r.caption_stats.hashtags} {r.caption_stats.hashtags === 1 ? "hashtag" : "hashtags"}</p>
        </div>
      </div>
      <div className="max-lg:col-start-2">
        <p className="font-semibold">{isDate(day) ? dayLabel(day) : day}</p>
        <p className="text-[13px] leading-[18px] text-muted tabular-nums">{time}</p>
        {r.utc && <p className="text-xs leading-[18px] text-subtle tabular-nums">{r.utc.replace("T", " ").replace(":00Z", "")} UTC</p>}
      </div>
      <div className="max-lg:col-start-2"><Tag tone={OUTCOME_TONE[r.outcome]} className="max-w-full whitespace-normal">{OUTCOME_LABELS[r.outcome]}</Tag></div>
      {(r.problems.length > 0 || r.warnings.length > 0) && (
        <div className="col-[2/-1]">
          <ul className="space-y-1.5">
            {[...r.problems, ...r.warnings].map((p, k) => (
              <li key={k} className={`flex gap-2 rounded-lg px-3 py-2 text-[13px] leading-[18px] ${p.severity === "error" ? "bg-bad-soft text-bad-ink" : "bg-warn-soft text-warn-ink"}`}>
                <Icon name="alert" className="mt-px size-4" /><span className="min-w-0 break-words"><b className="font-bold">{p.field}</b>: {p.message} {p.fix}</span>
              </li>
            ))}
          </ul>
          {r.problems.length > 0 && !edit && <button type="button" className="btn btn-sm mt-2.5" onClick={() => onEdit({ ...r.raw })}>Correct this row</button>}
          {edit && (
            <div className="mt-3 grid gap-x-4 gap-y-3 rounded-2xl border border-line bg-sunken p-4 sm:grid-cols-2 xl:grid-cols-3">
              {CSV_HEADER.map((h) => {
                const set = (e: { target: { value: string } }) => onEdit({ ...edit, [h]: e.target.value });
                const flagged = r.problems.some((p) => p.field.split("[")[0] === h);
                return (
                  <label key={h} className={`field ${h === "caption" ? "sm:col-span-2 xl:col-span-3" : ""}`}>{h}
                    {h === "caption"
                      ? <textarea aria-label={`Row ${r.row} ${h}`} rows={3} value={edit[h] ?? ""} onChange={set} aria-invalid={flagged} className="input font-normal" />
                      : <input aria-label={`Row ${r.row} ${h}`} value={edit[h] ?? ""} onChange={set} aria-invalid={flagged} className="input font-normal" />}
                  </label>
                );
              })}
            </div>
          )}
        </div>
      )}
    </li>
  );
}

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
  const [filter, setFilter] = useState<Filter>("all");
  const heading = useRef<HTMLHeadingElement>(null);

  // A new step starts at its heading, for the eye and for the keyboard.
  useEffect(() => { if (step !== "select") { heading.current?.focus({ preventScroll: true }); window.scrollTo({ top: 0 }); } }, [step, preview]);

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

  async function chooseCsv(f: File | undefined) {
    if (!f) return;
    if (!/\.csv$/i.test(f.name) && f.type !== "text/csv") {
      setMsg({ kind: "err", text: `${f.name} is not a CSV file. Save the spreadsheet as CSV (UTF-8) and choose it again.` });
      return;
    }
    const text = await f.text();
    if (!alive.current) return;
    setMsg(null);
    setCsvName(f.name);
    setCsvText(text);
  }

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
      setFilter("all");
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
        setMsg({ kind: "warn", text: preview ? "No receipt for that commit yet: it did not go through. You can retry it safely with the same key."
          : "No receipt for your earlier import yet: it did not go through. Add the files again below; confirming then uses the same key, so nothing is scheduled twice." });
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
      setMsg({ kind: "ok", text: b.counts.created === 0 ? "Nothing new to schedule: every row was already here."
        : livePublishing() ? "Scheduled. Each post is published on Instagram at its own time." : "Scheduled in practice mode. Nothing is sent to Instagram." });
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
  const nameOf = (row: PreviewRow, p: Problem) => row.media.find((m) => `asset_names[${m.position}]` === p.field)?.name ?? "";
  const ready = files.filter((f) => f.state === "ready").length;
  const at = step === "done" ? 4 : step === "review" ? (confirmed ? 3 : 2) : csvText || files.length ? 1 : 0;
  const matches: Record<Filter, (r: PreviewRow) => boolean> = { all: () => true, error: (r) => r.problems.length > 0, warning: (r) => r.warnings.length > 0, create: (r) => r.outcome === "create" };
  const filters = ([["all", "All rows"], ["error", "Need a fix"], ["warning", "With warnings"], ["create", "To schedule"]] as [Filter, string][])
    .map(([f, label]) => ({ f, label, n: rows.filter(matches[f]).length })).filter((x) => x.f === "all" || x.n > 0);
  const shown = rows.filter(matches[filter]);
  const zone = client.timezone;
  const edited = Object.keys(editing).length;

  return (
    <div className="page max-w-[80rem]">
      <h1 className="h1">Import a month</h1>
      <p className="mt-1 text-muted">Plan a whole month in a spreadsheet, check every row, then schedule it in one step.</p>
      <p data-testid="sim-only" className="mt-1 text-xs font-semibold text-warn-ink">{modeBadge()}</p>
      <Steps at={at} />
      {!canImport && <Alert tone="info" className="mt-6">Your role ({client.role}) can view imports but not create them.</Alert>}
      {msg && <Alert tone={msg.kind === "ok" ? "ok" : msg.kind === "warn" ? "warn" : "error"} testId="import-msg" className="mt-6">{msg.text}</Alert>}
      {uncertain && (
        <div className="mt-3 flex flex-wrap gap-2">
          <button type="button" onClick={() => void checkReceipt(uncertain)} className="btn btn-primary" data-testid="check-receipt">Check result</button>
          {preview && <button type="button" disabled={busy} onClick={() => void commit(uncertain)} className="btn">Retry with the same key</button>}
        </div>
      )}

      {step === "select" && canImport && (
        <div className="mt-7 space-y-8">
          <section aria-labelledby="template-h" className="flex flex-wrap items-start gap-x-8 gap-y-3">
            <div className="min-w-0 flex-1 basis-80">
              <h2 id="template-h" className="h2">Start from the template</h2>
              <p className="mt-0.5 max-w-2xl text-muted">One row is one post. Write each file name exactly as the file is called, and separate the files of a carousel with a | character.</p>
              <details className="mt-1.5">
                <summary className="inline-flex min-h-6 items-center gap-1 rounded-md text-[13px] font-semibold text-muted hover:text-ink pointer-coarse:min-h-11"><Icon name="right" className="chevron size-3.5" />Columns in the file</summary>
                <ul className="mt-2 flex flex-wrap gap-1.5">{CSV_HEADER.map((h) => <li key={h} className="rounded-md bg-neutral-soft px-2 py-0.5 text-xs leading-[18px] text-neutral-ink">{h}</li>)}</ul>
              </details>
            </div>
            <a className="btn" href={`/api/clients/${cid}/imports/template.csv`} download data-testid="template-link"><Icon name="download" />Download CSV template</a>
          </section>

          <section aria-labelledby="files-h">
            <h2 id="files-h" className="h2">Add the spreadsheet and its media</h2>
            <div className="mt-3 grid gap-4 sm:grid-cols-2">
              <FileZone icon="posts" title={csvName ? "Replace the CSV file" : "Drop the CSV file here or choose it"} note={csvName ?? "UTF-8, one post per row"} noteId="csv-name"
                accept=".csv,text/csv" data-testid="csv-input" onFiles={(l) => void chooseCsv(l[0])} />
              <FileZone icon="image" title={files.length ? "Add more media" : "Drop the media here or choose it"} note={files.length ? `${ready} of ${files.length} verified` : `JPEG, PNG, MP4 or MOV, uploaded ${UPLOAD_CONCURRENCY} at a time`}
                multiple accept="image/jpeg,image/png,video/mp4,video/quicktime" data-testid="media-input" onFiles={(l) => void uploadAll(l)} />
            </div>
            {files.length > 0 && (
              <ul className="mt-4 max-h-80 divide-y divide-line overflow-y-auto rounded-2xl border border-line" data-testid="import-files">
                {files.map((f, i) => (
                  <li key={i} className="flex flex-wrap items-center gap-x-4 px-4 py-2 text-[13px] leading-[18px]" data-state={f.state}>
                    <span className="min-w-0 flex-1 truncate font-medium" title={f.name}>{f.name}</span>
                    <span className="text-subtle tabular-nums">{formatBytes(f.size)}</span>
                    <span className={`inline-flex w-28 items-center gap-1.5 font-semibold ${f.state === "ready" ? "text-ok-ink" : f.state === "rejected" || f.state === "failed" ? "text-bad-ink" : "text-muted"}`}>
                      {f.state === "ready" && <Icon name="check" className="size-3.5" />}{FILE_LABELS[f.state]}{f.state === "uploading" && ` ${Math.round(f.percent)}%`}</span>
                    {f.error && <span className="basis-full text-bad-ink">{f.error} Add the file again.</span>}
                    {(f.state === "uploading" || f.state === "verifying") && <span className="mt-1.5 basis-full"><Progress value={f.state === "uploading" ? Math.min(99, f.percent) : undefined} label={`Upload progress for ${f.name}`} /></span>}
                  </li>
                ))}
              </ul>
            )}
          </section>

          <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-line pt-5">
            <button type="button" disabled={!csvText || uploading || busy} onClick={() => void runPreview()} data-testid="preview-btn" className="btn btn-primary">{busy ? "Checking…" : "Check every row"}<Icon name="right" /></button>
            <p className="text-[13px] text-muted">{!csvText ? "Choose the CSV file first." : uploading ? "Waiting for the uploads to finish." : "Checking creates nothing."}</p>
          </div>
        </div>
      )}

      {step === "review" && preview && (
        <section className="mt-7" data-testid="preview">
          <h2 ref={heading} tabIndex={-1} className="h2 mb-3 outline-none">{preview.counts.errors > 0 ? `${preview.counts.errors} ${preview.counts.errors === 1 ? "row needs" : "rows need"} a fix` : "Every row is ready"}{preview.file_name && <span className="font-medium text-subtle"> · {preview.file_name}</span>}</h2>
          <Totals items={[["To schedule", preview.counts.create], ["Unchanged", preview.counts.unchanged],
            ["Kept as edited or cancelled", preview.counts.kept_cancelled + preview.counts.kept_edited], ["Need a fix", preview.counts.errors, true]]} />
          <p data-testid="preview-counts" className="mt-3 text-[13px] leading-[18px] text-muted">
            {preview.counts.rows} rows · {preview.counts.create} to schedule · {preview.counts.unchanged} unchanged ·{" "}
            {preview.counts.kept_cancelled + preview.counts.kept_edited} kept · <strong className="font-semibold text-ink">{preview.counts.errors} with errors</strong> ·{" "}
            {preview.counts.warnings} with warnings · posts created so far: {preview.posts_created}
          </p>
          {!preview.can_commit && (
            <Alert tone="error" testId="cannot-commit" className="mt-4">Fix the rows that need it, then check again. Nothing has been scheduled.
              {preview.counts.errors > 0 && <> <a className="font-bold underline underline-offset-2" href={`/api/clients/${cid}/imports/previews/${preview.id}/errors.csv`} download>Download problems (CSV)</a></>}
            </Alert>
          )}
          {ambiguous.length > 0 && (
            <div className="mt-4 space-y-3 rounded-2xl border border-line bg-sunken p-4">
              <p className="font-semibold">Several files have the same name. Choose which one to use.</p>
              {ambiguous.map(({ row, p }) => (
                <label key={`${row.row}${p.field}`} className="field">Row {row.row}: {nameOf(row, p)}
                  <select value={dis[nameOf(row, p)] ?? ""} onChange={(e) => setDis({ ...dis, [nameOf(row, p)]: e.target.value })} className="input max-w-md font-normal">
                    <option value="">Choose…</option>
                    {(p.options as { asset_id: string; byte_size: number; created_at: string }[]).map((o) => (
                      <option key={o.asset_id} value={o.asset_id}>{formatBytes(o.byte_size)}, uploaded {whenIn(o.created_at, zone)}</option>
                    ))}
                  </select>
                </label>
              ))}
            </div>
          )}

          <div className="tabs mt-6 border-b border-line" role="group" aria-label="Filter rows">
            {filters.map((x) => <button key={x.f} type="button" aria-pressed={filter === x.f} onClick={() => setFilter(x.f)} data-testid={`rows-${x.f}`}>{x.label} <span className="font-medium text-subtle tabular-nums">{x.n}</span></button>)}
          </div>
          <ul className="divide-y divide-line" data-testid="preview-table">
            {shown.map((r) => <Row key={r.row} clientId={cid} r={r} edit={editing[r.row]} onEdit={(raw) => setEditing((prev) => ({ ...prev, [r.row]: raw }))} />)}
          </ul>

          <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-line pt-5">
            <button type="button" onClick={() => setStep("select")} className="btn"><Icon name="left" />Back: add files</button>
            <button type="button" disabled={busy} onClick={applyEdits} data-testid="repreview-btn" className={`btn ${preview.can_commit ? "" : "btn-primary"}`}>{busy ? "Checking…" : edited ? "Apply corrections and check again" : "Check again"}</button>
          </div>
          {preview.can_commit && (
            <div className="mt-6 rounded-2xl border border-line-strong bg-sunken p-5" data-testid="confirm-box">
              <h3 className="h2">Confirm the import</h3>
              <p className="mt-1.5">{preview.counts.create} new {preview.counts.create === 1 ? "post" : "posts"} for <strong className="font-semibold">@{preview.destination.handle}</strong> ({preview.destination.environment} account), saved as {preview.requires_approval ? "awaiting approval" : "scheduled"} <span className="text-subtle">({preview.status_after_commit})</span>.</p>
              <p className="mt-0.5 text-muted">{preview.counts.unchanged + preview.counts.kept_cancelled + preview.counts.kept_edited} existing posts stay as they are. This check is valid until {whenIn(preview.expires_at, zone)}.</p>
              <label className="mt-4 flex items-start gap-2.5 font-medium">
                <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} data-testid="confirm-check" className="mt-0.5" />
                I checked the rows, the local times and the destination.
              </label>
              <button type="button" disabled={!confirmed || busy || !!uncertain} onClick={() => void commit()} data-testid="commit-btn" className="btn btn-primary mt-4">{busy ? "Scheduling…" : `Confirm and schedule ${preview.counts.selected} rows`}</button>
            </div>
          )}
        </section>
      )}

      {step === "done" && batch && (
        <section className="mt-7" data-testid="receipt">
          <h2 ref={heading} tabIndex={-1} className="h2 outline-none">Import finished</h2>
          <p className="mt-0.5 mb-4 text-[13px] break-all text-subtle"><span>Receipt</span> {batch.id}</p>
          <Totals items={[["Rows in the file", batch.counts.rows], ["Scheduled", batch.counts.created], ["Unchanged", batch.counts.unchanged], ["Kept", batch.counts.kept]]} />
          <p data-testid="receipt-counts" className="mt-3 text-muted">{batch.counts.rows} rows: {batch.counts.created} created, {batch.counts.unchanged} unchanged, {batch.counts.kept} kept.</p>
          <p className="text-muted">Saved {whenIn(batch.committed_at, zone)} for {batch.destination.handle ? `@${batch.destination.handle}` : "the connected account"} ({batch.destination.environment} account).</p>
          <div className="mt-6 flex flex-wrap gap-2"><Link className="btn btn-primary" href="/calendar">Open calendar</Link><Link className="btn" href="/schedule">Open the schedule list</Link></div>
        </section>
      )}
    </div>
  );
}

function Keyed() {
  const { client } = useApp();
  return <Wizard key={client.client_id} />;  // client switch: every piece of wizard state starts fresh
}

export default function ImportsPage() {
  return <AppShell><Keyed /></AppShell>;
}
