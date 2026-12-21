import { describe, expect, it } from "vitest";
import { audioType, mixBody, mixProblem, type AudioCapabilities, type AudioTrack, type MixSettings } from "./audio";

const track = { id: "t", duration_ms: 20_000 } as AudioTrack;
const caps = { image_reel_min_ms: 3000, image_reel_max_ms: 90_000 } as AudioCapabilities;
const mix: MixSettings = { track, start: 1.5, end: 12, music: 80, original: 100, mute: false, fadeIn: 1, fadeOut: 2, imageSeconds: 10 };

describe("audio", () => {
  it("declares the type by extension", () => {
    expect(["a.MP3", "b.wav", "c.m4a", "d.ogg"].map(audioType)).toEqual(["audio/mpeg", "audio/wav", "audio/mp4", null]);
  });
  it("sends milliseconds and confirms an image Reel only for images", () => {
    const v = mixBody(mix, { asset_id: "a", kind: "VIDEO" });
    expect(v).toMatchObject({ start_ms: 1500, end_ms: 12000, fade_out_ms: 2000, track_id: "t" });
    expect("image_to_reel" in v).toBe(false);
    expect(mixBody(mix, { asset_id: "a", kind: "IMAGE" })).toMatchObject({ image_to_reel: true, duration_ms: 10_000 });
  });
  it("explains what to fix", () => {
    expect(mixProblem(mix, "VIDEO", caps)).toBeNull();
    expect(mixProblem({ ...mix, end: 2 }, "VIDEO", caps)).toMatch(/one second/);
    expect(mixProblem({ ...mix, end: 30 }, "VIDEO", caps)).toMatch(/ends at 0:20/);
    expect(mixProblem({ ...mix, track: null }, "VIDEO", caps)).toMatch(/Choose a track/);
    expect(mixProblem({ ...mix, track: null, mute: true }, "VIDEO", caps)).toBeNull();
    expect(mixProblem({ ...mix, imageSeconds: 2 }, "IMAGE", caps)).toMatch(/3 to 90/);
  });
});
