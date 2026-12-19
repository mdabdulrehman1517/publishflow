"""Synthetic media, generated at test time inside the container (Pillow + ffmpeg). No customer data.

Every generator is deterministic and cached per process. Videos are written to a private temp dir.
"""

from __future__ import annotations

import functools
import io
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

_DIR = Path(tempfile.mkdtemp(prefix="flipos-test-fixtures-"))


@functools.cache
def jpeg(w: int = 1080, h: int = 1080, *, orientation: int | None = None, color=(200, 80, 40)) -> bytes:
    im = Image.new("RGB", (w, h), color)
    for x in range(0, w, 40):  # some structure so the JPEG is not trivially tiny
        im.paste((20, 20, 20), (x, 0, min(x + 8, w), h))
    buf = io.BytesIO()
    kw = {}
    if orientation:
        exif = Image.Exif()
        exif[274] = orientation
        kw["exif"] = exif.tobytes()
    im.save(buf, format="JPEG", quality=85, **kw)
    return buf.getvalue()


@functools.cache
def png(w: int = 1080, h: int = 1080, *, alpha: bool = True) -> bytes:
    im = Image.new("RGBA" if alpha else "RGB", (w, h), (30, 120, 200, 128) if alpha else (30, 120, 200))
    if alpha:
        im.paste((255, 0, 0, 0), (0, 0, w // 2, h // 2))  # a fully transparent quadrant
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


@functools.cache
def huge_png(side: int = 9000) -> bytes:
    """81 million pixels in a few kilobytes: exceeds MEDIA_MAX_PIXELS (40M) without a big file."""
    buf = io.BytesIO()
    Image.new("1", (side, side), 0).save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def truncated(data: bytes, keep: float = 0.5) -> bytes:
    return data[: max(1, int(len(data) * keep))]


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], check=True, timeout=120)


@functools.cache
def video(w: int = 540, h: int = 960, seconds: float = 3.5, fps: int = 30, *, audio: bool = True,
          display_rotation: int | None = None) -> bytes:
    name = f"v_{w}x{h}_{seconds}_{fps}_{int(audio)}_{display_rotation}.mp4"
    base = _DIR / ("base_" + name)
    inputs = ["-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate={fps}:duration={seconds}"]
    if audio:
        inputs += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    codecs = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    codecs += ["-c:a", "aac", "-shortest"] if audio else []
    _ffmpeg(*inputs, *codecs, "-movflags", "+faststart", str(base))
    if display_rotation is None:
        return base.read_bytes()
    out = _DIR / name
    _ffmpeg("-display_rotation", str(display_rotation), "-i", str(base), "-c", "copy",
            "-movflags", "+faststart", str(out))
    return out.read_bytes()


def truncated_video() -> bytes:
    # moov is at the front (faststart), so metadata parses fine; the frames are cut off.
    return truncated(video(), 0.55)


def export(out: Path) -> None:
    """Write the browser-demo files (scripts/e2e-media.sh). All synthetic."""
    out.mkdir(parents=True, exist_ok=True)
    (out / "photo.jpg").write_bytes(jpeg(1080, 1080))
    (out / "clip.mp4").write_bytes(video(720, 720, 3.2))
    (out / "logo.png").write_bytes(png(1080, 1080, alpha=True))
    (out / "renamed-png.jpg").write_bytes(png(800, 800, alpha=False))  # PNG bytes behind a .jpg name


if __name__ == "__main__":
    import sys

    export(Path(sys.argv[1]))
