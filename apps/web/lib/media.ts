// Media for drafts (Prompt 3). The server is the authority: this module only pre-checks a file against
// the limits the server publishes (GET /media/capabilities), so the user hears about a too-large or
// unsupported file before uploading it. Verification (real type, dimensions, decode) happens server-side.

export type PostFormat = "FEED_IMAGE" | "CAROUSEL" | "REEL" | "STORY";
export const FORMAT_LABELS: Record<PostFormat, string> = {
  FEED_IMAGE: "Feed image", CAROUSEL: "Carousel", REEL: "Reel", STORY: "Story",
};

export type MediaIssue = { code: string; message: string; suggestion: string; field: string; item: number | null };
export type MediaCheck = { state: "none" | "incomplete" | "complete" | "invalid"; issues: MediaIssue[]; notes: MediaIssue[] };

export type Asset = {
  id: string; kind: "IMAGE" | "VIDEO"; content_type: string; byte_size: number; created_at: string;
  status: string; sha256: string | null; width: number | null; height: number | null; rotation: number | null;
  duration_ms: number | null; video_codec: string | null; audio_codec: string | null; frame_rate_milli: number | null;
  profile_version: string | null; converted_from: string | null; notes: string[]; display_filename: string | null;
  compatibility: Partial<Record<PostFormat, MediaIssue[]>>;
};

export type DraftMedia = {
  position: number; asset_id: string; status: string; kind: "IMAGE" | "VIDEO"; content_type: string;
  byte_size: number; width: number | null; height: number | null; rotation: number | null;
  duration_ms: number | null; converted_from: string | null; display_filename: string | null;
};

export type UploadStatus = "ISSUED" | "RECEIVED" | "VERIFYING" | "READY" | "REJECTED" | "FAILED" | "EXPIRED" | "CANCELLED";
export type Upload = {
  upload_id: string; status: UploadStatus; purpose: PostFormat; content_type: string; declared_size: number;
  filename: string | null; generation: number; replaces_upload_id: string | null; expires_at: string;
  error: { code: string; message: string; remedy: string } | null; asset: Asset | null;
  put: { url: string; method: "PUT"; headers: Record<string, string>; expires_at: string; max_bytes: number } | null;
};

export type Capabilities = {
  profile_version: string;
  accepted_types: { IMAGE: string[]; VIDEO: string[] };
  max_bytes: { IMAGE: number; VIDEO: number };
  uploads_enabled?: boolean;
  formats: Record<PostFormat, { min_items: number; max_items: number; accepts: ("IMAGE" | "VIDEO")[] }>;
};

// --- pre-check (mirrors uploads._validate_request; the boundary test keeps them in agreement) -----
export type PrecheckError = { code: "unsupported_type" | "empty_file" | "too_large" | "kind_not_allowed"; message: string };

const EXT_TYPES: Record<string, string> = {
  jpg: "image/jpeg", jpeg: "image/jpeg", png: "image/png", mp4: "video/mp4", mov: "video/quicktime",
};

/** The type we DECLARE to the server: the browser's type, or the extension when the browser has none.
 *  The server sniffs the real bytes either way; a renamed file is caught there, not trusted here. */
export function declaredType(name: string, browserType: string): string {
  if (browserType) return browserType;
  const ext = name.toLowerCase().split(".").pop() ?? "";
  return EXT_TYPES[ext] ?? "application/octet-stream";
}

export function kindOf(caps: Capabilities, type: string): "IMAGE" | "VIDEO" | null {
  if (caps.accepted_types.IMAGE.includes(type)) return "IMAGE";
  if (caps.accepted_types.VIDEO.includes(type)) return "VIDEO";
  return null;
}

export function precheck(caps: Capabilities, file: { size: number; type: string }, purpose: PostFormat): PrecheckError | null {
  const kind = kindOf(caps, file.type);
  if (!kind) return { code: "unsupported_type", message: "This file type is not supported. Upload a JPEG or PNG image, or an MP4 or MOV video." };
  if (file.size === 0) return { code: "empty_file", message: "This file is empty." };
  const max = caps.max_bytes[kind];
  if (file.size > max) return { code: "too_large", message: `This ${kind.toLowerCase()} is larger than the ${formatBytes(max)} limit.` };
  if (purpose === "REEL" && kind !== "VIDEO") return { code: "kind_not_allowed", message: "Reels need a video." };
  if (purpose === "FEED_IMAGE" && kind !== "IMAGE") return { code: "kind_not_allowed", message: "Feed image posts need an image." };
  return null;
}

