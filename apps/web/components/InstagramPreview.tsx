"use client";

// Approximate look of the post on a phone, from the media and caption in the editor right now. It shows no
// likes, followers or comments (there are none), and it is a layout aid, not a verification of the media.

import { useEffect, useState } from "react";
import type { MediaItem } from "@/components/MediaPanel";
import { Icon } from "@/components/ui";
import type { PostFormat } from "@/lib/media";

function Caption({ text }: { text: string }) {
  return <>{text.split(/([#@][\p{L}\p{N}_.]+)/u).map((t, i) => (i % 2 ? <span key={i} className="text-brand-700">{t}</span> : t))}</>;
}

export default function InstagramPreview({ clientId, handle, format, items, caption }: {
  clientId: string; handle: string | null; format: PostFormat | null; items: MediaItem[]; caption: string;
}) {
  const [index, setIndex] = useState(0);
  const [broken, setBroken] = useState<string | null>(null);
  const shown = items.filter((it) => it.phase !== "rejected" && it.phase !== "cancelled");
  useEffect(() => { setIndex((i) => Math.min(i, Math.max(0, shown.length - 1))); }, [shown.length]);
  const item = shown[index];
  const src = item && (item.phase === "ready" && item.assetId ? `/api/clients/${clientId}/assets/${item.assetId}/preview` : item.localUrl);
  const tall = format === "STORY" || format === "REEL";
  const name = handle ?? "your_account";

  const media = (
    <div className={`relative flex items-center justify-center overflow-hidden bg-zinc-100 ${tall ? "aspect-[9/16]" : "aspect-square"}`}>
      {!item ? (
        <span className="px-8 text-center text-sm text-zinc-500"><Icon name="image" className="mx-auto mb-2 h-7 w-7" />Add media to see it here</span>
      ) : !src || broken === src ? (
        <span className="px-8 text-center text-sm text-zinc-500">
          <Icon name={item.kind === "VIDEO" ? "video" : "image"} className="mx-auto mb-2 h-7 w-7" />
          {broken === src && src ? "This preview could not be loaded" : item.kind === "VIDEO" ? "Video preview appears after verification" : "No preview available"}
        </span>
      ) : item.kind === "VIDEO" ? (
        <video key={src} src={src} controls muted playsInline preload="metadata" onError={() => setBroken(src)} className="h-full w-full object-cover" />
      ) : (
        <img key={src} src={src} alt="" onError={() => setBroken(src)} className="h-full w-full object-cover" />
      )}
      {item && item.phase !== "ready" && (
        <span className="pill absolute top-2 left-2 bg-zinc-900/80 text-white">Not verified yet</span>
      )}
      {shown.length > 1 && (
        <>
          <span className="pill absolute top-2 right-2 bg-zinc-900/70 text-white tabular-nums">{index + 1}/{shown.length}</span>
          {index > 0 && <button type="button" aria-label="Previous item" onClick={() => setIndex(index - 1)} className="absolute left-2 rounded-full bg-white/90 p-1.5 shadow-card"><Icon name="left" /></button>}
          {index < shown.length - 1 && <button type="button" aria-label="Next item" onClick={() => setIndex(index + 1)} className="absolute right-2 rounded-full bg-white/90 p-1.5 shadow-card"><Icon name="right" /></button>}
        </>
      )}
    </div>
  );

  return (
    <section className="card p-5" aria-labelledby="preview-h" data-testid="instagram-preview">
      <h2 id="preview-h" className="mb-3 text-sm font-semibold">Preview</h2>
      <div className={`mx-auto overflow-hidden rounded-xl border border-zinc-200 bg-white ${tall ? "max-w-52" : "max-w-72"}`}>
        <div className="flex items-center gap-2 px-3 py-2.5 text-sm">
          <span aria-hidden="true" className="flex h-7 w-7 items-center justify-center rounded-full bg-brand-600 text-xs font-semibold text-white uppercase">{name[0]}</span>
          <span className="truncate font-semibold">{name}</span>
        </div>
        {media}
        {format !== "STORY" && (
          <div className="px-3 py-2.5 text-sm">
            <div aria-hidden="true" className="flex gap-3 text-zinc-800">
              <Icon name="heart" className="h-5 w-5" /><Icon name="comment" className="h-5 w-5" /><Icon name="send" className="h-5 w-5" /><Icon name="bookmark" className="ml-auto h-5 w-5" />
            </div>
            <p className="mt-2 max-h-40 overflow-y-auto break-words whitespace-pre-wrap" data-testid="preview-caption">
              <span className="font-semibold">{name}</span>{" "}
              {caption ? <Caption text={caption} /> : <span className="text-zinc-400">Your caption appears here</span>}
            </p>
          </div>
        )}
      </div>
      <p className="mt-3 text-center text-xs text-zinc-500">
        Approximate layout. {format === "STORY" && caption ? "Captions are not shown on stories." : "Instagram may crop differently."}
      </p>
    </section>
  );
}
