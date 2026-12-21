"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "@/lib/api";
import {
  canRetry, declaredType, describeAsset, FORMAT_LABELS, isTerminal, move, phaseFromUpload, phaseLabel, precheck,
  PutError, putFile, type Asset, type Capabilities, type DraftMedia, type ItemPhase, type PostFormat, type Upload,
} from "@/lib/media";
import { Icon, IconButton, Progress } from "@/components/ui";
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

  const canAdd = editable && !!caps && caps.uploads_enabled !== false;
  const drop = canAdd ? {
    onDragOver: (e: React.DragEvent) => { e.preventDefault(); setDragging(true); },
    onDragLeave: (e: React.DragEvent) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false); },
    onDrop: (e: React.DragEvent) => { e.preventDefault(); setDragging(false); void addFiles(e.dataTransfer.files); },
  } : {};
  const zone = `flex w-full flex-col items-center justify-center rounded-xl border border-dashed text-center transition-colors duration-150 ${dragging ? "border-brand bg-selected text-brand-ink" : "border-field bg-sunken text-muted hover:border-brand hover:bg-selected hover:text-brand-ink"}`;

  return (
    <section aria-labelledby="media-h" data-testid="dropzone" {...drop}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <h2 id="media-h" className="h2 flex-1">Media</h2>
        <label className="flex items-center gap-2 text-[13px] font-semibold text-muted">Format
          <select data-testid="format-select" disabled={!editable} value={format ?? ""} onChange={(e) => onFormat((e.target.value || null) as PostFormat | null)} className="input">
            <option value="">No media (caption only)</option>
            {(Object.keys(FORMAT_LABELS) as PostFormat[]).map((f) => <option key={f} value={f}>{FORMAT_LABELS[f]}</option>)}
          </select>
        </label>
      </div>
      {capsError && <p role="alert" className="mt-2 text-bad-ink">{capsError}</p>}
      {caps && caps.uploads_enabled === false && <p className="mt-2 text-muted">Uploads are not configured on this server. Caption-only drafts still work.</p>}
      {canAdd && <input ref={inputRef} data-testid="file-input" type="file" multiple accept={accept} className="sr-only" tabIndex={-1}
        aria-label="Choose media files" onChange={(e) => { if (e.target.files) void addFiles(e.target.files); e.target.value = ""; }} />}
      <p aria-live="polite" className="sr-only" data-testid="media-announce">{announce}</p>

      {items.length === 0 && canAdd && (
        <button type="button" onClick={() => inputRef.current?.click()} className={`mt-3 px-6 py-10 ${zone}`}>
          <Icon name="upload" className="size-6" />
          <span className="mt-2.5 font-semibold text-ink">Drop files here or choose them</span>
          <span className="mt-0.5 text-[13px]">JPEG, PNG, MP4 or MOV. PNG images are converted to JPEG.</span>
        </button>
      )}
      {items.length === 0 && !editable && <p className="mt-2 text-muted">This post has no media.</p>}

      {items.length > 0 && (
        <div className="mt-3 grid grid-cols-2 gap-x-3 gap-y-5 sm:grid-cols-3 lg:grid-cols-2 min-[90rem]:grid-cols-3 min-[110rem]:grid-cols-4">
          <ol className="contents" data-testid="media-list">
            {items.map((it, i) => {
              const issues = issuesFor(it);
              const preview = it.phase === "ready" && it.assetId ? `/api/clients/${clientId}/assets/${it.assetId}/preview` : it.localUrl;
              const bad = it.phase === "rejected" || it.phase === "failed";
              // aria-disabled, not disabled: moving an item to the end must not throw keyboard focus away.
              const mover = (delta: -1 | 1, off: boolean) => (
                <IconButton icon={delta < 0 ? "left" : "right"} label={`Move ${it.filename} ${delta < 0 ? "up" : "down"}`} tip={null} aria-disabled={off} onClick={() => { if (!off) reorder(i, delta); }}
                  className={`btn-ghost btn-sm ${off ? "cursor-not-allowed! opacity-35" : ""}`} />
              );
              return (
                <li key={it.key} data-testid="media-item" data-phase={it.phase} className="min-w-0">
                  <div className={`relative flex aspect-square items-center justify-center overflow-hidden rounded-xl ${bad ? "bg-bad-soft text-bad-ink" : it.kind === "VIDEO" ? "bg-[#26232f] text-white" : "bg-neutral-soft text-subtle"}`}>
                    {preview && it.kind === "IMAGE" ? <img src={preview} alt="" className="size-full object-cover" />
                      : preview && it.kind === "VIDEO" ? <video src={preview} muted preload="metadata" className="size-full object-cover" />
                        : <Icon name={bad ? "alert" : it.kind === "VIDEO" ? "video" : "image"} className="size-7" />}
                    <span aria-hidden="true" className="absolute bottom-2 left-2 flex h-6 min-w-6 items-center justify-center rounded-md bg-[#15131c]/85 px-1 text-xs font-bold text-white tabular-nums">{i + 1}</span>
                    {!isTerminal(it.phase) && <span className="absolute inset-x-2.5 top-2.5"><Progress value={it.phase === "uploading" ? Math.min(99, it.percent) : undefined} label={`Upload progress for ${it.filename}`} /></span>}
                  </div>
                  <p className="mt-2 truncate text-[13px] leading-[18px] font-semibold" title={it.filename}><span className="sr-only">{i + 1}. </span>{it.filename}</p>
                  <p data-testid="media-phase" className={`text-xs leading-4 ${it.phase === "ready" ? "text-subtle" : bad ? "font-semibold text-bad-ink" : "text-muted"}`}>
                    {phaseLabel(it.phase, it.percent)}{it.asset && it.phase === "ready" && <> · {describeAsset(it.asset)}</>}
                  </p>
                  {it.asset?.converted_from === "image/png" && <p data-testid="converted-badge" className="mt-1 text-xs leading-4 text-warn-ink">Converted from PNG to JPEG. Transparent areas are now white.</p>}
                  {it.error && <p role="alert" data-testid="media-error" className="mt-1 text-xs leading-4 text-bad-ink">{it.error.message} {it.error.remedy}</p>}
                  {issues.map((x) => <p key={x.code} className="mt-1 text-xs leading-4 text-warn-ink" data-testid="media-issue">{format && FORMAT_LABELS[format]}: {x.message} {x.suggestion}</p>)}
                  {editable && (
                    <div className="mt-1 -ml-2 flex flex-wrap items-center">
                      {items.length > 1 && <>{mover(-1, i === 0)}{mover(1, i === items.length - 1)}</>}
                      <IconButton icon="trash" label={`Remove ${it.filename}`} tip={null} className="btn-ghost btn-sm" onClick={() => remove(it)} />
                      {!isTerminal(it.phase) && <button type="button" onClick={() => void cancel(it)} className="btn btn-ghost btn-sm">Cancel</button>}
                      {canRetry(it.phase) && it.file && it.uploadId && <button type="button" onClick={() => void retry(it)} className="btn btn-sm">Retry</button>}
                    </div>
                  )}
                </li>
              );
            })}
          </ol>
          {canAdd && (
            <button type="button" onClick={() => inputRef.current?.click()} className={`aspect-square ${zone}`}><Icon name="plus" className="size-5" /><span className="mt-1.5 text-[13px] font-semibold">Add media</span></button>
          )}
        </div>
      )}
      {caps && <p className="hint mt-3">{isLiveMode() ? "Checked against Instagram's published limits." : isRealServer() ? "Instagram's own limits are checked once Instagram is set up." : `Checked against local demo limits (${caps.profile_version}), not by Instagram.`}</p>}
    </section>
  );
}
