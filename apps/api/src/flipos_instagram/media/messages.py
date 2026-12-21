"""Fixed, safe user-facing messages for media rejection codes. Never raw probe output, commands,
internal paths or provider text."""

from __future__ import annotations

from ..settings import get_settings

_TYPE_NAMES = {"image/jpeg": "JPEG", "image/png": "PNG", "image/gif": "GIF", "image/webp": "WebP",
               "image/heif": "HEIC/HEIF", "video/mp4": "MP4", "video/quicktime": "MOV",
               "audio/mpeg": "MP3", "audio/wav": "WAV", "audio/mp4": "M4A"}


def type_name(content_type: str | None) -> str:
    return _TYPE_NAMES.get(content_type or "", "an unrecognised type")


def rejection(code: str, *, declared: str | None = None, actual: str | None = None) -> tuple[str, str]:
    """(message, remedy) for a code. Unknown codes get a generic, safe pair."""
    s = get_settings()
    if code == "type_mismatch":
        if actual == "image/png" and declared == "image/jpeg":
            return ("This file is a PNG image, but it was named and declared as JPEG.",
                    "Rename it with a .png extension and upload it again. PNG images are converted to JPEG "
                    "automatically, and the conversion is shown on the item.")
        return (f"This file's contents are {type_name(actual)}, but it was declared as {type_name(declared)}.",
                "Upload the original file without renaming it.")
    table = {
        "empty_file": ("The file is empty (0 bytes).", "Choose the original file and upload it again."),
        "unsupported_type": (f"{type_name(actual).capitalize() if actual else 'This file type'} is not supported.",
                             "Upload a JPEG or PNG image, or an MP4 or MOV video (H.264 or HEVC)."),
        "image_corrupt": ("The image could not be decoded. It may be truncated or damaged.",
                          "Export the image again and re-upload it."),
        "dimensions_invalid": ("The image reports invalid dimensions.", "Export the image again."),
        "dimensions_too_large": (f"The media has too many pixels to check safely (limit {s.media_max_pixels:,} pixels).",
                                 "Resize it before uploading."),
        "video_corrupt": ("The video failed the integrity check. It may be truncated or damaged.",
                          "Export the video again and re-upload it."),
        "no_video_stream": ("The file contains no video track.", "Upload a video file with a video track."),
        "container_unsupported": ("The video container is not supported.", "Export as MP4 or MOV."),
        "duration_unknown": ("The video's duration could not be read.", "Export the video again."),
        "duration_exceeds_limit": ("The video is longer than this app checks (300 s).", "Trim the video."),
        "audio_corrupt": ("The audio file failed the integrity check. It may be truncated or damaged.",
                          "Export the audio again and re-upload it."),
        "audio_container_unsupported": ("This is not a supported audio file.", "Upload an MP3, WAV or M4A file."),
        "audio_codec_unsupported": ("The audio inside this file uses an unsupported format.",
                                    "Export it as MP3, 16/24-bit WAV or AAC (M4A)."),
        "audio_has_video": ("This file contains a video.", "Upload an audio-only file (MP3, WAV or M4A)."),
        "no_audio_stream": ("The file contains no audio.", "Upload an MP3, WAV or M4A file."),
        "audio_duration_unknown": ("The length of the audio could not be read.", "Export the audio again."),
        "audio_too_short": ("The audio is shorter than one second.", "Upload a longer file."),
        "audio_too_long": (f"The audio is longer than {s.audio_max_duration_seconds // 60} minutes.",
                           "Upload a shorter file."),
        "processing_timeout": ("Checking this file took too long and was stopped.",
                               "Try a shorter or smaller file."),
        "resource_limit": ("Checking this file needed more resources than allowed.", "Use a smaller file."),
        "too_large": ("The file is larger than allowed or than declared.",
                      "Upload the original file again from the start."),
        "snapshot_mismatch": ("The received file changed while it was being checked.", "Upload it again."),
        "verification_unavailable": ("Verification is temporarily unavailable. Nothing was lost.",
                                     "Retry the upload in a moment."),
        "replaced": ("This upload was replaced by a retry.", "Use the newer upload."),
        "expired": ("The upload link expired before the file finished.", "Retry the upload."),
    }
    return table.get(code, ("The file could not be accepted.", "Upload it again, or choose another file."))
