"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { inMode } from "@/lib/mode";
import AppShell, { useApp } from "@/components/AppShell";
import { Alert, EmptyState, formatLabel, PostThumb, StatusPill } from "@/components/ui";
import { api, ApiError, newIdempotencyKey, type Draft } from "@/lib/api";
import { dayLabel, timeLabel } from "@/lib/posts";

const PAGE = 50;
const FILTERS = [["", "All posts"], ["DRAFT", "Drafts"], ["AWAITING_APPROVAL", "Awaiting approval"], ["PENDING", "Scheduled"],
  ["PUBLISHED", "Published in simulation"], ["CANCELLED", "Cancelled"]] as const;

function DraftsInner() {
  const { client } = useApp();
  const router = useRouter();
  const canCreate = client.role === "editor" || client.role === "admin";
  const [drafts, setDrafts] = useState<Draft[] | null>(null);
  const [more, setMore] = useState(false);
  const [status, setStatus] = useState("");
  const [caption, setCaption] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState(false);
  // One key per "intent": a retry after a network blip reuses it, a new draft gets a new one.
  const key = useRef(newIdempotencyKey());
  const box = useRef<HTMLTextAreaElement>(null);
  const seq = useRef(0);

  const load = useCallback(async (offset = 0) => {
    const mine = ++seq.current;
    try {
      const r = await api<{ items: Draft[] }>(`/clients/${client.client_id}/drafts?limit=${PAGE}&offset=${offset}${status ? `&status=${status}` : ""}`);
      if (mine !== seq.current) return;  // another filter was chosen meanwhile
      setDrafts((prev) => (offset && prev ? [...prev, ...r.items.filter((d) => !prev.some((p) => p.id === d.id))] : r.items));
      setMore(r.items.length === PAGE);
      setLoadError(false);
    } catch {
      if (mine === seq.current) setLoadError(true);
    }
  }, [client.client_id, status]);

  useEffect(() => { setDrafts(null); void load(); return () => { seq.current++; }; }, [load]);
  useEffect(() => { if (new URLSearchParams(window.location.search).has("compose")) box.current?.focus(); }, []);

  async function save(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    const open = (e.nativeEvent as SubmitEvent).submitter?.getAttribute("value") === "open";
    setBusy(true);
    setError(null);
    try {
      const d = await api<Draft>(`/clients/${client.client_id}/drafts`, {
        method: "POST", body: { caption }, idempotencyKey: key.current,
      });
      key.current = newIdempotencyKey();
      if (open) { router.push(`/drafts/${d.id}`); return; }
      setCaption("");
      await load();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save the draft. Your text is still here.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-6">
      {canCreate ? (
        <form onSubmit={save} className="card p-5">
          <label className="block text-sm font-semibold" htmlFor="caption">Create a post</label>
          <textarea ref={box} id="caption" name="caption" rows={3} value={caption} onChange={(e) => setCaption(e.target.value)}
            className="input mt-2 w-full leading-6" placeholder="Write a caption…" />
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <button value="open" disabled={busy} className="btn btn-primary" data-testid="create-open">Continue to media and schedule</button>
            <button value="stay" disabled={busy} className="btn">Save draft</button>
            <span className="text-xs text-zinc-500">Saving never schedules or publishes anything.</span>
          </div>
        </form>
      ) : (
        <p className="card p-4 text-sm text-zinc-600">Your role ({client.role}) can read drafts but not create them.</p>
      )}
      {error && <Alert tone="error">{error}</Alert>}

      <div>
        <div className="mb-3 flex flex-wrap gap-1.5" role="group" aria-label="Filter posts">
          {FILTERS.map(([v, label]) => (
            <button key={v} aria-pressed={status === v} onClick={() => setStatus(v)}
              className={`pill border px-3 py-1 ${status === v ? "border-brand-600 bg-brand-50 text-brand-800" : "border-zinc-200 bg-white text-zinc-600 hover:bg-zinc-50"}`}>{inMode(label)}</button>
          ))}
        </div>
        {loadError && <Alert tone="error" className="mb-3">Could not load posts. <button className="underline" onClick={() => void load()}>Try again</button></Alert>}
        {drafts === null ? (!loadError && <div className="skeleton h-64" />) : drafts.length === 0 ? (
          <div className="card"><EmptyState icon="posts" title={status ? "No posts with this status" : "No drafts yet"} testId="empty">
            {canCreate ? "Write a caption above to start one." : "Posts will appear here once an editor creates them."}
          </EmptyState></div>
        ) : (
          <ul className="card divide-y divide-zinc-100 overflow-hidden" data-testid="draft-list">
            {drafts.map((d) => (
              <li key={d.id}>
                <Link href={`/drafts/${d.id}`} className="flex items-center gap-4 px-4 py-3 hover:bg-zinc-50">
                  <PostThumb clientId={client.client_id} post={d} className="h-12 w-12 rounded-lg" />
                  <span className="min-w-0 flex-1">
                    <span className="line-clamp-1 text-sm font-medium">{d.caption || <em className="font-normal text-zinc-500">(empty caption)</em>}</span>
                    <span className="mt-0.5 block text-xs text-zinc-500">
                      {formatLabel(d)} · {d.schedule ? `${dayLabel(d.schedule.local_date)}, ${timeLabel(d.schedule.local_time)} ${d.schedule.timezone}` : "Not scheduled"} · revision {d.revision}
                    </span>
                  </span>
                  <StatusPill status={d.status} />
                </Link>
              </li>
            ))}
          </ul>
        )}
        {more && drafts && <button className="btn mt-3" onClick={() => void load(drafts.length)}>Load more</button>}
      </div>
    </div>
  );
}

function Keyed() {
  const { client } = useApp();
  return <DraftsInner key={client.client_id} />;  // client switch: caption, filter and list start fresh
}

export default function DraftsPage() {
  return <AppShell><Keyed /></AppShell>;
}
