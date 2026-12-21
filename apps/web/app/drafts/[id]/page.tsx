"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import AppShell, { useApp } from "@/components/AppShell";
import AudioPanel from "@/components/AudioPanel";
import InstagramPreview from "@/components/InstagramPreview";
import MediaPanel, { itemFromDraftMedia, type MediaItem } from "@/components/MediaPanel";
import SchedulePanel from "@/components/SchedulePanel";
import { Alert, Icon, StatusPill } from "@/components/ui";
import { api, ApiError, type Draft } from "@/lib/api";
import type { ConnectionStatus } from "@/lib/instagram";
import { isRealServer, livePublishing } from "@/lib/mode";
import { isEditable } from "@/lib/posts";
import { StaleGuard, type PostFormat } from "@/lib/media";

const CHECK_TEXT = {
  none: "No media attached (caption-only draft).",
  incomplete: "Media incomplete. The draft is saved; add more before it can be published.",
  complete: "Media fits the chosen format",
  invalid: "Media does not fit the chosen format.",
} as const;

/** Keep pending uploads visible after a save; verified items come back from the server in its order. */
function mergeAfterSave(server: Draft, prev: MediaItem[]): MediaItem[] {
  const byAsset = new Map(prev.filter((p) => p.assetId).map((p) => [p.assetId!, p]));
  const saved = server.media.map((m) => {
    const old = byAsset.get(m.asset_id);
    return old && old.phase === "ready" ? { ...old, asset: "compatibility" in (old.asset ?? {}) ? old.asset : m } : itemFromDraftMedia(m);
  });
  const savedIds = new Set(server.media.map((m) => m.asset_id));
  const pending = prev.filter((p) => !(p.assetId && savedIds.has(p.assetId)) && p.phase !== "ready");
  return [...saved, ...pending];
}

