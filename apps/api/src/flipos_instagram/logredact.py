"""Redact OAuth query parameters and credential-looking values from log records.

Installed on the uvicorn access/error loggers, the app logger and the HTTP client loggers, so callback
URLs (``?code=...&state=...``) and tokens never reach persisted logs. The filter rewrites the final
message, so it also covers framework loggers that pass the URL as a format argument.
"""

from __future__ import annotations

import logging
import re

SENSITIVE_PARAMS = (
    "code", "state", "access_token", "refresh_token", "token", "client_secret", "code_verifier",
    "code_challenge", "fb_exchange_token", "input_token", "appsecret_proof", "signed_request", "id_token", "password",
    # Prompt 3: media capabilities (local HMAC) and S3/R2 presigned query strings
    "sig", "signature", "exp", "X-Amz-Signature", "X-Amz-Credential", "X-Amz-Security-Token", "AWSAccessKeyId",
    "X-Amz-Date", "Expires",
)
_PARAM_RE = re.compile(r"(?i)\b(" + "|".join(SENSITIVE_PARAMS) + r")=([^&\s\"'#]+)")
_BEARER_RE = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-~+/=]+")
# Prompt 5: credentials inside URLs (broker URLs such as redis://:password@redis:6379/0, or user:pass@)
_URL_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)([^/\s:@]*):([^@\s/]+)@")
_JSONISH_RE = re.compile(r"(?i)(\"(?:access_token|refresh_token|client_secret|token)\"\s*:\s*\")[^\"]*")

LOGGERS = ("uvicorn", "uvicorn.access", "uvicorn.error", "flipos", "flipos.signin", "flipos.media", "flipos.media.worker", "httpx",
           "httpcore", "meta_sim", "botocore", "boto3", "urllib3",
           # Prompt 5: dispatcher processes, Celery and its transport
           "flipos.dispatch", "celery", "kombu", "redis")


def redact(text: str) -> str:
    text = _PARAM_RE.sub(lambda m: f"{m.group(1)}=[redacted]", text)
    text = _URL_USERINFO_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}:[redacted]@", text)
    text = _BEARER_RE.sub(lambda m: f"{m.group(1)} [redacted]", text)
    return _JSONISH_RE.sub(lambda m: f"{m.group(1)}[redacted]", text)


def _clean(value: object) -> object:
    return redact(value) if isinstance(value, str) else value


class RedactingFilter(logging.Filter):
    """Redacts the format string and each argument in place, keeping the args' shape: some
    formatters (uvicorn's access log) unpack ``record.args`` and break if it is replaced."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_clean(a) for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: _clean(v) for k, v in record.args.items()}
        try:
            message = record.getMessage()
        except Exception:  # a broken format string must not leak args either
            record.msg, record.args = redact(str(record.msg)), ()
            return True
        if redact(message) != message:  # a secret only visible after formatting: flatten it
            record.msg, record.args = redact(message), ()
        return True


_FILTER = RedactingFilter()


def install() -> None:
    for name in LOGGERS:
        logger = logging.getLogger(name)
        if _FILTER not in logger.filters:
            logger.addFilter(_FILTER)
        for handler in logger.handlers:
            if _FILTER not in handler.filters:
                handler.addFilter(_FILTER)
    for handler in logging.getLogger().handlers:
        if _FILTER not in handler.filters:
            handler.addFilter(_FILTER)
