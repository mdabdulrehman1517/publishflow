"use client";

// Approximate look of the post on a phone, from the media and caption in the editor right now. It shows no
// likes, followers or comments (there are none), and it is a layout aid, not a verification of the media.

import { useEffect, useState } from "react";
import type { MediaItem } from "@/components/MediaPanel";
import { Icon } from "@/components/ui";
import type { PostFormat } from "@/lib/media";

function Caption({ text }: { text: string }) {
  return <>{text.split(/([#@][\p{L}\p{N}_.]+)/u).map((t, i) => (i % 2 ? <span key={i} className="text-info-ink">{t}</span> : t))}</>;
}

/** A feed post keeps its own shape between 4:5 and 1.91:1; a carousel takes the shape of its first item. */
function feedRatio(item: MediaItem | undefined): number {
  const w = item?.asset?.width, h = item?.asset?.height;
  return w && h ? Math.min(1.91, Math.max(0.8, w / h)) : 1;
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
  const arrow = "absolute top-1/2 flex size-8 -translate-y-1/2 items-center justify-center rounded-full bg-white/90 text-[#1c1a24] shadow-low hover:bg-white pointer-coarse:size-11";

  return (
    <section aria-labelledby="preview-h" data-testid="instagram-preview">
      <h2 id="preview-h" className="h2 mb-3">Preview</h2>
      <div className={`mx-auto overflow-hidden rounded-2xl border border-line-strong bg-surface ${tall ? "max-w-60" : "max-w-sm"}`}>
        <div className="flex items-center gap-2.5 px-3 py-2.5">
          <span aria-hidden="true" className="flex size-7 items-center justify-center rounded-full bg-neutral-soft text-xs font-bold text-neutral-ink uppercase">{name[0]}</span>
          <span className="truncate text-[13px] font-bold">{name}</span>
        </div>
        <div style={{ aspectRatio: tall ? 9 / 16 : feedRatio(shown[0]) }} className="relative flex items-center justify-center overflow-hidden bg-neutral-soft">
          {!item ? (
            <span className="px-8 text-center text-[13px] text-muted"><Icon name="image" className="mx-auto mb-2 size-7" />Add media to see it here</span>
          ) : !src || broken === src ? (
            <span className="px-8 text-center text-[13px] text-muted">
              <Icon name={item.kind === "VIDEO" ? "video" : "image"} className="mx-auto mb-2 size-7" />
              {broken === src && src ? "This preview could not be loaded" : item.kind === "VIDEO" ? "Video preview appears after verification" : "No preview available"}
            </span>
          ) : item.kind === "VIDEO" ? (
            <video key={src} src={src} controls muted playsInline preload="metadata" onError={() => setBroken(src)} className="size-full object-cover" />
          ) : (
            <img key={src} src={src} alt="" onError={() => setBroken(src)} className="size-full object-cover" />
          )}
          {item && item.phase !== "ready" && <span className="pill absolute top-2.5 left-2.5 bg-[#15131c]/85 text-white">Not verified yet</span>}
          {shown.length > 1 && (
            <>
              <span className="pill absolute top-2.5 right-2.5 bg-[#15131c]/75 text-white tabular-nums">{index + 1}/{shown.length}</span>
              {index > 0 && <button type="button" aria-label="Previous item" onClick={() => setIndex(index - 1)} className={`left-2 ${arrow}`}><Icon name="left" /></button>}
              {index < shown.length - 1 && <button type="button" aria-label="Next item" onClick={() => setIndex(index + 1)} className={`right-2 ${arrow}`}><Icon name="right" /></button>}
            </>
          )}
        </div>
        {format !== "STORY" && (
          <div className="px-3 pt-2.5 pb-3">
            <div aria-hidden="true" className="flex gap-3.5"><Icon name="heart" className="size-[22px]" /><Icon name="comment" className="size-[22px]" /><Icon name="send" className="size-[22px]" /><Icon name="bookmark" className="ml-auto size-[22px]" /></div>
            <p className="mt-2 max-h-40 overflow-y-auto text-[13px] leading-[18px] break-words whitespace-pre-wrap" data-testid="preview-caption" tabIndex={caption.length > 300 ? 0 : undefined}>
              <span className="font-bold">{name}</span>{" "}{caption ? <Caption text={caption} /> : <span className="text-subtle">Your caption appears here</span>}
            </p>
          </div>
        )}
      </div>
      <p className="hint mt-3 text-center">Approximate layout. {format === "STORY" && caption ? "Captions are not shown on stories." : "Instagram may crop differently."}</p>
    </section>
  );
}