function Editor() {
  const { id } = useParams<{ id: string }>();
  const { client } = useApp();
  const canEdit = client.role === "editor" || client.role === "admin";
  const [draft, setDraft] = useState<Draft | null>(null);
  const [text, setText] = useState("");
  const [format, setFormat] = useState<PostFormat | null>(null);
  const [items, setItems] = useState<MediaItem[]>([]);
  const [msg, setMsg] = useState<{ kind: "ok" | "err" | "conflict"; text: string; fields?: string[] } | null>(null);
  const [saving, setSaving] = useState(false);
  const [handle, setHandle] = useState<string | null>(null);
  const guard = useRef(new StaleGuard());
  const base = `/clients/${client.client_id}/drafts/${id}`;

  const load = useCallback(async () => {
    guard.current.reset();
    const ticket = guard.current.ticket();
    try {
      const d = await api<Draft>(base);
      if (!guard.current.isCurrent(ticket)) return;  // the user moved on meanwhile
      guard.current.bind({ clientId: client.client_id, draftId: d.id, revision: d.revision });
      setDraft(d);
      setText(d.caption);
      setFormat(d.format);
      setItems(d.media.map(itemFromDraftMedia));
      setMsg(null);
    } catch (e) {
      if (!guard.current.isCurrent(ticket)) return;
      setMsg({ kind: "err", text: e instanceof ApiError && e.status === 404 ? "Draft not found for this client." : "Could not load the draft." });
    }
  }, [base, client.client_id]);

  useEffect(() => {
    void load();
    const g = guard.current;
    return () => g.reset();  // client switch or navigation: discard every late response
  }, [load]);

  // Only for the name shown in the preview; the destination itself is confirmed in SchedulePanel.
  useEffect(() => {
    let live = true;
    api<ConnectionStatus>(`/clients/${client.client_id}/instagram`)
      .then((s) => { if (live) setHandle(s.connection?.username ?? null); }).catch(() => undefined);
    return () => { live = false; };
  }, [client.client_id]);

  const dirty = !!draft && (text !== draft.caption || format !== draft.format
    || items.filter((it) => it.phase === "ready").map((it) => it.assetId).join() !== draft.media.map((m) => m.asset_id).join());
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (!draft || saving) return;
    setSaving(true);
    const ready = items.filter((it) => it.phase === "ready" && it.assetId);
    const ticket = guard.current.ticket();
    try {
      const d = await api<Draft>(base, {
        method: "PATCH",
        body: { caption: text, expected_revision: draft.revision, format, media: ready.map((it) => it.assetId) },
      });
      if (!guard.current.sameScope(ticket)) return;
      guard.current.bind({ clientId: client.client_id, draftId: d.id, revision: d.revision });
      setDraft(d);
      setFormat(d.format);
      setItems((prev) => mergeAfterSave(d, prev));
      const left = items.length - ready.length;
      setMsg({ kind: "ok", text: `Saved as revision ${d.revision}.${left ? ` ${left} item(s) not verified were not included.` : ""}` });
    } catch (err) {
      if (!guard.current.sameScope(ticket)) return;
      if (err instanceof ApiError && err.code === "revision_conflict") {
        setMsg({ kind: "conflict", text: "This draft was changed in another tab or by someone else. Your text and files are still here; reload to see the latest version." });
      } else if (err instanceof ApiError) {
        setMsg({ kind: "err", text: `${err.message}`, fields: err.fields.map((f) => f.message) });
      } else {
        setMsg({ kind: "err", text: "Could not save. Your text and files are still here." });
      }
    } finally {
      setSaving(false);
    }
  }

  const back = <Link href="/drafts" className="inline-flex items-center gap-1 text-sm font-medium text-zinc-600 hover:text-zinc-900"><Icon name="left" />All posts</Link>;
  if (!draft) {
    return msg ? <div className="space-y-4">{back}<Alert tone="error">{msg.text}</Alert></div>
      : <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_400px]"><div className="skeleton h-96" /><div className="skeleton h-96" /></div>;
  }
  // The server lists what is allowed: a saved schedule stays editable (it re-validates and resets approval),
  // while published, publishing and uncertain posts are locked.
  const editable = canEdit && isEditable(draft);
  const hashtags = text.match(/#[\p{L}\p{N}_]+/gu)?.length ?? 0;

  return (
    <>
      <div className="flex flex-wrap items-center gap-3">
        {back}
        <StatusPill status={draft.status} />
        <p className="text-xs text-zinc-500" data-testid="draft-meta">
          {draft.status} · revision {draft.revision}
          {draft.schedule ? ` · saved schedule ${draft.schedule.utc}` : " · not scheduled"}
          {draft.external_id ? ` · import id ${draft.external_id}` : ""}{livePublishing() ? "" : " · publishing disabled"}
        </p>
      </div>
      {!editable && (
        <Alert tone="info" className="mt-4" testId="locked-note">
          {canEdit ? "This post can no longer be edited in its current state. Its content and history are kept." : `Your role (${client.role}) can view this post but not edit it.`}
        </Alert>
      )}
      <div className="mt-4 grid grid-cols-1 items-start gap-6 lg:grid-cols-[minmax(0,1fr)_400px]">
        <form onSubmit={save} className="min-w-0 space-y-4">
          <section className="card p-5">
            <div className="mb-2 flex items-baseline justify-between gap-3">
              <h2 className="text-sm font-semibold">Caption and hashtags</h2>
              <span className="text-xs text-zinc-500 tabular-nums">{[...text].length} characters · {hashtags} hashtags</span>
            </div>
            <textarea aria-label="Caption" rows={7} value={text} disabled={!editable} onChange={(e) => setText(e.target.value)}
              placeholder="Write a caption. Add hashtags at the end." className="input w-full leading-6" />
          </section>
          <MediaPanel clientId={client.client_id} draftId={draft.id} editable={editable} format={format} onFormat={setFormat}
            items={items} setItems={setItems} />
          <AudioPanel key={draft.id} clientId={client.client_id} draft={draft} editable={editable} unsaved={dirty} onSaved={(d) => {
            guard.current.bind({ clientId: client.client_id, draftId: d.id, revision: d.revision });
            setDraft(d);
            setFormat(d.format);
            setItems((prev) => mergeAfterSave(d, prev));
          }} />
          <div data-testid="media-check" data-state={draft.media_check.state}
            className={`rounded-lg border px-3 py-2 text-xs ${draft.media_check.state === "invalid" ? "border-red-200 bg-red-50 text-red-800" : draft.media_check.state === "incomplete" ? "border-amber-200 bg-amber-50 text-amber-900" : "border-zinc-200 bg-white text-zinc-600"}`}>
            Saved revision: {CHECK_TEXT[draft.media_check.state]}{draft.media_check.state === "complete" && (isRealServer() ? "." : " (local demo limits).")}
            {[...draft.media_check.issues, ...draft.media_check.notes].map((i) => (
              <span key={i.code + (i.item ?? "")} className="block">{i.item ? `Item ${i.item}: ` : ""}{i.message} {i.suggestion}</span>
            ))}
          </div>
          {editable && (
            <div className="flex items-center gap-3">
              <button disabled={saving} className="btn btn-primary">{saving ? "Saving…" : "Save changes"}</button>
              <span className="text-xs text-zinc-500">{dirty ? "You have unsaved changes." : "All changes saved."}</span>
            </div>
          )}
          {msg && (
            <Alert tone={msg.kind === "ok" ? "ok" : "error"}>
              {msg.text}{" "}
              {msg.kind === "conflict" && <button type="button" onClick={() => void load()} className="font-semibold underline">Reload latest</button>}
              {msg.fields && msg.fields.length > 0 && (
                <ul className="mt-1 list-disc pl-5">{msg.fields.map((f) => <li key={f}>{f}</li>)}</ul>
              )}
            </Alert>
          )}
        </form>
        <div className="min-w-0 space-y-4">
          <InstagramPreview clientId={client.client_id} handle={draft.destination?.handle ?? handle} format={format} items={items} caption={text} />
          <SchedulePanel key={`${client.client_id}:${draft.id}`} draft={draft} client={client} unsaved={dirty} onChange={(d) => {
            guard.current.bind({ clientId: client.client_id, draftId: d.id, revision: d.revision });
            setDraft(d);
          }} />
        </div>
      </div>
    </>
  );
}

export default function DraftPage() {
  return <AppShell><Editor /></AppShell>;
}