export function formatBytes(n: number): string {
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(n % (1024 * 1024) ? 1 : 0)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} B`;
}

// --- per-item state shown to the user. Transfer progress is NOT verification: 100% sent is "Checking". --
export type ItemPhase = "preparing" | "uploading" | "finishing" | "verifying" | "ready" | "rejected" | "failed" | "cancelled" | "expired";

export function phaseFromUpload(u: Pick<Upload, "status">): ItemPhase {
  switch (u.status) {
    case "ISSUED": return "uploading";
    case "RECEIVED": case "VERIFYING": return "verifying";
    case "READY": return "ready";
    case "REJECTED": return "rejected";
    case "FAILED": return "failed";
    case "EXPIRED": return "expired";
    case "CANCELLED": return "cancelled";
  }
}

export function phaseLabel(phase: ItemPhase, percent: number): string {
  switch (phase) {
    case "preparing": return "Preparing…";
    case "uploading": return `Uploading ${Math.min(99, Math.floor(percent))}%`;  // never shows 100% as done
    case "finishing": return "Upload sent · finishing";
    case "verifying": return "Checking the file…";
    case "ready": return "Verified";
    case "rejected": return "Not accepted";
    case "failed": return "Check failed (temporary)";
    case "cancelled": return "Cancelled";
    case "expired": return "Upload link expired";
  }
}

export const isTerminal = (p: ItemPhase) => ["ready", "rejected", "failed", "cancelled", "expired"].includes(p);
export const canRetry = (p: ItemPhase) => ["failed", "expired", "cancelled"].includes(p);

// --- ordering (accessible up/down reorder) ---------------------------------------------------------
export function move<T>(list: readonly T[], index: number, delta: -1 | 1): T[] {
  const to = index + delta;
  if (index < 0 || index >= list.length || to < 0 || to >= list.length) return [...list];
  const out = [...list];
  [out[index], out[to]] = [out[to], out[index]];
  return out;
}

// --- stale-response guard --------------------------------------------------------------------------
// Every request is bound to (client, draft, revision). A response that arrives after the user switched
// client, opened another draft or saved a newer revision is discarded instead of overwriting state.
export type Binding = { clientId: string; draftId: string; revision: number };

export class StaleGuard {
  private current: Binding | null = null;
  private epoch = 0;

  bind(b: Binding): void {
    const changed = !this.current || this.current.clientId !== b.clientId || this.current.draftId !== b.draftId
      || this.current.revision !== b.revision;
    this.current = { ...b };
    if (changed) this.epoch += 1;
  }

  /** Invalidate everything in flight (client switch, unmount). */
  reset(): void {
    this.current = null;
    this.epoch += 1;
  }

  ticket(): { epoch: number; binding: Binding | null } {
    return { epoch: this.epoch, binding: this.current ? { ...this.current } : null };
  }

  isCurrent(t: { epoch: number }): boolean {
    return t.epoch === this.epoch;
  }

  /** Client/draft scope only: uploads survive a revision change of the same draft. */
  sameScope(t: { binding: Binding | null }): boolean {
    return !!t.binding && !!this.current && t.binding.clientId === this.current.clientId
      && t.binding.draftId === this.current.draftId;
  }
}

// --- transport -------------------------------------------------------------------------------------
/** Local capability URLs point at this app's /api/media/... path: use them same-origin, whatever host
 *  name the user opened the app with. Anything else (R2) is used as given. */
export function putTarget(url: string): string {
  try {
    const u = new URL(url, "http://placeholder.invalid");
    if (u.pathname.startsWith("/api/media/uploads/")) return u.pathname + u.search;
  } catch { /* fall through */ }
  return url;
}

export type PutHandle = { promise: Promise<void>; abort: () => void };

export class PutError extends Error {
  constructor(public status: number, public code: string, message: string) { super(message); }
}

/** XHR, not fetch: fetch has no upload progress. Progress reports bytes actually sent. */
export function putFile(file: Blob, put: NonNullable<Upload["put"]>, onProgress: (sent: number, total: number) => void): PutHandle {
  const xhr = new XMLHttpRequest();
  const promise = new Promise<void>((resolve, reject) => {
    xhr.open("PUT", putTarget(put.url));
    for (const [k, v] of Object.entries(put.headers)) xhr.setRequestHeader(k, v);
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded, e.total); };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) return resolve();
      let code = "upload_failed";
      let message = `Upload failed (${xhr.status}).`;
      try {
        const body = JSON.parse(xhr.responseText);
        code = body.error?.code ?? code;
        message = body.error?.message ?? message;
      } catch { /* storage error bodies are not ours to show */ }
      reject(new PutError(xhr.status, code, message));
    };
    xhr.onerror = () => reject(new PutError(0, "network_error", "The connection dropped during the upload."));
    xhr.onabort = () => reject(new PutError(0, "aborted", "Upload cancelled."));
    xhr.send(file);
  });
  return { promise, abort: () => xhr.abort() };
}

export function describeAsset(a: { kind: string; width: number | null; height: number | null; duration_ms: number | null; byte_size: number }): string {
  const dims = a.width && a.height ? `${a.width}×${a.height}` : "";
  const dur = a.duration_ms ? ` · ${(a.duration_ms / 1000).toFixed(1)} s` : "";
  return `${a.kind === "VIDEO" ? "Video" : "Image"} ${dims}${dur} · ${formatBytes(a.byte_size)}`;
}
