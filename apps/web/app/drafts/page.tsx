"use client";

// All posts of a client, media first. The quick box at the top saves words before anything else is decided.

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import AppShell, { useApp } from "@/components/AppShell";
import { Alert, AlertAction, EmptyState, formatIcon, formatLabel, Icon, PostThumb, StatusPill } from "@/components/ui";
import { api, errorText, newIdempotencyKey, type Draft } from "@/lib/api";
import { inMode } from "@/lib/mode";
import { dayLabel, isDate, matchesText, postTitle, timeLabel } from "@/lib/posts";

const PAGE = 50;
const VIEW_KEY = "pf-posts-view";
const FILTERS = [["", "All"], ["DRAFT", "Drafts"], ["AWAITING_APPROVAL", "Awaiting approval"], ["PENDING", "Scheduled"],
  ["PUBLISHED", "Published in simulation"], ["CANCELLED", "Cancelled"]] as const;

const whenOf = (d: Draft) => (d.schedule ? `${dayLabel(d.schedule.local_date)}, ${timeLabel(d.schedule.local_time)}` : "Not scheduled");
const zoneOf = (d: Draft) => (d.schedule ? `${whenOf(d)} (${d.schedule.timezone.replaceAll("_", " ")})` : undefined);

function Tile({ clientId, post }: { clientId: string; post: Draft }) {
  const wordsOnly = post.media.length === 0 && !!post.caption;
  return (
    <Link href={`/drafts/${post.id}`} className="group block rounded-2xl">
      <span className="relative block">
        <PostThumb clientId={clientId} post={post} words={post.caption} className="aspect-square w-full rounded-2xl transition-[filter] duration-150 group-hover:brightness-95" />
        {post.media.length > 0 && post.format !== "FEED_IMAGE" && (
          <span className="absolute top-2.5 right-2.5 flex size-7 items-center justify-center rounded-lg bg-[#15131c]/80 text-white"><Icon name={formatIcon(post)} /></span>
        )}
      </span>
      <span className="mt-2.5 block"><StatusPill status={post.status} /></span>
      <span className={wordsOnly ? "sr-only" : "mt-1.5 line-clamp-2 leading-[19px] group-hover:underline"}>{postTitle(post)}</span>
      <span className="mt-0.5 block text-xs leading-[18px] text-subtle" title={zoneOf(post)}>{formatLabel(post)} · {whenOf(post)}</span>
    </Link>
  );
}

function Row({ clientId, post }: { clientId: string; post: Draft }) {
  return (
    <Link href={`/drafts/${post.id}`} className="-mx-2 flex items-center gap-3 rounded-xl px-2 py-2.5 transition-colors duration-150 hover:bg-hover sm:gap-4">
      <PostThumb clientId={clientId} post={post} className="size-12 rounded-[10px]" />
      <span className="min-w-0 flex-1">
        <span className="block truncate font-semibold">{postTitle(post)}</span>
        <span className="block truncate text-xs leading-[18px] text-subtle">{formatLabel(post)}<span className="md:hidden"> · {whenOf(post)}</span></span>
      </span>
      <span className="w-44 flex-none text-[13px] text-muted tabular-nums max-md:hidden" title={zoneOf(post)}>{whenOf(post)}</span>
      <span className="flex-none md:w-44"><StatusPill status={post.status} /></span>
    </Link>
  );
}

