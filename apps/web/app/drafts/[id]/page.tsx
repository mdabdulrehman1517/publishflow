"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import AppShell, { useApp } from "@/components/AppShell";
import MediaPanel, { itemFromDraftMedia, type MediaItem } from "@/components/MediaPanel";
import SchedulePanel from "@/components/SchedulePanel";
import { api, ApiError, type Draft } from "@/lib/api";
import { StaleGuard, type PostFormat } from "@/lib/media";

const CHECK_TEXT = {
  none: "No media attached (caption-only draft).",
  incomplete: "Media incomplete. The draft is saved; add more before it can be published.",
  complete: "Media fits the chosen format (local demo limits).",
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

  async function save(e: React.FormEvent) {
    e.preventDefault();
    if (!draft) return;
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
    }
  }

  if (!draft) return msg ? <p role="alert" className="text-red-700">{msg.text}</p> : <p className="text-stone-500">Loading…</p>;
  // Saved schedules stay editable: the server re-validates, resets approval and starts a new generation.
  const editable = canEdit && ["DRAFT", "PENDING", "AWAITING_APPROVAL"].includes(draft.status);

  return (
    <>
      <Link href="/drafts" className="text-sm text-stone-600 underline">← All drafts</Link>
      <p className="mt-3 text-xs text-stone-500" data-testid="draft-meta">
        {draft.status} · revision {draft.revision}
        {draft.schedule ? ` · saved schedule ${draft.schedule.utc}` : " · not scheduled"}
        {draft.external_id ? ` · import id ${draft.external_id}` : ""} · publishing disabled
      </p>
      <form onSubmit={save} className="mt-2 space-y-2">
        <textarea aria-label="Caption" rows={6} value={text} disabled={!editable} onChange={(e) => setText(e.target.value)}
          className="w-full rounded border border-stone-300 bg-white p-2 disabled:bg-stone-100" />
        <MediaPanel clientId={client.client_id} draftId={draft.id} editable={editable} format={format} onFormat={setFormat}
          items={items} setItems={setItems} />
        <p data-testid="media-check" data-state={draft.media_check.state} className="text-xs text-stone-600">
          Saved revision: {CHECK_TEXT[draft.media_check.state]}
          {[...draft.media_check.issues, ...draft.media_check.notes].map((i) => (
            <span key={i.code + (i.item ?? "")} className="block">{i.item ? `Item ${i.item}: ` : ""}{i.message} {i.suggestion}</span>
          ))}
        </p>
        {editable && <button className="rounded bg-stone-900 px-3 py-1.5 text-white">Save changes</button>}
      </form>
      {msg && (
        <div role={msg.kind === "ok" ? "status" : "alert"} className={msg.kind === "ok" ? "mt-3 text-sm text-green-800" : "mt-3 text-sm text-red-700"}>
          {msg.text}{" "}
          {msg.kind === "conflict" && <button onClick={() => void load()} className="underline">Reload latest</button>}
          {msg.fields && msg.fields.length > 0 && (
            <ul className="mt-1 list-disc pl-5">{msg.fields.map((f) => <li key={f}>{f}</li>)}</ul>
          )}
        </div>
      )}
      <SchedulePanel key={`${client.client_id}:${draft.id}`} draft={draft} client={client} onChange={(d) => {
        guard.current.bind({ clientId: client.client_id, draftId: d.id, revision: d.revision });
        setDraft(d);
      }} />
    </>
  );
}

export default function DraftPage() {
  return <AppShell><Editor /></AppShell>;
}
