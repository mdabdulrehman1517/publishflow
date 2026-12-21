"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "@/lib/api";
import {
  canRetry, declaredType, describeAsset, FORMAT_LABELS, isTerminal, move, phaseFromUpload, phaseLabel, precheck,
  PutError, putFile, type Asset, type Capabilities, type DraftMedia, type ItemPhase, type PostFormat, type Upload,
} from "@/lib/media";
import { Icon } from "@/components/ui";
import { isLiveMode, isRealServer } from "@/lib/mode";

export type MediaItem = {
  key: string;                 // stable React key (never sent to the server)
  filename: string;            // untrusted display label
  kind: "IMAGE" | "VIDEO" | null;
  phase: ItemPhase;
  percent: number;
  assetId?: string;
  asset?: Asset | DraftMedia;
  uploadId?: string;
  error?: { message: string; remedy?: string };
  localUrl?: string;           // object URL for an instant thumbnail; revoked when no longer needed
  file?: File;                 // kept only until verified, so Retry can resend it
};

export const itemFromDraftMedia = (m: DraftMedia): MediaItem => ({
  key: `asset-${m.asset_id}`, filename: m.display_filename ?? "media", kind: m.kind,
  phase: m.status === "READY" ? "ready" : "failed", percent: 100, assetId: m.asset_id, asset: m,
  error: m.status === "READY" ? undefined : { message: "This media is no longer stored.", remedy: "Remove it and upload it again." },
});

type Props = {
  clientId: string;
  draftId: string;
  editable: boolean;
  format: PostFormat | null;
  onFormat: (f: PostFormat | null) => void;
  items: MediaItem[];
  setItems: (fn: (prev: MediaItem[]) => MediaItem[]) => void;
};

const POLL_MS = [700, 1000, 1500, 2000, 3000];

