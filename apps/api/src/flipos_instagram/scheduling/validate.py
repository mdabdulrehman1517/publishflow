"""The ONE validation service for scheduling, used by single posts, approval and imports.

Nothing here writes. Every check returns ``Problem`` objects naming the field, the problem and the fix;
callers refuse the whole operation when any error is present, so content is never truncated, fields
are never dropped and a destination is never changed silently.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from ..media.attach import meta_of
from ..media.profiles import PROFILE_VERSION, VALIDATOR_VERSION, compose
from ..models import InstagramConnection, UploadAsset
from ..settings import get_settings
from .timeresolve import RULES_VERSION

CAPTION_MAX_CHARS = 2200      # Instagram caption limit, counted on the FINAL composed text
HASHTAG_MAX = 30
HASHTAG_SEPARATOR = "\n\n"    # between caption and the hashtags column, when both are present
HASHTAG_TOKEN = re.compile(r"^#\w+$")
HASHTAG_IN_TEXT = re.compile(r"(?<![\w&])#\w+")
CSV_FORMATS = {"IMAGE": "FEED_IMAGE", "CAROUSEL": "CAROUSEL", "REELS": "REEL", "STORIES": "STORY"}
FORMAT_CAPABILITY = {"FEED_IMAGE": "feed_image", "CAROUSEL": "feed_image", "REEL": "feed_image", "STORY": "story"}


def versions() -> dict:
    return {"profile": PROFILE_VERSION, "validator": VALIDATOR_VERSION, "rules": RULES_VERSION}


@dataclass
class Problem:
    code: str
    field: str
    message: str
    fix: str
    severity: str = "error"  # error (blocks) | warning (shown, does not block)

    def as_dict(self) -> dict:
        return asdict(self)


# --- caption ---------------------------------------------------------------------------------------
def compose_caption(caption: str, hashtags: str) -> tuple[str, list[Problem]]:
    """Final payload = caption, then a blank line, then the hashtags column's tags joined by spaces.
    Tags must already be written as #tag; nothing is added, removed or reordered."""
    problems: list[Problem] = []
    tags = hashtags.split()
    for t in tags:
        if not HASHTAG_TOKEN.match(t):
            problems.append(Problem("invalid_hashtag", "hashtags", f"'{t}' is not a hashtag.",
                                    "Write each tag as #word (letters, digits or _), separated by spaces."))
    tag_text = " ".join(tags)
    if caption and tag_text:
        return caption + HASHTAG_SEPARATOR + tag_text, problems
    return caption or tag_text, problems


def measure(text: str) -> dict:
    return {"characters": len(text), "utf16_units": len(text.encode("utf-16-le")) // 2,
            "utf8_bytes": len(text.encode("utf-8")), "hashtags": len(HASHTAG_IN_TEXT.findall(text)),
            "lines": text.count("\n") + 1 if text else 0}


def caption_problems(text: str) -> list[Problem]:
    out: list[Problem] = []
    m = measure(text)
    if m["characters"] > CAPTION_MAX_CHARS:
        out.append(Problem("caption_too_long", "caption",
                           f"The final caption (with hashtags) is {m['characters']} characters; the limit is "
                           f"{CAPTION_MAX_CHARS}.", f"Shorten it by {m['characters'] - CAPTION_MAX_CHARS} characters."))
    if m["hashtags"] > HASHTAG_MAX:
        out.append(Problem("too_many_hashtags", "hashtags",
                           f"The final caption has {m['hashtags']} hashtags; the limit is {HASHTAG_MAX}.",
                           f"Remove {m['hashtags'] - HASHTAG_MAX} hashtags."))
    if any(unicodedata.category(ch) == "Cc" and ch not in "\n\t" for ch in text):
        out.append(Problem("caption_control_characters", "caption", "The caption contains invisible control "
                           "characters.", "Remove them (line breaks and tabs are fine)."))
    return out


