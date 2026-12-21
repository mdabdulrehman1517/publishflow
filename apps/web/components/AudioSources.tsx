"use client";

// Where a post's music comes from: a file the company may use, or Instagram's own audio search.
// These render inside the composer's form, so buttons are type="button" and nothing here submits it.

import { useEffect, useRef, useState } from "react";
import { Alert, Icon } from "@/components/ui";
import { api, errorText } from "@/lib/api";
import { audioType, seconds, type AudioCapabilities, type AudioTrack, type AudioUpload, type InstagramAudio } from "@/lib/audio";
import { formatBytes, isTerminal, phaseFromUpload, putFile } from "@/lib/media";

export function Slider({ label, value, onChange, disabled }: {
  label: string; value: number; onChange: (n: number) => void; disabled?: boolean;
}) {
  return (
    <label className="block text-sm">
      <span className="flex justify-between text-zinc-600"><span>{label}</span><span className="tabular-nums">{value}%</span></span>
      <input type="range" min={0} max={100} value={value} disabled={disabled} aria-label={label}
        onChange={(e) => onChange(Number(e.target.value))} className="w-full accent-brand-600" />
    </label>
  );
}

export function Seconds({ label, value, max, onChange }: { label: string; value: number; max?: number; onChange: (n: number) => void }) {
  return (
    <label className="field">{label}
      <input type="number" min={0} max={max} step="any" value={Number.isFinite(value) ? value : ""} aria-label={label}
        onChange={(e) => onChange(e.target.valueAsNumber)} className="input" />
    </label>
  );
}

export function UploadTrack({ base, caps, onAdded }: {
  base: string; caps: AudioCapabilities; onAdded: (t: AudioTrack) => Promise<void>;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [form, setForm] = useState({ title: "", artist: "", basis: "", note: "" });
  const [rights, setRights] = useState(false);
  const [step, setStep] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(true);
  const abort = useRef<(() => void) | null>(null);
  // A checked file is kept, so correcting the title does not upload it again.
  const checked = useRef<{ file: File; asset: string } | null>(null);
  useEffect(() => { alive.current = true; return () => { alive.current = false; abort.current?.(); }; }, []);

  /** Upload, then wait for the server's check. Returns the verified file's id, or null when the page was left. */
  async function verified(f: File, type: string): Promise<string | null> {
    if (checked.current?.file === f) return checked.current.asset;
    const u = await api<AudioUpload>(`${base}/media/uploads`, {
      method: "POST", body: { filename: f.name, content_type: type, size: f.size, purpose: "AUDIO" },
    });
    if (u.put) {
      const h = putFile(f, u.put, (sent, total) => { if (alive.current) setStep(`Uploading ${Math.min(99, Math.floor((sent / total) * 100))}%`); });
      abort.current = h.abort;
      await h.promise;
    }
    let s = await api<AudioUpload>(`${base}/media/uploads/${u.upload_id}/complete`, { method: "POST" });
    while (alive.current && !isTerminal(phaseFromUpload(s))) {
      setStep("Checking the file…");
      await new Promise((r) => setTimeout(r, 1200));
      s = await api<AudioUpload>(`${base}/media/uploads/${u.upload_id}`);
    }
    if (!alive.current) return null;
    if (s.status !== "READY" || !s.asset) throw new Error(s.error ? `${s.error.message} ${s.error.remedy}` : "The file could not be checked. Try again.");
    checked.current = { file: f, asset: s.asset.id };
    return s.asset.id;
  }

  async function add() {
    if (!file) return;
    const type = audioType(file.name);
    if (!type) return setError("Choose an MP3, WAV or M4A file.");
    if (file.size > caps.max_bytes) return setError(`The file is larger than ${formatBytes(caps.max_bytes)}.`);
    setError(null);
    setStep("Preparing…");
    try {
      const asset = await verified(file, type);
      if (!asset) return;
      const t = await api<AudioTrack>(`${base}/audio/tracks`, {
        method: "POST",
        body: { asset_id: asset, title: form.title.trim(), artist: form.artist.trim() || null, rights_basis: form.basis,
          rights_note: form.note.trim() || null, rights_confirmed: true },
      });
      if (alive.current) await onAdded(t);
    } catch (e) {
      if (alive.current) setError(errorText(e, e instanceof Error ? e.message : "The upload failed. Try again."));
    } finally {
      if (alive.current) setStep(null);
    }
  }

  return (
    <div className="space-y-3 text-sm" data-testid="audio-upload">
      <label className="field">Music file (MP3, WAV or M4A, up to {formatBytes(caps.max_bytes)} and {seconds(caps.max_duration_ms)} long)
        <input type="file" accept=".mp3,.wav,.m4a" className="input" data-testid="audio-file" onChange={(e) => {
          const f = e.target.files?.[0] ?? null;
          setFile(f);
          if (f && !form.title) setForm({ ...form, title: f.name.replace(/\.[^.]+$/, "").slice(0, 200) });
        }} />
      </label>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="field">Title
          <input className="input" maxLength={200} value={form.title} data-testid="audio-title" onChange={(e) => setForm({ ...form, title: e.target.value })} /></label>
        <label className="field">Artist (optional)
          <input className="input" maxLength={200} value={form.artist} onChange={(e) => setForm({ ...form, artist: e.target.value })} /></label>
        <label className="field">Why may the company use it?
          <select className="input" value={form.basis} onChange={(e) => setForm({ ...form, basis: e.target.value })} data-testid="audio-basis">
            <option value="">Choose…</option>
            <option value="owned">The company owns it</option>
            <option value="licensed">Licensed for commercial use</option>
            <option value="royalty_free">Royalty-free licence</option>
          </select>
        </label>
        <label className="field">Licence reference (optional)
          <input className="input" maxLength={500} value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} /></label>
      </div>
      <label className="flex items-start gap-2">
        <input type="checkbox" className="mt-0.5 accent-brand-600" checked={rights} onChange={(e) => setRights(e.target.checked)} data-testid="audio-rights" />
        <span>I confirm the company has the rights to use this music commercially on social media. Music saved from Instagram or a streaming service is not allowed.</span>
      </label>
      <div className="flex items-center gap-3">
        <button type="button" className="btn btn-primary" data-testid="audio-add" onClick={() => void add()}
          disabled={!file || !form.title.trim() || !form.basis || !rights || !!step}><Icon name="upload" />Add to library</button>
        {step && <span role="status" className="text-zinc-600">{step}</span>}
      </div>
      {error && <Alert tone="error">{error}</Alert>}
    </div>
  );
}

