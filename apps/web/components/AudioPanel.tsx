"use client";

// The sound of a post: keep the original, mix in music from the company library (in the media worker), or attach
// Instagram's own audio where the connected account supports it. A finished mix only changes the post when the person
// chooses "Use this version"; the original file is always kept.

import { useCallback, useEffect, useRef, useState } from "react";
import { InstagramAudioSearch, Seconds, Slider, UploadTrack } from "@/components/AudioSources";
import { Alert, Icon, IconButton, Progress, Tag } from "@/components/ui";
import { api, errorText, type Draft } from "@/lib/api";
import {
  mixBody, mixProblem, seconds, type AudioCapabilities, type AudioRender, type AudioTrack, type MixSettings,
} from "@/lib/audio";
import type { DraftMedia, PostFormat } from "@/lib/media";

type Source = Pick<DraftMedia, "asset_id" | "kind">;
const TABS = [["library", "Music library"], ["upload", "Upload music"], ["instagram", "Instagram audio"]] as const;
const START: MixSettings = { track: null, start: 0, end: 0, music: 100, original: 100, mute: false, fadeIn: 0, fadeOut: 0, imageSeconds: 10 };
const wholeTrack = (t: AudioTrack) => ({ track: t, start: 0, end: Math.floor(t.duration_ms / 100) / 10 });