# --- destination -------------------------------------------------------------------------------------
def target_problems(conn: InstagramConnection | None, fmt: str | None = None) -> list[Problem]:
    s = get_settings()
    if conn is None:
        return [Problem("not_connected", "destination", "No Instagram account is connected for this client.",
                        "Connect an account under Instagram settings, then review again.")]
    if conn.environment == "live":
        if s.instagram_provider_mode != "live":
            return [Problem("live_target_unsupported", "destination", "This server is not running in live mode, so a "
                            "live Instagram account cannot be scheduled.", "Use the server that is configured for it.")]
        if not s.live_publishing_enabled:   # startup already refused it with anything missing
            return [Problem("live_publishing_disabled", "destination", "Real Instagram publishing is switched off on "
                            "this server, so nothing can be scheduled to a live account.",
                            "Keep this as a draft. An operator can run `flipos config-check` to see what is missing.")]
        if conn.provider_account_id not in s.live_approved_account_ids or conn.provider_account_id.startswith("sim:"):
            return [Problem("destination_not_approved", "destination", "This Instagram account is not on the approved "
                            "list for real publishing.",
                            "Ask an operator to add its id to LIVE_APPROVED_INSTAGRAM_ACCOUNT_IDS.")]
    elif conn.environment != "simulated" or not conn.provider_account_id.startswith("sim:"):
        return [Problem("target_not_schedulable", "destination", "This account is a placeholder, not a "
                        "connected account.", "Connect an account under Instagram settings.")]
    elif s.instagram_provider_mode != "simulated":
        return [Problem("simulation_not_enabled", "destination", "The simulated provider is not enabled on this "
                        "server, so its accounts cannot be scheduled.",
                        "Start the stack with INSTAGRAM_PROVIDER_MODE=simulated, or keep this as a draft.")]
    if conn.status != "ACTIVE":
        return [Problem("target_unavailable", "destination", f"The connected account is {conn.status.lower()}.",
                        "Reconnect or check the account under Instagram settings.")]
    cap = FORMAT_CAPABILITY.get(fmt or "")
    if cap and not (conn.capabilities or {}).get(cap):
        return [Problem("format_not_allowed_for_account", "format",
                        f"@{conn.display_username} cannot publish this format.",
                        "Choose a format the account supports (see Instagram settings).")]
    return []


# --- time ------------------------------------------------------------------------------------------
def time_problems(utc: datetime, now: datetime, field: str = "local_time") -> list[Problem]:
    s = get_settings()
    earliest = now + timedelta(seconds=s.schedule_min_lead_seconds)
    if utc <= earliest:
        return [Problem("time_not_in_future", field,
                        f"This time is not at least {s.schedule_min_lead_seconds // 60} minutes in the future.",
                        "Choose a later time.")]
    if utc > now + timedelta(days=s.schedule_max_horizon_days):
        return [Problem("time_too_far", field, f"This time is more than {s.schedule_max_horizon_days} days ahead.",
                        "Choose an earlier date.")]
    return []


# --- media -----------------------------------------------------------------------------------------
def media_problems(fmt: str | None, assets: list[UploadAsset], field: str = "media") -> list[Problem]:
    if fmt is None:
        return [Problem("format_required", "format", "Choose a post format.", "Pick image, carousel, reel or story.")]
    bad = [i for i, a in enumerate(assets) if a.status != "READY" or a.width is None]
    if bad:
        return [Problem("asset_not_ready", f"{field}[{i}]", "This media is not a verified, available file.",
                        "Upload it again and wait for Verified.") for i in bad]
    comp = compose(fmt, [meta_of(a) for a in assets])
    if comp.state == "complete":
        return []
    issues = comp.issues or comp.notes
    if not issues:
        return [Problem("media_required", field, "Attach media for this format.", "Add at least one file.")]
    return [Problem(i.code, field if not i.field.startswith("media") else i.field, i.message,
                    i.suggestion or "Change the media or the format.") for i in issues]


def errors(problems: list[Problem]) -> list[Problem]:
    return [p for p in problems if p.severity == "error"]