function DraftsInner() {
  const { client } = useApp();
  const router = useRouter();
  const canCreate = client.role === "editor" || client.role === "admin";
  const [drafts, setDrafts] = useState<Draft[] | null>(null);
  const [more, setMore] = useState(false);
  const [status, setStatus] = useState("");
  const [find, setFind] = useState("");
  const [list, setList] = useState(() => { try { return localStorage.getItem(VIEW_KEY) === "list"; } catch { return false; } });
  const [caption, setCaption] = useState("");
  const [writing, setWriting] = useState(false);
  // Set when the post was started from a calendar day; it only pre-fills the date in the composer.
  const [date, setDate] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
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
  useEffect(() => {
    const q = new URLSearchParams(window.location.search);
    if (!q.has("compose")) return;
    const day = q.get("date");
    if (isDate(day)) setDate(day);
    box.current?.focus();
  }, []);

  function show(asList: boolean) {
    setList(asList);
    try { localStorage.setItem(VIEW_KEY, asList ? "list" : "grid"); } catch { /* the choice lasts until the page is left */ }
  }

  async function save(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (busy) return;
    const open = (e.nativeEvent as SubmitEvent).submitter?.getAttribute("value") === "open";
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const d = await api<Draft>(`/clients/${client.client_id}/drafts`, {
        method: "POST", body: { caption }, idempotencyKey: key.current,
      });
      key.current = newIdempotencyKey();
      if (open) { router.push(`/drafts/${d.id}${date ? `?date=${date}` : ""}`); return; }
      setCaption("");
      setSaved(true);
      await load();
    } catch (err) {
      setError(errorText(err, "Could not save the draft. Your text is still here."));
    } finally {
      setBusy(false);
    }
  }

  const open = writing || !!caption || !!date;
  const found = drafts?.filter((d) => matchesText(d, find)) ?? null;

  return (
    <div className="page">
      <h1 className="h1">Posts and drafts</h1>
      {canCreate ? (
        <form onSubmit={save} className="mt-4 rounded-2xl border border-field bg-surface transition-colors duration-150 focus-within:border-brand" onFocus={() => setWriting(true)}
          onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) setWriting(false); }}>
          <label className="sr-only" htmlFor="caption">Caption for a new post</label>
          <textarea ref={box} id="caption" name="caption" rows={open ? 4 : 1} value={caption} onChange={(e) => { setCaption(e.target.value); setSaved(false); }}
            className={`block w-full ${open ? "resize-y" : "resize-none"} rounded-2xl bg-transparent px-4 py-3 text-[15px] leading-6 placeholder:text-subtle focus-visible:outline-offset-0 max-sm:text-base`} placeholder="Start a new post: write a caption…" />
          {open && (
            <div className="flex flex-wrap items-center gap-2 border-t border-line px-3 py-2.5">
              {date && (
                <span className="inline-flex items-center gap-1 rounded-lg bg-selected py-0.5 pl-2.5 text-[13px] font-semibold text-brand-ink" data-testid="compose-date">For {dayLabel(date)}
                  <button type="button" aria-label="Remove the date" onClick={() => setDate(null)} className="flex size-7 items-center justify-center rounded-md hover:bg-hover"><Icon name="close" className="size-3.5" /></button></span>
              )}
              <span className="hint flex-1 basis-40 px-1">Saving never schedules or publishes anything.</span>
              <button value="stay" disabled={busy} className="btn">Save draft</button>
              <button value="open" disabled={busy} className="btn btn-primary" data-testid="create-open">Add media and schedule<Icon name="right" /></button>
            </div>
          )}
        </form>
      ) : (
        <p className="mt-2 text-muted">Your role ({client.role}) can read posts but not create them.</p>
      )}
      {error && <Alert tone="error" className="mt-3">{error}</Alert>}
      {saved && <Alert tone="ok" className="mt-3">Draft saved. It is first in the list below.</Alert>}

      <div className="mt-7 flex flex-wrap-reverse items-start justify-between gap-x-6 gap-y-3 border-b border-line">
        <div className="tabs min-w-0" role="group" aria-label="Filter posts">
          {FILTERS.map(([v, label]) => <button key={v} type="button" aria-pressed={status === v} onClick={() => setStatus(v)}>{inMode(label)}</button>)}
        </div>
        <div className="flex items-center gap-2 pb-2.5 max-sm:w-full">
          <label className="relative max-sm:flex-1"><span className="sr-only">Find in the posts shown</span>
            <Icon name="search" className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-subtle" />
            <input type="search" value={find} onChange={(e) => setFind(e.target.value)} placeholder="Find by caption or file" data-testid="find-posts" className="input w-full pl-8 sm:w-56" />
          </label>
          <div className="seg" role="group" aria-label="Layout">
            <button type="button" aria-pressed={!list} aria-label="Grid" onClick={() => show(false)} data-testid="layout-grid" className="px-2!"><Icon name="grid" /></button>
            <button type="button" aria-pressed={list} aria-label="List" onClick={() => show(true)} data-testid="layout-list" className="px-2!"><Icon name="list" /></button>
          </div>
        </div>
      </div>

      {loadError && <Alert tone="error" className="mt-4">Could not load posts. <AlertAction onClick={() => void load()}>Try again</AlertAction></Alert>}
      {found === null ? !loadError && (
        <div className="mt-5 grid grid-cols-2 gap-x-4 gap-y-7 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">{Array.from({ length: 10 }, (_, i) => <div key={i} className="skeleton aspect-square rounded-2xl" />)}</div>
      ) : drafts!.length === 0 ? (
        <EmptyState icon="posts" title={status ? "No posts with this status" : "No posts yet"} testId="empty"
          action={status ? <button type="button" className="btn" onClick={() => setStatus("")}>Show all posts</button> : canCreate && <Link href="/imports" className="btn"><Icon name="upload" />Import a month</Link>}>
          {status ? "Other posts may be in a different state." : canCreate ? "Write a caption above to start one, or bring in a whole month at once." : "Posts will appear here once an editor creates them."}
        </EmptyState>
      ) : found.length === 0 ? (
        <EmptyState icon="search" title="Nothing matches" action={<button type="button" className="btn" onClick={() => setFind("")}>Clear</button>}>
          {more ? `Only the ${drafts!.length} posts loaded so far were searched. Load more to look further back.` : "Try fewer words, or another status."}
        </EmptyState>
      ) : (
        <ul data-testid="draft-list" className={list ? "mt-2 divide-y divide-line" : "mt-5 grid grid-cols-2 gap-x-4 gap-y-7 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6"}>
          {found.map((d) => <li key={d.id} className="min-w-0">{list ? <Row clientId={client.client_id} post={d} /> : <Tile clientId={client.client_id} post={d} />}</li>)}
        </ul>
      )}
      {more && drafts && (
        <div className="mt-8 flex flex-wrap items-center justify-center gap-3"><button type="button" className="btn" onClick={() => void load(drafts.length)}>Load more</button><span className="text-[13px] text-muted">{drafts.length} posts loaded</span></div>
      )}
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