export default function AudioPanel({ clientId, draft, editable, unsaved, onSaved }: {
  clientId: string; draft: Draft; editable: boolean;
  /** Mixing and choosing audio work on the saved post, so unsaved edits are never lost or silently included. */
  unsaved: boolean; onSaved: (d: Draft) => void;
}) {
  const [caps, setCaps] = useState<AudioCapabilities | null>(null);
  const [tracks, setTracks] = useState<AudioTrack[]>([]);
  const [renders, setRenders] = useState<AudioRender[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [tab, setTab] = useState<(typeof TABS)[number][0]>("library");
  const [mix, setMix] = useState<MixSettings>(START);
  const [asReel, setAsReel] = useState(false);
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const alive = useRef(true);
  const base = `/clients/${clientId}`;
  const mine = `${base}/drafts/${draft.id}/audio-renders`;

  const loadTracks = useCallback(async () => {
    const r = await api<{ items: AudioTrack[] }>(`${base}/audio/tracks`);
    if (alive.current) setTracks(r.items);
  }, [base]);
  const loadRenders = useCallback(async () => {
    const r = await api<{ items: AudioRender[] }>(mine);
    if (alive.current) setRenders(r.items);
  }, [mine]);

  useEffect(() => {
    alive.current = true;
    Promise.all([api<AudioCapabilities>(`${base}/audio/capabilities`).then((c) => { if (alive.current) setCaps(c); }), loadTracks(), loadRenders()])
      .catch((e) => { if (alive.current) setError(errorText(e, "Audio options could not be loaded. Reload the page to try again.")); });
    return () => { alive.current = false; };
  }, [base, loadTracks, loadRenders]);

  // Poll while the worker is creating a version.
  const working = renders.some((r) => r.status === "QUEUED" || r.status === "RUNNING");
  useEffect(() => {
    if (!working) return;
    const t = setInterval(() => { void loadRenders().catch(() => undefined); }, 2000);
    return () => clearInterval(t);
  }, [working, loadRenders]);

  const audio = draft.audio;
  const used = audio?.mode === "mixed" ? renders.find((r) => r.id === audio.render_id) : undefined;
  const only = draft.media.length === 1 ? draft.media[0] : null;
  // A new mix always starts again from the file the person uploaded, never from an earlier mix.
  const source: Source | null = !only ? null
    : used ? { asset_id: used.source_asset_id, kind: used.kind === "IMAGE_REEL" ? "IMAGE" : "VIDEO" } : only;
  const locked = !editable || unsaved || busy;
  const set = (p: Partial<MixSettings>) => setMix((m) => ({ ...m, ...p }));
  const problem = caps && source ? mixProblem(mix, source.kind, caps) : null;
  const shown = renders.filter((r) => r.status !== "DONE" || r.output_asset_id !== only?.asset_id).slice(0, 3);

  async function act(fn: () => Promise<string>, fallback: string) {
    setBusy(true);
    setError(null);
    setNote(null);
    try {
      const done = await fn();
      if (alive.current) setNote(done);
    } catch (e) {
      if (alive.current) setError(errorText(e, fallback));
    } finally {
      if (alive.current) setBusy(false);
    }
  }

  const save = (body: { format: PostFormat | null; media: string[]; audio: Record<string, unknown> }, done: string) => act(async () => {
    const d = await api<Draft>(`${base}/drafts/${draft.id}`, {
      method: "PATCH", body: { caption: draft.caption, expected_revision: draft.revision, ...body },
    });
    if (alive.current) onSaved(d);
    return done;
  }, "Could not save the choice. Nothing was changed.");

  const create = () => act(async () => {
    await api<AudioRender>(mine, { method: "POST", body: mixBody(mix, source!) });
    await loadRenders();
    return "Creating the new version. This page updates by itself.";
  }, "Could not start. Nothing was changed.");

  const use = (r: AudioRender) => save(
    { format: r.kind === "IMAGE_REEL" ? "REEL" : draft.format, media: [r.output_asset_id!], audio: { mode: "mixed", render_id: r.id } },
    "The post now uses this version.");

  const original = () => save(used
    ? { format: used.kind === "IMAGE_REEL" ? "FEED_IMAGE" : draft.format, media: [used.source_asset_id], audio: { mode: "original" } }
    : { format: draft.format, media: draft.media.map((m) => m.asset_id), audio: { mode: "original" } },
  "The post uses its original audio.");

  const archive = (t: AudioTrack) => act(async () => {
    await api(`${base}/audio/tracks/${t.id}/archive`, { method: "POST" });
    if (mix.track?.id === t.id) set({ track: null });
    await loadTracks();
    return `${t.title} was removed from the library. Finished posts keep their sound.`;
  }, "Could not remove the track.");

  if (!caps && !error) return <section data-testid="audio-panel"><div className="skeleton h-14" /></section>;
  return (
    <section aria-labelledby="audio-h" data-testid="audio-panel">
      <div className="flex flex-wrap items-center gap-3">
        <h2 id="audio-h" className="h2">Audio</h2>
        <Tag tone="neutral" data-testid="audio-mode">
          {audio?.mode === "mixed" ? "Mixed audio" : audio?.mode === "instagram" ? `Instagram audio: ${audio.title ?? "selected"}` : "Original audio"}
        </Tag>
        <span className="flex-1" />
        {audio && audio.mode !== "original" && editable && (
          <button type="button" disabled={locked || (audio.mode === "mixed" && !used)} onClick={() => void original()}
            className="btn btn-sm" data-testid="audio-original">Use original audio</button>
        )}
        {source && editable && caps && (
          <button type="button" className="btn btn-sm" aria-expanded={open} aria-controls="audio-options" onClick={() => setOpen(!open)} data-testid="audio-open">
            <Icon name="music" />{open ? "Hide options" : "Add or change music"}</button>
        )}
      </div>

      {!source && (
        <p className="mt-2 text-muted">
          {draft.media.length === 0 ? "Add one video or image and save, then choose its audio here."
            : "Music can be added to a post with one video or one image. Carousels keep the sound of their videos."}
        </p>
      )}
      {source && open && unsaved && editable && <p className="mt-3 rounded-xl bg-warn-soft p-3 text-warn-ink">Save your changes first, then choose the audio.</p>}

      {open && source && editable && caps && (
        <fieldset id="audio-options" disabled={locked} className="mt-3 min-w-0 space-y-5 rounded-2xl border border-line p-4">
          <div role="group" aria-label="Music source" className="tabs border-b border-line">
            {TABS.map(([id, label]) => (
              <button key={id} type="button" aria-pressed={tab === id} onClick={() => setTab(id)} data-testid={`audio-tab-${id}`}>{label}</button>
            ))}
          </div>

          {tab === "library" && tracks.length === 0 && <p className="text-muted">No music yet. Upload a file your company may use.</p>}
          {tab === "library" && tracks.length > 0 && (
            <ul className="-mx-1 max-h-72 space-y-1.5 overflow-y-auto px-1" data-testid="audio-tracks">
              {tracks.map((t) => {
                const on = mix.track?.id === t.id;
                return (
                  <li key={t.id} className={`rounded-xl border p-2.5 ${on ? "border-brand bg-selected" : "border-line"}`}>
                    <div className="flex items-center gap-2">
                      <label className="flex min-w-0 flex-1 items-center gap-2">
                        <input type="radio" name="track" checked={on} onChange={() => set(wholeTrack(t))} />
                        <span className="min-w-0"><span className="block truncate font-medium">{t.title}</span>
                          <span className="block truncate text-xs text-subtle">{t.artist ? `${t.artist} · ` : ""}{seconds(t.duration_ms)} · {t.rights_basis.replace("_", " ")}</span></span>
                      </label>
                      <IconButton icon="trash" label={`Remove ${t.title}`} tip={null} className="btn-ghost btn-sm" onClick={() => void archive(t)} />
                    </div>
                    {on && <audio controls preload="metadata" className="mt-2 w-full" src={`/api${base}/assets/${t.asset_id}/preview`} aria-label={`Preview ${t.title}`} />}
                  </li>
                );
              })}
            </ul>
          )}
          {tab === "upload" && (
            <UploadTrack base={base} caps={caps} onAdded={async (t) => {
              await loadTracks();
              set(wholeTrack(t));
              setTab("library");
              setNote(`${t.title} is in the music library and selected.`);
            }} />
          )}
          {tab === "instagram" && (
            <InstagramAudioSearch base={base} caps={caps} reel={draft.format === "REEL"} onPick={(a, music, video) => save({
              format: draft.format, media: draft.media.map((m) => m.asset_id),
              audio: { mode: "instagram", audio_id: a.audio_id, title: a.title, artist: a.artist, audio_volume: music, video_volume: video },
            }, "Instagram adds this audio when the Reel is published.")} />
          )}

          {tab !== "instagram" && (
            <div className="space-y-4 border-t border-line pt-4">
              {mix.track && (
                <>
                  <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                    <Seconds label="Start (s)" value={mix.start} onChange={(start) => set({ start })} />
                    <Seconds label="End (s)" value={mix.end} max={mix.track.duration_ms / 1000} onChange={(end) => set({ end })} />
                    <Seconds label="Fade in (s)" value={mix.fadeIn} max={10} onChange={(fadeIn) => set({ fadeIn })} />
                    <Seconds label="Fade out (s)" value={mix.fadeOut} max={10} onChange={(fadeOut) => set({ fadeOut })} />
                  </div>
                  <Slider label="Music volume" value={mix.music} onChange={(music) => set({ music })} />
                </>
              )}
              {source.kind === "VIDEO" ? (
                <>
                  <Slider label="Original audio volume" value={mix.mute ? 0 : mix.original} disabled={mix.mute} onChange={(o) => set({ original: o })} />
                  <label className="flex items-center gap-2.5">
                    <input type="checkbox" checked={mix.mute} onChange={(e) => set({ mute: e.target.checked })} />Mute the original audio
                  </label>
                </>
              ) : (
                <div className="space-y-3 rounded-xl bg-sunken p-3">
                  <label className="flex items-start gap-2">
                    <input type="checkbox" className="mt-0.5" checked={asReel} onChange={(e) => setAsReel(e.target.checked)} data-testid="image-reel-confirm" />
                    <span>Create a Reel from this image. The image and the music become a vertical video, and the post becomes a Reel.</span>
                  </label>
                  {asReel && <Seconds label="Reel length (s)" value={mix.imageSeconds} max={caps.image_reel_max_ms / 1000} onChange={(imageSeconds) => set({ imageSeconds })} />}
                </div>
              )}
              <div className="flex flex-wrap items-center gap-3">
                <button type="button" className="btn btn-primary" data-testid="audio-create" onClick={() => void create()}
                  disabled={!!problem || working || (source.kind === "IMAGE" && !asReel)}>
                  {working ? "Creating…" : "Create preview"}
                </button>
                <span className="text-xs text-subtle">{problem ?? "The post changes only when you choose “Use this version”."}</span>
              </div>
            </div>
          )}
        </fieldset>
      )}

      {source && shown.map((r) => (
        <div key={r.id} className="mt-3 rounded-xl border border-line p-3" data-testid="audio-render" data-status={r.status}>
          <p className={r.status === "FAILED" ? "text-bad-ink" : "font-semibold"}>
            {r.status === "DONE" ? "New version ready"
              : r.status === "FAILED" ? r.error_message ?? "The version could not be created. Try again."
                : r.status === "QUEUED" ? "Waiting for the media worker…" : "Creating the video with the selected audio…"}
          </p>
          {(r.status === "QUEUED" || r.status === "RUNNING") && <span className="mt-2.5 block"><Progress label="Creating the new version" /></span>}
          {r.status === "DONE" && r.output_asset_id && (
            <>
              <video controls playsInline preload="metadata" className="mt-2 max-h-80 w-full rounded-xl bg-black"
                src={`/api${base}/assets/${r.output_asset_id}/preview`} data-testid="audio-render-preview" />
              {editable && <button type="button" disabled={locked} onClick={() => void use(r)} className="btn btn-primary mt-2" data-testid="audio-use">Use this version</button>}
            </>
          )}
        </div>
      ))}
      {note && <Alert tone="ok" className="mt-3">{note}</Alert>}
      {error && <Alert tone="error" className="mt-3" testId="audio-error">{error}</Alert>}
    </section>
  );
}
