"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import AppShell, { useApp } from "@/components/AppShell";
import { api, ApiError, newIdempotencyKey, type Draft } from "@/lib/api";

function DraftsInner() {
  const { client } = useApp();
  const canCreate = client.role === "editor" || client.role === "admin";
  const [drafts, setDrafts] = useState<Draft[] | null>(null);
  const [caption, setCaption] = useState("");
  const [error, setError] = useState<string | null>(null);
  // One key per "intent": a retry after a network blip reuses it, a new draft gets a new one.
  const key = useRef(newIdempotencyKey());

  const load = useCallback(async () => {
    const r = await api<{ items: Draft[] }>(`/clients/${client.client_id}/drafts`);
    setDrafts(r.items);
  }, [client.client_id]);

  useEffect(() => { setDrafts(null); void load().catch(() => setError("Could not load drafts.")); }, [load]);

  async function save(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    try {
      await api<Draft>(`/clients/${client.client_id}/drafts`, {
        method: "POST", body: { caption }, idempotencyKey: key.current,
      });
      key.current = newIdempotencyKey();
      setCaption("");
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save the draft.");
    }
  }

  return (
    <>
      {canCreate ? (
        <form onSubmit={save} className="space-y-2 rounded-lg border border-stone-200 bg-white p-4">
          <label className="block text-sm font-medium" htmlFor="caption">New draft (add media after saving)</label>
          <textarea id="caption" name="caption" rows={4} value={caption} onChange={(e) => setCaption(e.target.value)}
            className="w-full rounded border border-stone-300 p-2" placeholder="Write a caption…" />
          <div className="flex items-center gap-3">
            <button className="rounded bg-stone-900 px-3 py-1.5 text-white">Save draft</button>
            <span className="text-xs text-stone-500">Saving never schedules or publishes anything.</span>
          </div>
        </form>
      ) : (
        <p className="rounded border border-stone-200 bg-white p-3 text-sm text-stone-600">
          Your role ({client.role}) can read drafts but not create them.
        </p>
      )}
      {error && <p role="alert" className="mt-3 text-sm text-red-700">{error}</p>}
      <h2 className="mb-2 mt-6 text-sm font-semibold uppercase tracking-wide text-stone-500">Drafts</h2>
      {drafts === null ? <p className="text-stone-500">Loading…</p> : drafts.length === 0 ? (
        <p className="text-stone-500" data-testid="empty">No drafts yet.</p>
      ) : (
        <ul className="space-y-2" data-testid="draft-list">
          {drafts.map((d) => (
            <li key={d.id}>
              <Link href={`/drafts/${d.id}`} className="block rounded border border-stone-200 bg-white p-3 hover:border-stone-400">
                <span className="line-clamp-2 whitespace-pre-wrap">{d.caption || <em className="text-stone-400">(empty caption)</em>}</span>
                <span className="mt-1 block text-xs text-stone-500">
                  {d.status} · revision {d.revision}{d.media?.length ? ` · ${d.media.length} media` : ""} · {new Date(d.updated_at).toLocaleString()}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

export default function DraftsPage() {
  return <AppShell><DraftsInner /></AppShell>;
}
