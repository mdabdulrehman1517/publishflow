"use client";

// Calendar drawer: one day's posts, or one post with its media, state and the existing SchedulePanel
// (the only way to change a time from the calendar, so version checks and confirmation always apply).

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import SchedulePanel from "@/components/SchedulePanel";
import { formatLabel, Icon, IconButton, PostThumb, StatusPill } from "@/components/ui";
import type { Draft, Membership } from "@/lib/api";
import { isEditable, longDayLabel, postTitle, timeLabel } from "@/lib/posts";

export type Selection = { day: string } | { post: Draft };

export default function PostInspector({ selection, dayPosts, client, canAdd = false, onSelect, onChange, onClose }: {
  selection: Selection; dayPosts: Draft[]; client: Membership; canAdd?: boolean;
  onSelect: (s: Selection) => void; onChange: (d: Draft) => void; onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [from, setFrom] = useState<string | null>("day" in selection ? selection.day : null);  // where "Back" goes
  useEffect(() => { if (!ref.current?.open) ref.current?.showModal(); }, []);
  const post = "post" in selection ? selection.post : null;
  const shown = post?.schedule?.display ?? post?.schedule;

  return (
    <dialog ref={ref} className="drawer" data-testid="post-inspector" aria-label={post ? "Post details" : "Posts on this day"} onClose={onClose}
      onClick={(e) => { if (e.target === ref.current) ref.current?.close(); }}>
      <div className="flex min-h-full flex-col">
        <div className="sticky top-0 z-10 flex min-h-14 items-center gap-2 border-b border-line bg-surface py-2 pr-3 pl-5">
          {post && from && <IconButton icon="left" label="Back to the day" tip={null} className="btn-ghost -ml-3" onClick={() => onSelect({ day: from })} />}
          <h2 className="min-w-0 flex-1 text-base leading-6 font-[650]">
            {post ? (shown ? <>{longDayLabel(shown.local_date)}<span className="block text-[13px] leading-[18px] font-medium text-muted">{timeLabel(shown.local_time)} · {shown.timezone.replaceAll("_", " ")}</span></> : "Not scheduled")
              : longDayLabel((selection as { day: string }).day)}
          </h2>
          <IconButton icon="close" label="Close" tip={null} className="btn-ghost" onClick={() => ref.current?.close()} />
        </div>
        {post ? (
          <div className="space-y-5 p-5">
            {post.media.length > 0 && (
              <div className="-mx-5 flex snap-x gap-2 overflow-x-auto px-5">
                {post.media.map((m) => (
                  <PostThumb key={m.position} clientId={client.client_id} post={{ format: null, media: [m] }}
                    className={`snap-center rounded-xl ${post.media.length === 1 ? "aspect-square w-full" : "size-52"}`} />
                ))}
              </div>
            )}
            <div>
              <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
                <StatusPill status={post.status} /><span>{formatLabel(post)}</span>
                {post.external_id && <span title="Import reference">{post.external_id}</span>}
              </div>
              <p className="mt-3 leading-[22px] break-words whitespace-pre-wrap" data-testid="inspector-caption">{postTitle(post)}</p>
            </div>
            <Link href={`/drafts/${post.id}`} className="btn w-full" data-testid="inspector-open">{isEditable(post) ? "Edit post" : "View post"}<Icon name="right" /></Link>
            <div className="border-t border-line pt-5"><SchedulePanel key={post.id} draft={post} client={client} onChange={onChange} /></div>
          </div>
        ) : (
          <div className="p-3">
            <ul>
              {dayPosts.map((d) => (
                <li key={d.id}>
                  <button type="button" className="flex w-full items-center gap-3 rounded-xl p-2 text-left transition-colors duration-150 hover:bg-hover"
                    onClick={() => { setFrom((selection as { day: string }).day); onSelect({ post: d }); }}>
                    <PostThumb clientId={client.client_id} post={d} className="size-14 rounded-[10px]" />
                    <span className="min-w-0 flex-1">
                      <span className="font-[650] tabular-nums">{timeLabel(d.schedule!.display!.local_time)}</span>
                      <span className="block truncate">{postTitle(d)}</span>
                      <span className="block text-xs leading-4 text-subtle">{formatLabel(d)}</span>
                    </span>
                    <StatusPill status={d.status} />
                  </button>
                </li>
              ))}
              {dayPosts.length === 0 && <li className="p-2 text-muted">No posts match this filter on this day.</li>}
            </ul>
            {canAdd && <Link href={`/drafts?compose=1&date=${(selection as { day: string }).day}`} className="btn mt-3 w-full"><Icon name="plus" />Create a post for this day</Link>}
          </div>
        )}
      </div>
    </dialog>
  );
}
