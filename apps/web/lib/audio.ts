// Music for a post. Mixing happens in the media worker: the browser only sends the choices and shows the result.

import type { Upload } from "./media";

export type AudioChoice =
  | { mode: "original" }
  | { mode: "mixed"; render_id: string }
  | { mode: "instagram"; audio_id: string; title: string | null; artist: string | null; audio_volume: number; video_volume: number };

export type AudioCapabilities = {
  accepted_types: string[]; max_bytes: number; max_duration_ms: number; image_reel_min_ms: number; image_reel_max_ms: number;
  instagram_available: boolean; instagram_unavailable_reason: string | null; instagram_limitations: string[];
};
export type AudioTrack = {
  id: string; asset_id: string; title: string; artist: string | null; duration_ms: number; content_type: string;
  byte_size: number; rights_basis: string; rights_note: string | null; rights_confirmed_at: string; created_at: string;
};
export type AudioRender = {
  id: string; kind: "VIDEO_MIX" | "IMAGE_REEL"; status: "QUEUED" | "RUNNING" | "DONE" | "FAILED";
  source_asset_id: string; output_asset_id: string | null; config: Record<string, number | boolean>; created_at: string;
  error_code: string | null; error_message: string | null;
};
export type InstagramAudio = {
  audio_id: string; title: string | null; artist: string | null; duration_ms: number | null; audio_type: string;
  artwork_url: string | null; preview_url: string | null;
};
export type AudioUpload = Omit<Upload, "purpose"> & { purpose: "AUDIO" };

const TYPES: Record<string, string> = { mp3: "audio/mpeg", wav: "audio/wav", m4a: "audio/mp4" };
/** Browsers name the same audio file differently (audio/x-m4a, audio/wave, …): declare it by extension. */
export const audioType = (filename: string): string | null => TYPES[filename.toLowerCase().split(".").pop() ?? ""] ?? null;

export const seconds = (ms: number): string => `${Math.floor(ms / 60000)}:${String(Math.floor(ms / 1000) % 60).padStart(2, "0")}`;

export type MixSettings = {
  track: AudioTrack | null; start: number; end: number; music: number; original: number; mute: boolean;
  fadeIn: number; fadeOut: number; imageSeconds: number;
};
/** Request body for one mix (seconds in the form, milliseconds on the wire). An empty fade means no fade. */
export function mixBody(m: MixSettings, source: { asset_id: string; kind: "IMAGE" | "VIDEO" }) {
  const ms = (s: number) => Math.round((s || 0) * 1000);
  return {
    source_asset_id: source.asset_id, track_id: m.track?.id ?? null, start_ms: ms(m.start), end_ms: m.track ? ms(m.end) : null,
    music_volume: m.music, original_volume: m.original, mute_original: m.mute,
    fade_in_ms: ms(m.fadeIn), fade_out_ms: ms(m.fadeOut),
    ...(source.kind === "IMAGE" ? { image_to_reel: true, duration_ms: ms(m.imageSeconds) } : {}),
  };
}
/** The first thing to fix before mixing, or null. The server checks everything again. */
export function mixProblem(m: MixSettings, kind: "IMAGE" | "VIDEO", caps: AudioCapabilities): string | null {
  if (m.track) {
    if (![m.start, m.end].every(Number.isFinite) || m.start < 0 || m.end - m.start < 1) return "Select at least one second of the track.";
    if (m.end * 1000 > m.track.duration_ms + 50) return `The track ends at ${seconds(m.track.duration_ms)}.`;
    if ([m.fadeIn, m.fadeOut].some((f) => f < 0 || f > 10)) return "A fade can be up to 10 seconds long.";
  } else if (kind === "IMAGE") return "Choose a track.";
  else if (!m.mute && m.original === 100) return "Choose a track, or change the original sound.";
  if (kind === "IMAGE" && !(m.imageSeconds * 1000 >= caps.image_reel_min_ms && m.imageSeconds * 1000 <= caps.image_reel_max_ms)) {
    return `The Reel must be ${caps.image_reel_min_ms / 1000} to ${caps.image_reel_max_ms / 1000} seconds long.`;
  }
  return null;
}