export default function MediaPanel({ clientId, draftId, editable, format, onFormat, items, setItems }: Props) {
  const [caps, setCaps] = useState<Capabilities | null>(null);
  const [capsError, setCapsError] = useState<string | null>(null);
  const [announce, setAnnounce] = useState("");
  const [dragging, setDragging] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  // In-flight work per item. Everything here is cancelled when the client or draft changes or the
  // editor unmounts, so a late response can never land in another client's draft.
  const work = useRef(new Map<string, { abort?: () => void; timer?: ReturnType<typeof setTimeout> }>());
  const scope = useRef({ clientId, draftId, alive: true });
  const base = `/clients/${clientId}/media`;

  useEffect(() => {
    const local = work.current;
    scope.current = { clientId, draftId, alive: true };
    const mine = scope.current;
    setCaps(null);
    api<Capabilities>(`${base}/capabilities`)
      .then((c) => { if (mine.alive) setCaps(c); })
      .catch(() => { if (mine.alive) setCapsError("Media limits could not be loaded; uploads are unavailable."); });
    return () => {
      mine.alive = false;
      for (const w of local.values()) { w.abort?.(); if (w.timer) clearTimeout(w.timer); }
      local.clear();
    };
  }, [base, clientId, draftId]);

  // Revoke every object URL we created when the panel goes away.
  const itemsRef = useRef(items);
  itemsRef.current = items;
  useEffect(() => () => { for (const it of itemsRef.current) if (it.localUrl) URL.revokeObjectURL(it.localUrl); }, []);

  const update = useCallback((key: string, patch: Partial<MediaItem>) => {
    setItems((prev) => prev.map((it) => {
      if (it.key !== key) return it;
      const next = { ...it, ...patch };
      if (it.localUrl && (patch.phase === "ready" || patch.phase === "rejected") && next.localUrl === it.localUrl) {
        URL.revokeObjectURL(it.localUrl);
        next.localUrl = undefined;
      }
      if (patch.phase === "ready") next.file = undefined;  // verified bytes now live on the server
      return next;
    }));
  }, [setItems]);

  const live = (mine: typeof scope.current) => mine.alive && scope.current === mine;

  const applyUpload = useCallback((key: string, u: Upload) => {
    const phase = phaseFromUpload(u);
    const patch: Partial<MediaItem> = { phase, uploadId: u.upload_id };
    if (u.asset) { patch.asset = u.asset; patch.assetId = u.asset.id; }
    if (u.error) patch.error = { message: u.error.message, remedy: u.error.remedy };
    update(key, patch);
    if (phase === "ready") setAnnounce(`${u.filename ?? "File"} verified.`);
    if (phase === "rejected") setAnnounce(`${u.filename ?? "File"} was not accepted: ${u.error?.message ?? ""}`);
    return phase;
  }, [update]);

  const poll = useCallback((key: string, uploadId: string, mine: typeof scope.current, n = 0) => {
    const timer = setTimeout(async () => {
      if (!live(mine)) return;
      try {
        const u = await api<Upload>(`/clients/${mine.clientId}/media/uploads/${uploadId}`);
        if (!live(mine)) return;
        if (!isTerminal(applyUpload(key, u))) poll(key, uploadId, mine, n + 1);
      } catch {
        if (live(mine)) poll(key, uploadId, mine, n + 1);  // transient: keep checking, with backoff
      }
    }, POLL_MS[Math.min(n, POLL_MS.length - 1)]);
    work.current.set(key, { ...work.current.get(key), timer });
  }, [applyUpload]);

  const transfer = useCallback(async (key: string, file: File, u: Upload) => {
    const mine = scope.current;
    if (!u.put) return;
    update(key, { phase: "uploading", percent: 0, uploadId: u.upload_id, error: undefined });
    const handle = putFile(file, u.put, (sent, total) => { if (live(mine)) update(key, { percent: (sent / total) * 100 }); });
    work.current.set(key, { abort: handle.abort });
    try {
      await handle.promise;
    } catch (e) {
      if (!live(mine)) return;
      if (e instanceof PutError && e.code === "aborted") return;
      update(key, {
        phase: "failed",
        error: {
          message: e instanceof PutError ? e.message : "The upload was interrupted.",
          remedy: e instanceof PutError && e.code === "upload_expired" ? "Retry to get a fresh upload link." : "Retry the upload.",
        },
      });
      return;
    }
    if (!live(mine)) return;
    update(key, { phase: "finishing", percent: 100 });
    try {
      const done = await api<Upload>(`/clients/${mine.clientId}/media/uploads/${u.upload_id}/complete`, { method: "POST" });
      if (!live(mine)) return;
      if (!isTerminal(applyUpload(key, done))) poll(key, u.upload_id, mine);
    } catch (e) {
      if (!live(mine)) return;
      update(key, { phase: "failed", error: { message: e instanceof ApiError ? e.message : "Could not finish the upload.", remedy: "Retry the upload." } });
    }
  }, [applyUpload, poll, update]);

  const addFiles = useCallback(async (files: FileList | File[]) => {
    if (!caps || !editable) return;
    const purpose: PostFormat = format ?? "CAROUSEL";
    for (const file of Array.from(files)) {
      const type = declaredType(file.name, file.type);
      const kind = caps.accepted_types.IMAGE.includes(type) ? "IMAGE" : caps.accepted_types.VIDEO.includes(type) ? "VIDEO" : null;
      const key = `up-${crypto.randomUUID()}`;
      const localUrl = kind === "IMAGE" ? URL.createObjectURL(file) : undefined;
      const item: MediaItem = { key, filename: file.name, kind, phase: "preparing", percent: 0, file, localUrl };
      setItems((prev) => [...prev, item]);
      const bad = precheck(caps, { size: file.size, type }, purpose);
      if (bad) {
        update(key, { phase: "rejected", error: { message: bad.message } });
        continue;
      }
      const mine = scope.current;
      try {
        const u = await api<Upload>(`/clients/${mine.clientId}/media/uploads`, {
          method: "POST", body: { filename: file.name, content_type: type, size: file.size, purpose },
        });
        if (!live(mine)) return;
        void transfer(key, file, u);
      } catch (e) {
        if (!live(mine)) return;
        update(key, { phase: "rejected", error: { message: e instanceof ApiError ? e.message : "Could not start the upload." } });
      }
    }
  }, [caps, editable, format, setItems, transfer, update]);

  async function retry(it: MediaItem) {
    if (!it.file || !it.uploadId) return;
    const mine = scope.current;
    try {
      const u = await api<Upload>(`/clients/${mine.clientId}/media/uploads/${it.uploadId}/retry`, { method: "POST" });
      if (live(mine)) void transfer(it.key, it.file, u);
    } catch (e) {
      if (live(mine)) update(it.key, { error: { message: e instanceof ApiError ? e.message : "Retry failed." } });
    }
  }

  async function cancel(it: MediaItem) {
    const w = work.current.get(it.key);
    w?.abort?.();
    if (w?.timer) clearTimeout(w.timer);
    work.current.delete(it.key);
    update(it.key, { phase: "cancelled" });
    if (it.uploadId) await api(`/clients/${clientId}/media/uploads/${it.uploadId}/cancel`, { method: "POST" }).catch(() => undefined);
  }

  function remove(it: MediaItem) {
    if (!isTerminal(it.phase)) void cancel(it);
    if (it.localUrl) URL.revokeObjectURL(it.localUrl);
    setItems((prev) => prev.filter((x) => x.key !== it.key));
    setAnnounce(`${it.filename} removed. Save to keep this change.`);
  }

  function reorder(index: number, delta: -1 | 1) {
    setItems((prev) => move(prev, index, delta));
    setAnnounce(`Moved ${items[index]?.filename ?? "item"} to position ${index + delta + 1}. Save to keep this order.`);
  }

  const accept = caps ? [...caps.accepted_types.IMAGE, ...caps.accepted_types.VIDEO].join(",") : "";
  const issuesFor = (it: MediaItem) => (format && it.asset && "compatibility" in it.asset ? it.asset.compatibility[format] ?? [] : []);

  return (
    <section className="card p-5" aria-labelledby="media-h">
      <div className="flex flex-wrap items-center gap-3">
        <h2 id="media-h" className="flex-1 text-sm font-semibold">Media</h2>
        <label className="flex items-center gap-1 text-sm">
          <span className="text-zinc-600">Format</span>
          <select data-testid="format-select" disabled={!editable} value={format ?? ""}
            onChange={(e) => onFormat((e.target.value || null) as PostFormat | null)}
            className="input">
            <option value="">No media (caption only)</option>
            {(Object.keys(FORMAT_LABELS) as PostFormat[]).map((f) => <option key={f} value={f}>{FORMAT_LABELS[f]}</option>)}
          </select>
        </label>
        {caps && <span className="w-full text-xs text-zinc-500">{isLiveMode() ? "Checked against Instagram's published limits" : isRealServer() ? "Instagram's own limits are checked once Instagram is set up" : `Local demo limits (${caps.profile_version}) · not checked against Instagram`}</span>}
      </div>
      {capsError && <p role="alert" className="mt-2 text-sm text-red-700">{capsError}</p>}

      {editable && caps && caps.uploads_enabled !== false && (
        <div
          data-testid="dropzone"
          onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => { e.preventDefault(); setDragging(false); void addFiles(e.dataTransfer.files); }}
          className={`mt-3 rounded-xl border-2 border-dashed p-6 text-center text-sm transition-colors ${dragging ? "border-brand-500 bg-brand-50" : "border-zinc-300 bg-zinc-50/60"}`}
        >
          <Icon name="upload" className="mx-auto mb-2 h-6 w-6 text-brand-600" />
          <p>Drop JPEG, PNG, MP4 or MOV files here, or{" "}
            <button type="button" onClick={() => inputRef.current?.click()} className="link">choose files</button>.
          </p>
          <p className="mt-1 text-xs text-zinc-500">PNG images are converted to JPEG and marked on the item.</p>
          <input ref={inputRef} data-testid="file-input" type="file" multiple accept={accept} className="sr-only"
            aria-label="Choose media files" onChange={(e) => { if (e.target.files) void addFiles(e.target.files); e.target.value = ""; }} />
        </div>
      )}
      {caps && caps.uploads_enabled === false && (
        <p className="mt-2 text-sm text-zinc-600">Uploads are not configured on this server. Caption-only drafts still work.</p>
      )}

      <p aria-live="polite" className="sr-only" data-testid="media-announce">{announce}</p>

      {items.length > 0 && (
        <ol className="mt-3 space-y-2" data-testid="media-list">
          {items.map((it, i) => {
            const issues = issuesFor(it);
            const preview = it.phase === "ready" && it.assetId ? `/api/clients/${clientId}/assets/${it.assetId}/preview` : it.localUrl;
            return (
              <li key={it.key} data-testid="media-item" data-phase={it.phase} className="flex gap-3 rounded-lg border border-zinc-200 p-2.5">
                <div className="h-16 w-16 flex-none overflow-hidden rounded-lg bg-zinc-100">
                  {preview && it.kind === "IMAGE" && <img src={preview} alt="" className="h-full w-full object-cover" />}
                  {preview && it.kind === "VIDEO" && <video src={preview} muted preload="metadata" className="h-full w-full object-cover" />}
                </div>
                <div className="min-w-0 flex-1 text-sm">
                  <p className="truncate font-medium"><span className="text-zinc-500">{i + 1}.</span> {it.filename}</p>
                  <p data-testid="media-phase" className={it.phase === "ready" ? "text-teal-800" : it.phase === "rejected" || it.phase === "failed" ? "text-red-700" : "text-zinc-600"}>
                    {phaseLabel(it.phase, it.percent)}
                    {it.asset && it.phase === "ready" && <> · {describeAsset(it.asset)}</>}
                  </p>
                  {it.phase === "uploading" && (
                    <progress className="w-full" max={100} value={Math.min(99, it.percent)} aria-label={`Upload progress for ${it.filename}`} />
                  )}
                  {it.asset?.converted_from === "image/png" && (
                    <p data-testid="converted-badge" className="text-xs text-amber-800">Converted from PNG to JPEG (transparent areas filled white)</p>
                  )}
                  {it.error && (
                    <p role="alert" data-testid="media-error" className="text-xs text-red-700">
                      {it.error.message} {it.error.remedy && <span className="text-zinc-700">{it.error.remedy}</span>}
                    </p>
                  )}
                  {issues.map((x) => (
                    <p key={x.code} className="text-xs text-amber-800" data-testid="media-issue">
                      {format && FORMAT_LABELS[format]}: {x.message} {x.suggestion}
                    </p>
                  ))}
                </div>
                {editable && (
                  <div className="flex flex-none flex-col gap-1 text-xs">
                    <button type="button" disabled={i === 0} onClick={() => reorder(i, -1)} aria-label={`Move ${it.filename} up`}
                      className="btn btn-sm">↑</button>
                    <button type="button" disabled={i === items.length - 1} onClick={() => reorder(i, 1)} aria-label={`Move ${it.filename} down`}
                      className="btn btn-sm">↓</button>
                    {!isTerminal(it.phase) && <button type="button" onClick={() => void cancel(it)} className="underline">Cancel</button>}
                    {canRetry(it.phase) && it.file && it.uploadId && <button type="button" onClick={() => void retry(it)} className="underline">Retry</button>}
                    <button type="button" onClick={() => remove(it)} className="underline" aria-label={`Remove ${it.filename}`}>Remove</button>
                  </div>
                )}
              </li>
            );
          })}
        </ol>
      )}
    </section>
  );
}