const NOTE = "rounded-lg bg-zinc-50 p-3 text-sm text-zinc-700";

export function InstagramAudioSearch({ base, caps, reel, onPick }: {
  base: string; caps: AudioCapabilities; reel: boolean; onPick: (a: InstagramAudio, music: number, video: number) => Promise<void>;
}) {
  const [kind, setKind] = useState<"music" | "original_sound">("music");
  const [q, setQ] = useState("");
  const [items, setItems] = useState<InstagramAudio[] | null>(null);
  const [picked, setPicked] = useState<InstagramAudio | null>(null);
  const [vol, setVol] = useState({ music: 100, video: 100 });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!caps.instagram_available) {
    return <p className={NOTE} data-testid="instagram-audio-unavailable">{caps.instagram_unavailable_reason ?? "Instagram audio is not available."} You can use uploaded music instead.</p>;
  }
  if (!reel) return <p className={NOTE}>Instagram audio works on Reels only. Choose the Reel format and save first.</p>;

  async function search() {
    setBusy(true);
    setError(null);
    try {
      const p = new URLSearchParams({ audio_type: kind, ...(q.trim() ? { q: q.trim() } : {}) });
      setItems((await api<{ items: InstagramAudio[] }>(`${base}/audio/instagram?${p}`)).items);
      setPicked(null);
    } catch (e) {
      setError(errorText(e, "The search failed. Try again."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-3 text-sm">
      <div className="flex flex-wrap gap-2">
        <select aria-label="Audio type" className="input" value={kind} onChange={(e) => setKind(e.target.value as typeof kind)}>
          <option value="music">Music</option>
          <option value="original_sound">Original sounds</option>
        </select>
        <input aria-label="Search Instagram audio" placeholder="Search by title or artist" className="input min-w-40 flex-1" value={q}
          onChange={(e) => setQ(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); void search(); } }} />
        <button type="button" className="btn" disabled={busy} onClick={() => void search()}>{busy ? "Searching…" : "Search"}</button>
      </div>
      {error && <Alert tone="error">{error}</Alert>}
      {items?.length === 0 && <p className="text-zinc-600">Instagram returned no matching audio.</p>}
      {items && items.length > 0 && (
        <ul className="max-h-64 space-y-2 overflow-y-auto">
          {items.map((a) => {
            const on = picked?.audio_id === a.audio_id;
            return (
              <li key={a.audio_id} className="rounded-lg border border-zinc-200 p-2.5">
                <label className="flex items-center gap-2">
                  <input type="radio" name="ig-audio" className="accent-brand-600" checked={on} onChange={() => setPicked(a)} />
                  <span className="min-w-0 flex-1 truncate"><strong className="font-medium">{a.title ?? "Untitled"}</strong>
                    {a.artist ? ` · ${a.artist}` : ""}{a.duration_ms ? ` · ${seconds(a.duration_ms)}` : ""}</span>
                </label>
                {on && (a.preview_url ? <audio controls preload="none" className="mt-2 w-full" src={a.preview_url} />
                  : <p className="mt-1 text-xs text-zinc-500">Instagram offers no preview for this audio.</p>)}
              </li>
            );
          })}
        </ul>
      )}
      {picked && (
        <>
          <Slider label="Instagram audio volume" value={vol.music} onChange={(n) => setVol({ ...vol, music: Math.max(1, n) })} />
          <Slider label="Video volume" value={vol.video} onChange={(n) => setVol({ ...vol, video: Math.max(1, n) })} />
          <button type="button" className="btn btn-primary" onClick={() => void onPick(picked, vol.music, vol.video)}>Use this audio</button>
        </>
      )}
      <ul className="list-disc pl-5 text-xs text-zinc-500">{caps.instagram_limitations.map((l) => <li key={l}>{l}</li>)}</ul>
    </div>
  );
}
