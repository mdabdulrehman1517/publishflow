"""Restricted parsing of untrusted media.

Every parser runs as a SEPARATE PROCESS started with an argument array (never a shell), an empty
environment apart from PATH/LANG (no DATABASE_URL, keys or credentials), a scratch working directory,
and kernel limits: address space, CPU seconds, maximum written file size, open files, no core dumps.
A wall-clock timeout kills the whole process group. Inputs are opened read-only by the parser.

The media-worker container adds the outer boundary: read-only root filesystem, no capabilities,
no-new-privileges, CPU/memory/pids limits, a size-capped tmpfs for scratch, and an internal-only
network (it can reach PostgreSQL and nothing else). See docs/instagram/media.md.

This module is also the entry point for the Python image parser:
    python -I -m flipos_instagram.media.probe image <path> <max_pixels>
    python -I -m flipos_instagram.media.probe convert-png <in> <out> <max_pixels>
It prints one JSON object and exits 0 even for invalid input (``{"ok": false, "code": ...}``).
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ProcResult:
    returncode: int
    stdout: bytes
    stderr: bytes
    timed_out: bool


class Limits:
    def __init__(self, *, memory_mb: int, cpu_seconds: int, max_output_bytes: int, timeout: float) -> None:
        self.memory_mb = memory_mb
        self.cpu_seconds = cpu_seconds
        self.max_output_bytes = max_output_bytes
        self.timeout = timeout


def _preexec(limits: Limits):
    def apply() -> None:
        import resource

        mem = limits.memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
        resource.setrlimit(resource.RLIMIT_CPU, (limits.cpu_seconds, limits.cpu_seconds + 1))
        resource.setrlimit(resource.RLIMIT_FSIZE, (limits.max_output_bytes, limits.max_output_bytes))
        resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    return apply


STDOUT_CAP = 1024 * 1024  # parsers never need more than this for JSON metadata


def run(argv: list[str], *, limits: Limits, cwd: Path) -> ProcResult:
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.Popen(  # fixed argument array, no shell
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env,
        preexec_fn=_preexec(limits), start_new_session=True, close_fds=True)
    try:
        out, err = proc.communicate(timeout=limits.timeout)
        return ProcResult(proc.returncode, out[:STDOUT_CAP], err[:65536], False)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        return ProcResult(-9, b"", b"", True)


def python_argv(*args: str) -> list[str]:
    return [sys.executable, "-I", "-m", "flipos_instagram.media.probe", *args]


def ffprobe_argv(path: Path) -> list[str]:
    return ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]


def ffmpeg_audio_integrity_argv(path: Path) -> list[str]:
    # Decode the whole first audio stream, stop at the first error, and report how much was really decoded.
    return ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-v", "error", "-xerror", "-threads", "1", "-i", str(path),
            "-map", "0:a:0", "-threads", "1", "-filter_threads", "1", "-progress", "pipe:1", "-f", "null", "-"]


def ffmpeg_integrity_argv(path: Path) -> list[str]:
    # Decode every video and audio frame and stop at the first error: probe metadata alone misses
    # truncated media. Single-threaded: per-CPU decoder threads can exhaust the address-space limit.
    return ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-xerror", "-threads", "1", "-i", str(path),
            "-map", "0:v:0", "-map", "0:a?", "-threads", "1", "-filter_threads", "1", "-f", "null", "-"]


RESOURCE_MARKERS = (b"Cannot allocate memory", b"Resource temporarily unavailable", b"Too many open files")


def hit_resource_limit(res: ProcResult) -> bool:
    """Our sandbox ran out (memory, processes, files) or killed the child: NOT evidence of bad media."""
    return res.returncode < 0 or any(m in res.stderr for m in RESOURCE_MARKERS)


def sniff(head: bytes) -> str | None:
    """Content type from the actual leading bytes (never from the name or declared type)."""
    if head[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[:4] in (b"RIFF", b"RF64") and head[8:12] == b"WAVE":
        return "audio/wav"
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0 and head[1] & 0x06):
        return "audio/mpeg"          # ID3 tag, or an MPEG frame header (the layer bits exclude raw AAC)
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"M4A ", b"M4B "):
            return "audio/mp4"
        if brand in (b"heic", b"heix", b"mif1", b"msf1", b"avif"):
            return "image/heif"
        return "video/quicktime" if brand == b"qt  " else "video/mp4"
    return None


ORIENTATION_ROTATION = {1: 0, 2: 0, 3: 180, 4: 180, 5: 90, 6: 90, 7: 270, 8: 270}


# --------------------------------------------------------------------------------------------------
# child-process entry points (run under the limits above)
# --------------------------------------------------------------------------------------------------
def _image(path: str, max_pixels: int) -> dict:
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = max_pixels
    if os.path.getsize(path) == 0:
        return {"ok": False, "code": "empty_file"}
    try:
        with Image.open(path) as im:
            w, h = im.size
            if w < 1 or h < 1:
                return {"ok": False, "code": "dimensions_invalid"}
            if w * h > max_pixels:
                return {"ok": False, "code": "dimensions_too_large"}
            fmt = im.format
            orientation = 1
            try:
                orientation = int(im.getexif().get(274, 1) or 1)
            except Exception:
                orientation = 1
            im.load()  # full decode: catches truncated and corrupt data
            has_alpha = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
    except Image.DecompressionBombError:
        return {"ok": False, "code": "dimensions_too_large"}
    except (OSError, SyntaxError, ValueError):
        return {"ok": False, "code": "image_corrupt"}
    rotation = ORIENTATION_ROTATION.get(orientation, 0)
    nw, nh = (h, w) if rotation in (90, 270) else (w, h)
    return {"ok": True, "format": fmt, "raw_width": w, "raw_height": h, "width": nw, "height": nh,
            "rotation": rotation, "has_alpha": has_alpha}


def _convert_png(src: str, dst: str, max_pixels: int) -> dict:
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = max_pixels
    notes = ["converted_png_to_jpeg"]
    with Image.open(src) as im:
        if im.format != "PNG":
            return {"ok": False, "code": "type_mismatch"}
        im.load()
        if im.mode in ("RGBA", "LA", "PA", "P") and (im.mode != "P" or "transparency" in im.info):
            rgba = im.convert("RGBA")
            out = Image.new("RGB", rgba.size, (255, 255, 255))
            out.paste(rgba, mask=rgba.getchannel("A"))
            notes.append("transparency_flattened_white")
        else:
            out = im.convert("RGB")
        out.save(dst, format="JPEG", quality=92)  # no EXIF or other metadata is copied
        return {"ok": True, "width": out.size[0], "height": out.size[1], "notes": notes}


def main(argv: list[str]) -> int:
    try:
        if argv[0] == "image":
            result = _image(argv[1], int(argv[2]))
        elif argv[0] == "convert-png":
            result = _convert_png(argv[1], argv[2], int(argv[3]))
        else:
            result = {"ok": False, "code": "bad_invocation"}
    except MemoryError:
        result = {"ok": False, "code": "resource_limit"}
    except Exception:
        result = {"ok": False, "code": "image_corrupt"}
    sys.stdout.write(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
