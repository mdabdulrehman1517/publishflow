"""Storage contract with two adapters: LOCAL (private Docker volume) and R2 (private bucket, S3 API).

Key layout (all server-generated, never accepted from a client):
    staging/<client>/<upload>               browser-writable via one expiring capability
    snapshots/<client>/<upload>/<token>     server-only copy taken at completion (the bytes we verify)
    assets/<client>/<asset>.<ext>           server-only derived output (explicit PNG -> JPEG conversion)

Errors are typed and carry only a fixed code. Adapters never put SDK messages, URLs or credentials
into exceptions that reach logs or clients.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import re
import tempfile
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Protocol
from urllib.parse import urlencode

from ..settings import RAILWAY_BUCKET_ENDPOINT, get_settings
from . import clock, signing

KEY_RE = re.compile(r"^(staging|snapshots|assets)(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}){2}"
                    r"(/[0-9a-f]{32})?(\.(jpg|png|mp4|mov))?$")
CHUNK = 1024 * 1024


class StorageError(Exception):
    code = "storage_unavailable"


class StorageUnavailable(StorageError):
    code = "storage_unavailable"


class StorageFull(StorageError):
    code = "storage_full"


class StorageMisconfigured(StorageError):
    code = "storage_misconfigured"


class ObjectTooLarge(StorageError):
    code = "too_large"


class ObjectMissing(StorageError):
    code = "object_missing"


def check_key(key: str) -> str:
    if not KEY_RE.match(key) or ".." in key:
        raise ValueError("invalid storage key")
    return key


def staging_key(client_id: uuid.UUID, upload_id: uuid.UUID) -> str:
    return f"staging/{client_id}/{upload_id}"


def snapshot_key(client_id: uuid.UUID, upload_id: uuid.UUID, token: str) -> str:
    return f"snapshots/{client_id}/{upload_id}/{token}"


def asset_key(client_id: uuid.UUID, asset_id: uuid.UUID, ext: str) -> str:
    return f"assets/{client_id}/{asset_id}.{ext}"


@dataclass
class PresignedPut:
    url: str
    method: str
    headers: dict[str, str]
    expires_at: datetime
    max_bytes: int


@dataclass
class StoredObject:
    key: str
    size: int
    modified: float  # unix seconds


@dataclass
class Materialized:
    path: Path
    cleanup: list[Path] = field(default_factory=list)


class Storage(Protocol):
    backend: str

    def presign_put(self, *, upload_id: uuid.UUID, key: str, content_type: str, content_length: int,
                    expires_at: datetime) -> PresignedPut: ...
    def presign_get(self, *, asset_id: uuid.UUID, key: str, content_type: str, expires_at: datetime,
                    base_url: str | None = None) -> str: ...
    def stat(self, key: str) -> int | None: ...
    def copy_bounded(self, src: str, dst: str, max_bytes: int) -> int: ...
    def materialize(self, key: str, max_bytes: int) -> contextlib.AbstractContextManager[Path]: ...
    def put_file(self, path: Path, key: str, content_type: str) -> None: ...
    def open_range(self, key: str, start: int, end: int) -> Iterator[bytes]: ...
    def delete(self, key: str) -> None: ...
    def iter_objects(self, prefix: str) -> Iterator[StoredObject]: ...


# --------------------------------------------------------------------------------------------------
# Local: private named volume, browser writes go through a signed, bounded streaming endpoint
# --------------------------------------------------------------------------------------------------
UPLOAD_EXPIRES_HEADER = "X-Upload-Expires"
UPLOAD_SIGNATURE_HEADER = "X-Upload-Signature"


class LocalStorage:
    backend = "local"

    def __init__(self, root: Path, public_base_url: str) -> None:
        self.root = root
        self.public_base_url = public_base_url.rstrip("/")

    def path(self, key: str) -> Path:
        p = (self.root / check_key(key)).resolve()
        if self.root.resolve() not in p.parents:
            raise ValueError("key escapes the storage root")
        return p

    def _ensure_dir(self, p: Path) -> None:
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise _map_os_error(e) from None

    def presign_put(self, *, upload_id, key, content_type, content_length, expires_at) -> PresignedPut:
        exp = int(expires_at.timestamp())
        sig = signing.sign("PUT", upload_id, key, exp, content_type, content_length)
        # The capability travels in request headers, not the URL, so no access, proxy or error log that
        # prints URLs can ever contain it. (R2 presigned URLs are query-signed by design and go straight
        # from the browser to R2, never through the web or API logs.)
        return PresignedPut(
            url=f"{self.public_base_url}/api/media/uploads/{upload_id}/content",
            method="PUT", headers={"Content-Type": content_type, UPLOAD_EXPIRES_HEADER: str(exp),
                                   UPLOAD_SIGNATURE_HEADER: sig},
            expires_at=expires_at, max_bytes=content_length)

    def presign_get(self, *, asset_id, key, content_type, expires_at, base_url: str | None = None) -> str:
        """``base_url`` (Prompt 6): the trusted Compose-internal API origin for a simulator fetch. The
        capability itself is identical; only the origin it is addressed to differs. Browser links keep
        the public origin."""
        exp = int(expires_at.timestamp())
        sig = signing.sign("GET", asset_id, key, exp, content_type)
        base = (base_url or self.public_base_url).rstrip("/")
        return f"{base}/api/media/delivery/{asset_id}?{urlencode({'exp': exp, 'sig': sig})}"

    def stat(self, key: str) -> int | None:
        try:
            return self.path(key).stat().st_size
        except FileNotFoundError:
            return None
        except OSError as e:
            raise _map_os_error(e) from None

    def receive_file(self, key: str) -> Path:
        """Temp path next to the final staging object; the caller renames it into place when complete."""
        final = self.path(key)
        self._ensure_dir(final)
        fd, tmp = tempfile.mkstemp(prefix=".part-", dir=final.parent)
        os.close(fd)
        return Path(tmp)

    def commit_received(self, tmp: Path, key: str) -> None:
        os.replace(tmp, self.path(key))  # atomic: a reader sees the old or the new object, never half

    def copy_bounded(self, src: str, dst: str, max_bytes: int) -> int:
        s, d = self.path(src), self.path(dst)
        self._ensure_dir(d)
        tmp = d.with_name(d.name + ".tmp")
        total = 0
        try:
            with open(s, "rb") as fin, open(tmp, "xb") as fout:
                while chunk := fin.read(CHUNK):
                    total += len(chunk)
                    if total > max_bytes:
                        raise ObjectTooLarge()
                    fout.write(chunk)
                fout.flush()
                os.fsync(fout.fileno())
            os.replace(tmp, d)
        except FileNotFoundError:
            tmp.unlink(missing_ok=True)
            raise ObjectMissing() from None
        except StorageError:
            tmp.unlink(missing_ok=True)
            raise
        except OSError as e:
            tmp.unlink(missing_ok=True)
            raise _map_os_error(e) from None
        return total

    @contextlib.contextmanager
    def materialize(self, key: str, max_bytes: int):
        p = self.path(key)
        if not p.exists():
            raise ObjectMissing()
        yield p  # read in place; the worker only reads it

    def put_file(self, path: Path, key: str, content_type: str) -> None:
        d = self.path(key)
        self._ensure_dir(d)
        tmp = d.with_name(d.name + ".tmp")
        try:
            with open(path, "rb") as fin, open(tmp, "wb") as fout:
                while chunk := fin.read(CHUNK):
                    fout.write(chunk)
                fout.flush()
                os.fsync(fout.fileno())
            os.replace(tmp, d)
        except OSError as e:
            tmp.unlink(missing_ok=True)
            raise _map_os_error(e) from None

    def open_range(self, key: str, start: int, end: int) -> Iterator[bytes]:
        p = self.path(key)
        try:
            f = open(p, "rb")  # noqa: SIM115 - closed by the generator below
        except FileNotFoundError:
            raise ObjectMissing() from None

        def gen():
            with f:
                f.seek(start)
                remaining = end - start + 1
                while remaining > 0:
                    chunk = f.read(min(CHUNK, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk
        return gen()

    def delete(self, key: str) -> None:
        with contextlib.suppress(FileNotFoundError):
            self.path(key).unlink()

    def iter_objects(self, prefix: str) -> Iterator[StoredObject]:
        base = self.root / prefix
        if not base.exists():
            return
        for p in base.rglob("*"):
            if p.is_file():
                st = p.stat()
                yield StoredObject(key=str(p.relative_to(self.root)).replace(os.sep, "/"), size=st.st_size,
                                   modified=st.st_mtime)


def _map_os_error(e: OSError) -> StorageError:
    if e.errno in (errno.ENOSPC, errno.EDQUOT):
        return StorageFull()
    return StorageUnavailable()


# --------------------------------------------------------------------------------------------------
# R2: private bucket, S3-compatible presigned PUT and GET. Covered by stubbed tests; run `flipos r2-check` with the
# company's credentials for the live verification.
# --------------------------------------------------------------------------------------------------
class R2Storage:
    backend = "r2"

    def __init__(self, *, account_id: str, access_key_id: str, secret_access_key: str, bucket: str,
                 endpoint: str | None = None, client=None) -> None:
        self.bucket = bucket
        self.endpoint = (endpoint or f"https://{account_id}.r2.cloudflarestorage.com").rstrip("/")
        self.virtual_host = self.endpoint == RAILWAY_BUCKET_ENDPOINT
        self._client = client
        self._creds = (access_key_id, secret_access_key)

    @property
    def client(self):
        if self._client is None:
            import boto3
            from botocore.config import Config

            self._client = boto3.client(
                "s3", endpoint_url=self.endpoint, region_name="auto",
                aws_access_key_id=self._creds[0], aws_secret_access_key=self._creds[1],
                config=Config(signature_version="s3v4", s3={"addressing_style": "virtual" if self.virtual_host else "path"},
                              connect_timeout=3, read_timeout=15, retries={"max_attempts": 2},
                              # R2 does not need the SDK's newer default checksums, and a signed URL that names
                              # one would make every browser upload fail.
                              request_checksum_calculation="when_required",
                              response_checksum_validation="when_required"))
        return self._client

    def _call(self, fn, **kw):
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            return fn(**kw)
        except ClientError as e:  # never propagate the SDK message (it can echo request details)
            status = e.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            code = e.response.get("Error", {}).get("Code")
            if status == 404 or code in ("NoSuchKey", "404", "NotFound"):
                raise ObjectMissing() from None
            raise StorageUnavailable() from None
        except BotoCoreError:
            raise StorageUnavailable() from None

    def _ttl(self, expires_at: datetime) -> int:
        return max(1, int((expires_at - clock.now()).total_seconds()))

    def presign_put(self, *, upload_id, key, content_type, content_length, expires_at) -> PresignedPut:
        url = self.client.generate_presigned_url(
            "put_object", HttpMethod="PUT", ExpiresIn=self._ttl(expires_at),
            Params={"Bucket": self.bucket, "Key": check_key(key), "ContentType": content_type,
                    "ContentLength": content_length})
        return PresignedPut(url=url, method="PUT", headers={"Content-Type": content_type},
                            expires_at=expires_at, max_bytes=content_length)

    def presign_get(self, *, asset_id, key, content_type, expires_at, base_url: str | None = None) -> str:
        if base_url is not None:
            raise StorageMisconfigured("R2 delivery has no internal origin")
        return self.client.generate_presigned_url(
            "get_object", HttpMethod="GET", ExpiresIn=self._ttl(expires_at),
            Params={"Bucket": self.bucket, "Key": check_key(key)})   # served with its stored Content-Type

    def object_url(self, key: str) -> str:
        """The exact unsigned address of one object: what a signed link must start with."""
        if self.virtual_host:
            return f"https://{self.bucket}.{self.endpoint.removeprefix('https://')}/{check_key(key)}"
        return f"{self.endpoint}/{self.bucket}/{check_key(key)}"

    def head(self, key: str) -> tuple[int, str] | None:
        """(size, content type) as stored, or None."""
        try:
            r = self._call(self.client.head_object, Bucket=self.bucket, Key=check_key(key))
        except ObjectMissing:
            return None
        return int(r["ContentLength"]), str(r.get("ContentType") or "")

    def stat(self, key: str) -> int | None:
        got = self.head(key)
        return got[0] if got else None

    def set_cors(self, rules: list[dict]) -> None:
        """Needs an admin token; the application token normally cannot do this."""
        self._call(self.client.put_bucket_cors, Bucket=self.bucket, CORSConfiguration={"CORSRules": rules})

    def copy_bounded(self, src: str, dst: str, max_bytes: int) -> int:
        size = self.stat(src)
        if size is None:
            raise ObjectMissing()
        if size > max_bytes:
            raise ObjectTooLarge()
        self._call(self.client.copy_object, Bucket=self.bucket, Key=check_key(dst),
                   CopySource={"Bucket": self.bucket, "Key": check_key(src)})
        copied = self.stat(dst)
        if copied is None:
            raise StorageUnavailable()
        if copied > max_bytes:  # the staging object changed between HEAD and COPY
            self.delete(dst)
            raise ObjectTooLarge()
        return copied

    @contextlib.contextmanager
    def materialize(self, key: str, max_bytes: int):
        scratch = get_settings().media_scratch_dir
        scratch.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix="r2-", dir=scratch)
        path = Path(tmp)
        try:
            total = 0
            with os.fdopen(fd, "wb") as f:
                r = self._call(self.client.get_object, Bucket=self.bucket, Key=check_key(key))
                try:
                    for chunk in r["Body"].iter_chunks(CHUNK):
                        total += len(chunk)
                        if total > max_bytes:
                            raise ObjectTooLarge()
                        f.write(chunk)
                except StorageError:
                    raise
                except OSError as e:
                    raise _map_os_error(e) from None
                except Exception:       # the SDK's own read/timeout errors: temporary, and never echoed
                    raise StorageUnavailable() from None
            yield path
        finally:
            path.unlink(missing_ok=True)

    def put_file(self, path: Path, key: str, content_type: str) -> None:
        with open(path, "rb") as f:
            self._call(self.client.put_object, Bucket=self.bucket, Key=check_key(key), Body=f,
                       ContentType=content_type)

    def open_range(self, key: str, start: int, end: int) -> Iterator[bytes]:
        r = self._call(self.client.get_object, Bucket=self.bucket, Key=check_key(key),
                       Range=f"bytes={start}-{end}")
        return r["Body"].iter_chunks(CHUNK)

    def delete(self, key: str) -> None:
        with contextlib.suppress(ObjectMissing):
            self._call(self.client.delete_object, Bucket=self.bucket, Key=check_key(key))

    def iter_objects(self, prefix: str) -> Iterator[StoredObject]:
        token = None
        while True:
            kw = {"Bucket": self.bucket, "Prefix": prefix}
            if token:
                kw["ContinuationToken"] = token
            r = self._call(self.client.list_objects_v2, **kw)
            for o in r.get("Contents", []):
                yield StoredObject(key=o["Key"], size=int(o["Size"]), modified=o["LastModified"].timestamp())
            if not r.get("IsTruncated"):
                return
            token = r.get("NextContinuationToken")


@lru_cache
def _cached_storage(backend: str, root: str, base: str, account: str, key_id: str, bucket: str,
                    endpoint: str) -> Storage:
    s = get_settings()
    if backend == "r2":
        secret = s.r2_secret_access_key.get_secret_value().strip() if s.r2_secret_access_key else ""
        return R2Storage(account_id=account, access_key_id=key_id, secret_access_key=secret, bucket=bucket,
                         endpoint=endpoint or None)
    return LocalStorage(Path(root), base)


_override: Storage | None = None


def set_storage_override(storage: Storage | None) -> None:
    """Test seam (tests/ only)."""
    global _override
    _override = storage


def get_storage() -> Storage:
    if _override is not None:
        return _override
    s = get_settings()
    if s.storage_backend == "r2" and s.r2_problems():
        raise StorageMisconfigured()  # fail closed: never fall back to local disk
    return _cached_storage(s.storage_backend, str(s.media_root), s.media_public_base_url,
                           (s.r2_account_id or "").strip(), (s.r2_access_key_id or "").strip(),
                           (s.r2_bucket or "").strip(), (s.r2_endpoint or "").strip())


def browser_cors_rules(web_origin: str) -> list[dict]:
    """What the bucket must allow: the web app may PUT with a Content-Type, nothing else. Reads never happen
    cross-origin (previews come through the API; Meta is a server)."""
    return [{"AllowedOrigins": [web_origin.rstrip("/")], "AllowedMethods": ["PUT"],
             "AllowedHeaders": ["Content-Type"], "ExposeHeaders": ["ETag"], "MaxAgeSeconds": 3600}]


def storage_status() -> tuple[str, str]:
    """(backend, ok|misconfigured|unavailable|signing_key_missing) for check-config and readiness hints."""
    s = get_settings()
    try:
        st = get_storage()
    except StorageMisconfigured:
        return s.storage_backend, "misconfigured"
    if st.backend == "local":
        try:
            signing.sign("probe")
        except signing.SigningKeyMissing:
            return "local", "signing_key_missing"
        root = Path(s.media_root)
        if not root.exists() or not os.access(root, os.W_OK):
            return "local", "unavailable"
    return st.backend, "ok"


def sha256_file(path: Path) -> tuple[str, int]:
    h, n = hashlib.sha256(), 0
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
            n += len(chunk)
    return h.hexdigest(), n


def unique_token() -> str:
    return uuid.uuid4().hex


def monotonic() -> float:
    return time.monotonic()
