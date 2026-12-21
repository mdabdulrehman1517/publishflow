"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import AppShell, { useApp } from "@/components/AppShell";
import AudioPanel from "@/components/AudioPanel";
import InstagramPreview from "@/components/InstagramPreview";
import MediaPanel, { itemFromDraftMedia, type MediaItem } from "@/components/MediaPanel";
import SchedulePanel from "@/components/SchedulePanel";
import { Alert, AlertAction, Icon, StatusPill } from "@/components/ui";
import { api, ApiError, type Draft } from "@/lib/api";
import type { ConnectionStatus } from "@/lib/instagram";
import { isRealServer, livePublishing } from "@/lib/mode";
import { isDate, isEditable } from "@/lib/posts";
import { StaleGuard, type PostFormat } from "@/lib/media";

const CHECK = {
  none: { text: "No media yet. A caption-only draft can be saved, but Instagram needs an image or a video.", cls: "text-muted", icon: "info" },
  incomplete: { text: "More media is needed before this can be published. The draft itself is saved.", cls: "text-warn-ink", icon: "alert" },
  complete: { text: "The saved media fits this format", cls: "text-muted", icon: "check" },
  invalid: { text: "The saved media does not fit this format.", cls: "text-bad-ink", icon: "alert" },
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
  const [suggestedDate] = useState(() => { const d = new URLSearchParams(window.location.search).get("date"); return isDate(d) ? d : undefined; });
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
      setMsg({ kind: "err", text: e instanceof ApiError && e.status === 404 ? "This post was not found for this client." : "Could not load the post." });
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

  const back = <Link href="/drafts" className="btn btn-ghost -ml-3"><Icon name="left" />All posts</Link>;
  if (!draft) {
    return msg ? <div className="page">{back}<Alert tone="error" className="mt-3">{msg.text} <AlertAction onClick={() => void load()}>Try again</AlertAction></Alert></div>
      : <div className="page grid gap-7 lg:grid-cols-[minmax(0,1fr)_20rem]"><div className="space-y-5"><div className="skeleton h-44" /><div className="skeleton h-64" /></div><div className="skeleton h-96" /></div>;
  }
  // The server lists what is allowed: a saved schedule stays editable (it re-validates and resets approval),
  // while published, publishing and uncertain posts are locked.
  const editable = canEdit && isEditable(draft);
  const hashtags = text.match(/#[\p{L}\p{N}_]+/gu)?.length ?? 0;
  const check = CHECK[draft.media_check.state];

  return (
    <div className="flex min-h-[calc(100dvh-4rem)] flex-col">
      <div className="sticky top-14 z-10 flex min-h-14 flex-wrap items-center gap-x-3 gap-y-1 border-b border-line bg-surface px-4 py-2 sm:px-7">
        {back}
        <p className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2.5 gap-y-1 text-[13px] text-muted" data-testid="draft-meta">
          <StatusPill status={draft.status} />
          <span className="max-md:sr-only">Revision {draft.revision} · {draft.schedule ? "scheduled" : "not scheduled"}{draft.external_id ? ` · import reference ${draft.external_id}` : ""}{livePublishing() ? "" : " · publishing disabled"}</span>
        </p>
        {editable && (
          <>
            <span className={`text-[13px] font-medium max-sm:order-last max-sm:w-full ${dirty ? "text-warn-ink" : "text-muted"}`} data-testid="save-state">{dirty ? "Unsaved changes" : "All changes saved"}</span>
            <button form="post-form" disabled={saving} className="btn btn-primary">{saving ? "Saving…" : "Save changes"}</button>
          </>
        )}
      </div>

      <div className="grid flex-1 grid-cols-1 lg:grid-cols-[minmax(0,1fr)_21rem] lg:grid-rows-[auto_1fr] xl:grid-cols-[minmax(0,1fr)_19.5rem_19.5rem] xl:grid-rows-1">
        <form id="post-form" onSubmit={save} className="min-w-0 space-y-8 px-4 py-6 sm:px-7 lg:row-span-2 xl:row-span-1">
          {!editable && (
            <Alert tone="info" testId="locked-note">
              {canEdit ? "This post can no longer be edited in its current state. Its content and history are kept." : `Your role (${client.role}) can view this post but not edit it.`}
            </Alert>
          )}
          {msg && (
            <Alert tone={msg.kind === "ok" ? "ok" : "error"}>
              {msg.text}{" "}
              {msg.kind === "conflict" && <AlertAction onClick={() => void load()}>Reload latest</AlertAction>}
              {msg.fields && msg.fields.length > 0 && <ul className="mt-1 list-disc pl-4">{msg.fields.map((f) => <li key={f}>{f}</li>)}</ul>}
            </Alert>
          )}
          <section>
            <div className="mb-2 flex items-baseline justify-between gap-3">
              <h1 className="h2">Caption</h1>
              <span className="hint tabular-nums">{[...text].length} characters · {hashtags} {hashtags === 1 ? "hashtag" : "hashtags"}</span>
            </div>
            <textarea aria-label="Caption" rows={7} value={text} disabled={!editable} onChange={(e) => setText(e.target.value)}
              placeholder="Write a caption. Add hashtags at the end." className="input w-full resize-y px-3.5 py-3 text-[15px] leading-6" />
          </section>
          <div>
            <MediaPanel clientId={client.client_id} draftId={draft.id} editable={editable} format={format} onFormat={setFormat} items={items} setItems={setItems} />
            <div data-testid="media-check" data-state={draft.media_check.state} className={`mt-3 flex gap-2 text-[13px] leading-[18px] ${check.cls}`}>
              <Icon name={check.icon} className={`mt-px size-4 ${draft.media_check.state === "complete" ? "text-ok-ink" : ""}`} />
              <div className="min-w-0">
                {check.text}{draft.media_check.state === "complete" && (isRealServer() ? "." : " (local demo limits).")}
                {[...draft.media_check.issues, ...draft.media_check.notes].map((i) => (
                  <span key={i.code + (i.item ?? "")} className="block">{i.item ? `Item ${i.item}: ` : ""}{i.message} {i.suggestion}</span>
                ))}
              </div>
            </div>
          </div>
          <AudioPanel key={draft.id} clientId={client.client_id} draft={draft} editable={editable} unsaved={dirty} onSaved={(d) => {
            guard.current.bind({ clientId: client.client_id, draftId: d.id, revision: d.revision });
            setDraft(d);
            setFormat(d.format);
            setItems((prev) => mergeAfterSave(d, prev));
          }} />
        </form>
        <div className="min-w-0 border-line bg-sunken px-4 py-6 max-lg:border-t sm:px-7 lg:border-l lg:px-5">
          <div className="xl:sticky xl:top-34"><InstagramPreview clientId={client.client_id} handle={draft.destination?.handle ?? handle} format={format} items={items} caption={text} /></div>
        </div>
        <div className="min-w-0 border-line px-4 py-6 max-xl:border-t sm:px-7 lg:border-l lg:px-5">
          <div className="xl:sticky xl:top-34">
            <SchedulePanel key={`${client.client_id}:${draft.id}`} draft={draft} client={client} unsaved={dirty} suggestedDate={suggestedDate} onChange={(d) => {
              guard.current.bind({ clientId: client.client_id, draftId: d.id, revision: d.revision });
              setDraft(d);
            }} />
          </div>
        </div>
      </div>
    </div>
  );
}

export default function DraftPage() {
  return <AppShell><Editor /></AppShell>;
}
