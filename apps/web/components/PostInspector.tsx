"use client";

// Calendar drawer: one day's posts, or one post with its media, state and the existing SchedulePanel
// (the only way to change a time from the calendar, so version checks and confirmation always apply).

import Link from "next/link";
import { useEffect, useRef } from "react";
import SchedulePanel from "@/components/SchedulePanel";
import { formatLabel, Icon, PostThumb, StatusPill } from "@/components/ui";
import type { Draft, Membership } from "@/lib/api";
import { isEditable, longDayLabel, timeLabel } from "@/lib/posts";

export type Selection = { day: string } | { post: Draft };

export default function PostInspector({ selection, dayPosts, client, onSelect, onChange, onClose }: {
  selection: Selection; dayPosts: Draft[]; client: Membership;
  onSelect: (s: Selection) => void; onChange: (d: Draft) => void; onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { if (!ref.current?.open) ref.current?.showModal(); }, []);
  const post = "post" in selection ? selection.post : null;
  const shown = post?.schedule?.display ?? post?.schedule;

  return (
    <dialog ref={ref} className="drawer" data-testid="post-inspector" aria-label={post ? "Post details" : "Posts on this day"} onClose={onClose}
      onClick={(e) => { if (e.target === ref.current) ref.current?.close(); }}>
      <div className="flex min-h-full flex-col">
        <div className="sticky top-0 z-10 flex items-center gap-3 border-b border-zinc-200 bg-white px-5 py-4">
          <h2 className="min-w-0 flex-1 text-base font-semibold">
            {post ? (shown ? `${longDayLabel(shown.local_date)}, ${timeLabel(shown.local_time)}` : "Not scheduled")
              : longDayLabel((selection as { day: string }).day)}
          </h2>
          <button className="btn btn-sm" onClick={() => ref.current?.close()} aria-label="Close"><Icon name="close" /></button>
        </div>
        {post ? (
          <div className="space-y-4 p-5">
            <div className="flex flex-wrap items-center gap-2">
              <StatusPill status={post.status} />
              <span className="text-xs text-zinc-500">{formatLabel(post)}{shown ? ` · ${shown.timezone}` : ""}</span>
              {post.external_id && <span className="font-mono text-xs text-zinc-500">{post.external_id}</span>}
            </div>
            {post.media.length > 0 && (
              <div className="flex gap-2 overflow-x-auto pb-1">
                {post.media.map((m) => (
                  <PostThumb key={m.position} clientId={client.client_id} post={{ format: null, media: [m] }}
                    className={post.media.length === 1 ? "h-64 w-64 rounded-xl" : "h-44 w-44 rounded-xl"} />
                ))}
              </div>
            )}
            <p className="text-sm leading-6 break-words whitespace-pre-wrap" data-testid="inspector-caption">{post.caption || "(no caption)"}</p>
            <Link href={`/drafts/${post.id}`} className="btn w-full" data-testid="inspector-open">
              {isEditable(post) ? "Edit in composer" : "View in composer"}<Icon name="right" />
            </Link>
            <SchedulePanel key={post.id} draft={post} client={client} onChange={onChange} />
          </div>
        ) : (
          <ul className="divide-y divide-zinc-100">
            {dayPosts.map((d) => (
              <li key={d.id}>
                <button className="flex w-full items-center gap-3 px-5 py-3 text-left hover:bg-zinc-50" onClick={() => onSelect({ post: d })}>
                  <PostThumb clientId={client.client_id} post={d} className="h-11 w-11 rounded-lg" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium">{d.caption || "(no caption)"}</span>
                    <span className="text-xs text-zinc-500">{timeLabel(d.schedule!.display!.local_time)} · {formatLabel(d)}</span>
                  </span>
                  <StatusPill status={d.status} />
                </button>
              </li>
            ))}
            {dayPosts.length === 0 && <li className="p-5 text-sm text-zinc-500">No posts match this filter on this day.</li>}
          </ul>
        )}
      </div>
    </dialog>
  );
}
