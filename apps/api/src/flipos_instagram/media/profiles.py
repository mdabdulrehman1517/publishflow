"""Versioned validation profiles for each post format, and the composed-draft check.

IMPORTANT: every number here is a LOCAL DEMO LIMIT, not a provider fact. The login product and Graph
version are unconfirmed (docs/instagram/decisions.md), so no Meta limit is asserted. Changing a value
means bumping PROFILE_VERSION. The same numbers are published by /media/capabilities, and the web
client checks against them, so server and UI agree at every boundary (T3-09).

All checks are pure functions over verified asset metadata. Dimensions are NORMALIZED (display
orientation applied: a 1920x1080 stream rotated 90 degrees is 1080x1920).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from fractions import Fraction

from ..settings import get_settings

PROFILE_VERSION = "local-demo-v1"
VALIDATOR_VERSION = "verify-v1"

IMAGE_TYPES = ("image/jpeg", "image/png")  # PNG is converted to JPEG explicitly (see media.md)
VIDEO_TYPES = ("video/mp4", "video/quicktime")
AUDIO_TYPES = ("audio/mpeg", "audio/wav", "audio/mp4")   # MP3, WAV, M4A: music library only, never post media
VIDEO_CODECS = ("h264", "hevc")
AUDIO_CODECS = ("aac",)


@dataclass(frozen=True)
class ImageRules:
    min_width: int            # px
    max_width: int            # px
    min_aspect: Fraction      # width / height, inclusive
    max_aspect: Fraction


@dataclass(frozen=True)
class VideoRules:
    min_duration_ms: int
    max_duration_ms: int
    min_aspect: Fraction
    max_aspect: Fraction
    max_side: int             # px, longest normalized side
    min_fps_milli: int        # frames per 1000 s
    max_fps_milli: int


@dataclass(frozen=True)
class FormatRules:
    min_items: int
    max_items: int
    image: ImageRules | None
    video: VideoRules | None
    live_verified: bool = False  # never true until checked against the confirmed provider version


@dataclass
class Issue:
    code: str
    message: str
    suggestion: str
    field: str = "media"
    item: int | None = None  # 1-based position, when it concerns one item

    def as_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass
class Composition:
    state: str  # "none" | "incomplete" | "complete" | "invalid"
    issues: list[Issue] = field(default_factory=list)  # blocking (invalid content)
    notes: list[Issue] = field(default_factory=list)   # non-blocking (incomplete work)


_FEED_IMAGE = ImageRules(min_width=320, max_width=8192, min_aspect=Fraction(4, 5), max_aspect=Fraction(191, 100))
_STORY_IMAGE = ImageRules(min_width=320, max_width=8192, min_aspect=Fraction(1, 2), max_aspect=Fraction(2, 1))


def rules() -> dict[str, FormatRules]:
    max_items = get_settings().carousel_max_items
    return {
        "FEED_IMAGE": FormatRules(1, 1, _FEED_IMAGE, None),
        "CAROUSEL": FormatRules(
            2, max_items, _FEED_IMAGE,
            VideoRules(3_000, 60_000, Fraction(4, 5), Fraction(191, 100), 1920, 23_000, 60_000)),
        "REEL": FormatRules(
            1, 1, None, VideoRules(3_000, 90_000, Fraction(9, 16), Fraction(1, 1), 1920, 23_000, 60_000)),
        "STORY": FormatRules(
            1, 1, _STORY_IMAGE, VideoRules(1_000, 60_000, Fraction(1, 2), Fraction(2, 1), 1920, 23_000, 60_000)),
    }


def _frac(f: Fraction) -> dict:
    return {"num": f.numerator, "den": f.denominator, "value": round(float(f), 4)}


def capabilities() -> dict:
    s = get_settings()
    out = {}
    for name, r in rules().items():
        out[name] = {
            "min_items": r.min_items, "max_items": r.max_items, "live_verified": r.live_verified,
            "accepts": [k for k, v in (("IMAGE", r.image), ("VIDEO", r.video)) if v],
            "image": None if r.image is None else {
                "min_width_px": r.image.min_width, "max_width_px": r.image.max_width,
                "min_aspect": _frac(r.image.min_aspect), "max_aspect": _frac(r.image.max_aspect)},
            "video": None if r.video is None else {
                "min_duration_ms": r.video.min_duration_ms, "max_duration_ms": r.video.max_duration_ms,
                "min_aspect": _frac(r.video.min_aspect), "max_aspect": _frac(r.video.max_aspect),
                "max_side_px": r.video.max_side, "min_fps_milli": r.video.min_fps_milli,
                "max_fps_milli": r.video.max_fps_milli},
        }
    return {
        "profile_version": PROFILE_VERSION,
        "source": "local demo limits; not verified against any provider version",
        "accepted_types": {"IMAGE": list(IMAGE_TYPES), "VIDEO": list(VIDEO_TYPES)},
        "conversions": [{"from": "image/png", "to": "image/jpeg",
                         "note": "explicit, disclosed on the asset; transparency is flattened onto white"}],
        "video_codecs": list(VIDEO_CODECS), "audio_codecs": list(AUDIO_CODECS),
        "max_bytes": {"IMAGE": s.media_max_image_bytes, "VIDEO": s.media_max_video_bytes},
        "max_pixels": s.media_max_pixels,
        "formats": out,
    }


@dataclass
class AssetMeta:
    kind: str
    width: int
    height: int
    duration_ms: int | None = None
    frame_rate_milli: int | None = None
    video_codec: str | None = None
    audio_codec: str | None = None


def _aspect_issue(w: int, h: int, lo: Fraction, hi: Fraction, what: str) -> Issue | None:
    a = Fraction(w, h)
    if a < lo:
        return Issue("aspect_ratio_too_tall", f"{what} is {w}x{h} px (ratio {float(a):.3f}); the minimum is "
                     f"{lo.numerator}:{lo.denominator}.", "Crop it to be wider, or choose another format.")
    if a > hi:
        return Issue("aspect_ratio_too_wide", f"{what} is {w}x{h} px (ratio {float(a):.3f}); the maximum is "
                     f"{hi.numerator}:{hi.denominator}.", "Crop it to be narrower, or choose another format.")
    return None


def check_item(fmt: str, meta: AssetMeta) -> list[Issue]:
    r = rules()[fmt]
    issues: list[Issue] = []
    if meta.kind == "IMAGE":
        if r.image is None:
            return [Issue("kind_not_allowed", f"{fmt.replace('_', ' ').title()} posts need a video.",
                          "Remove the image or choose a format that accepts images.")]
        ir = r.image
        if meta.width < ir.min_width:
            issues.append(Issue("width_too_small", f"Image is {meta.width} px wide; the minimum is {ir.min_width} px.",
                                "Use a larger image."))
        if meta.width > ir.max_width:
            issues.append(Issue("width_too_large", f"Image is {meta.width} px wide; the maximum is {ir.max_width} px.",
                                "Resize it before uploading."))
        if (i := _aspect_issue(meta.width, meta.height, ir.min_aspect, ir.max_aspect, "Image")):
            issues.append(i)
        return issues
    if r.video is None:
        return [Issue("kind_not_allowed", f"{fmt.replace('_', ' ').title()} posts need an image.",
                      "Remove the video or choose a format that accepts video.")]
    vr = r.video
    d = meta.duration_ms or 0
    if d < vr.min_duration_ms:
        issues.append(Issue("duration_too_short", f"Video is {d} ms long; the minimum is {vr.min_duration_ms} ms.",
                            "Use a longer clip."))
    if d > vr.max_duration_ms:
        issues.append(Issue("duration_too_long", f"Video is {d} ms long; the maximum is {vr.max_duration_ms} ms.",
                            "Trim the clip before uploading."))
    if max(meta.width, meta.height) > vr.max_side:
        issues.append(Issue("resolution_too_large", f"Video is {meta.width}x{meta.height} px; the longest side may be "
                            f"at most {vr.max_side} px.", "Export at a lower resolution."))
    if (i := _aspect_issue(meta.width, meta.height, vr.min_aspect, vr.max_aspect, "Video")):
        issues.append(i)
    fps = meta.frame_rate_milli or 0
    if not (vr.min_fps_milli <= fps <= vr.max_fps_milli):
        issues.append(Issue("frame_rate_out_of_range", f"Video frame rate is {fps / 1000:g} fps; allowed is "
                            f"{vr.min_fps_milli / 1000:g}-{vr.max_fps_milli / 1000:g} fps.",
                            "Export at a standard frame rate such as 30 fps."))
    if meta.video_codec not in VIDEO_CODECS:
        issues.append(Issue("video_codec_unsupported", "The video codec is not supported.",
                            "Export as H.264 or HEVC in an MP4 or MOV file."))
    if meta.audio_codec is not None and meta.audio_codec not in AUDIO_CODECS:
        issues.append(Issue("audio_codec_unsupported", "The audio codec is not supported.",
                            "Export audio as AAC, or remove the audio track."))
    return issues


def compose(fmt: str | None, metas: list[AssetMeta]) -> Composition:
    """Composed-draft check. Incomplete work (too few items) is NOT invalid and stays savable; content
    that cannot be used in this format is invalid and blocks the save. Never drops, crops, reorders or
    transcodes anything."""
    if fmt is None:
        if metas:
            return Composition("invalid", [Issue("format_required", "Choose a post format for the attached media.",
                                                 "Pick Feed image, Carousel, Reel or Story.", field="format")])
        return Composition("none")
    r = rules()[fmt]
    issues: list[Issue] = []
    if len(metas) > r.max_items:
        issues.append(Issue("too_many_items", f"This format allows at most {r.max_items} item(s); {len(metas)} "
                            "are attached.", "Remove items or choose Carousel." if r.max_items == 1
                            else "Remove items."))
    for pos, m in enumerate(metas, start=1):
        for i in check_item(fmt, m):
            i.item, i.field = pos, f"media[{pos - 1}]"
            issues.append(i)
    if issues:
        return Composition("invalid", issues)
    if len(metas) < r.min_items:
        need = r.min_items - len(metas)
        note = Issue("needs_more_items", f"Add {need} more item(s): this format needs at least {r.min_items}.",
                     "Keep editing; the draft is saved as incomplete.")
        return Composition("incomplete", notes=[note])
    return Composition("complete")
