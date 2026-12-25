# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Export destinations over the existing storage adapters (ADR-0141 D1).

A destination stores content-addressed member blobs under ``objects/<sha256hex>``
plus the ``export-manifest.json`` completion marker. Two destinations ship:

- ``LocalDirDestination`` — a plain directory; always works, fully offline.
- ``S3Destination`` — any S3-compatible endpoint via the **existing** optional
  boto3 path; WORM writes are delegated to the shipped
  :class:`novafabric.storage._s3_worm.S3WormAdapter` (ADR-0031/0062).

``azure://`` / ``gcs://`` are planned (ADR-0141 P2) and raise a clear error.
No new storage backend is introduced.
"""

from __future__ import annotations

import os
import re
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import unquote_to_bytes

from novafabric._safe_path import atomic_write_bytes
from novafabric.object_capsule_store.cas import compute_sha256
from novafabric.storage._s3_errors import s3_failure_text

_OBJECTS_PREFIX = "objects/"
_MISMATCH = "bytes at the destination do not match the member"


class DestinationError(Exception):
    """The destination URI cannot be resolved or written."""


class FileTooLargeError(OSError):
    """A file holds more bytes than its reader accepts."""


def read_bounded(path: Path, max_bytes: int) -> bytes:
    """The bytes of *path*, refusing more than *max_bytes*.

    Counts what is read, not what ``stat`` reports: a ``/proc`` file reports 0
    and a file can grow after it was checked.
    """
    chunks: list[bytes] = []
    total = 0
    with open(path, "rb") as handle:
        while chunk := handle.read(min(1024 * 1024, max_bytes + 1 - total)):
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise FileTooLargeError(f"{path.name} is over the {max_bytes} byte limit")
    return b"".join(chunks)


def blob_key(content_hash: str) -> str:
    """Relative CAS key for a member blob: ``objects/<sha256hex>``."""
    return _OBJECTS_PREFIX + content_hash.removeprefix("sha256:")


class ExportDestination(Protocol):
    """Where member blobs and the manifest are written / read back."""

    uri: str

    def blob_exists(self, content_hash: str) -> bool:
        """True if the content-addressed blob is already present (skip → resume)."""
        ...

    def put_blob(self, content_hash: str, data: bytes, *, worm: bool = False) -> None:
        """Write one member blob content-addressed; optionally under WORM retention."""
        ...

    def get_blob(self, content_hash: str) -> bytes | None:
        """Read back a member blob for verification; ``None`` if missing."""
        ...

    def lock_blob(self, content_hash: str) -> str | None:
        """Apply WORM protection to an already-present blob after checking its bytes.

        Returns ``None`` when the blob is protected, else why it is not. A store
        that accepts a lock request and then does not show the lock raises
        ``WormLockUnverifiedError``.
        """
        ...

    def get_manifest(self, name: str) -> bytes | None:
        """The manifest object already at the destination; ``None`` if there is none."""
        ...

    def put_manifest(self, name: str, data: bytes, *, worm: bool = False) -> None:
        """Write the manifest object — always the final write of an export."""
        ...


class LocalDirDestination:
    """A local directory destination (local-first default; no service, no cloud)."""

    def __init__(
        self, root: Path, uri: str | None = None, *, max_blob_bytes: int | None = None
    ) -> None:
        self.root = root
        #: ``get_blob`` raises ``FileTooLargeError`` past this; None reads any size.
        self.max_blob_bytes = max_blob_bytes
        self.uri = uri if uri is not None else str(root)

    def _blob_path(self, content_hash: str) -> Path:
        return self.root / blob_key(content_hash)

    def blob_exists(self, content_hash: str) -> bool:
        return self._blob_path(content_hash).is_file()

    def put_blob(self, content_hash: str, data: bytes, *, worm: bool = False) -> None:
        self._atomic_write(self._blob_path(content_hash), data, worm=worm)

    def get_blob(self, content_hash: str) -> bytes | None:
        path = self._blob_path(content_hash)
        if not path.is_file():
            return None
        if self.max_blob_bytes is not None:
            return read_bounded(path, self.max_blob_bytes)
        return path.read_bytes()

    def lock_blob(self, content_hash: str) -> str | None:
        # One descriptor for check and chmod, so both act on the same file.
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(self._blob_path(content_hash), flags)
            with os.fdopen(fd, "rb") as handle:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    return "not a regular file"
                if "sha256:" + compute_sha256(handle.read()) != content_hash:
                    return _MISMATCH
                if os.fstat(fd).st_mode & 0o222:
                    os.fchmod(fd, 0o444)
                if os.fstat(fd).st_mode & 0o222:
                    return "the file system kept the file writable"
        except OSError as exc:
            return f"cannot make read-only: {exc}"
        return None

    def get_manifest(self, name: str) -> bytes | None:
        path = self.root / name
        # A link is not this export's manifest: its target is never copied aside.
        return path.read_bytes() if path.is_file() and not path.is_symlink() else None

    def put_manifest(self, name: str, data: bytes, *, worm: bool = False) -> None:
        self._atomic_write(self.root / name, data, worm=worm)

    @staticmethod
    def _atomic_write(path: Path, data: bytes, *, worm: bool) -> None:
        # One durable rename over the old file: never an unlink-then-rename window
        # with no file at *path*. ``worm`` is local best-effort immutability (0o444);
        # real retention is destination-side (ADR-0031 caveat — the manifest
        # records the *intent*).
        from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

        check_export_directory(path.parent)
        atomic_write_bytes(path, data, mode=0o444 if worm else None)


class S3Destination:
    """Any S3-compatible endpoint via the existing optional boto3 path.

    WORM puts delegate to the shipped ``S3WormAdapter`` (Object Lock COMPLIANCE
    mode, ADR-0031); plain puts use the same client. The endpoint is always
    configurable (``endpoint_url`` / ``NOVA_S3_ENDPOINT_URL``) so any private
    S3-compatible OSS deployment works — no hosted service is required.
    """

    def __init__(
        self,
        bucket: str,
        prefix: str,
        uri: str,
        client: object | None = None,
        endpoint_url: str | None = None,
        worm_retention_days: int = 365,
    ) -> None:
        self.uri = uri
        self._bucket = bucket
        self._prefix = prefix
        self._retention_days = worm_retention_days
        endpoint = endpoint_url or os.environ.get("NOVA_S3_ENDPOINT_URL")
        self._endpoint = endpoint
        if client is None:  # pragma: no cover — exercised only with boto3 installed
            try:
                import boto3
                from botocore.config import Config
            except ImportError as exc:
                raise DestinationError(
                    "boto3 is required for s3:// destinations: "
                    'pip install "novafabric[worm-s3]"'
                ) from exc
            try:
                # botocore waits 60 s for each attempt; the number of attempts is unchanged.
                client = boto3.client(
                    "s3", endpoint_url=endpoint, config=Config(connect_timeout=10)
                )
            except Exception as exc:
                # boto3 raises a plain ValueError for an endpoint URL without a scheme.
                if not (isinstance(exc, ValueError) or _is_botocore_error(exc)):
                    raise
                raise DestinationError(
                    f"cannot open an S3 client: {s3_failure_text(exc, endpoint)}"
                ) from None
        self._client: Any = client
        # Reuse the shipped WORM adapter for retention writes (ADR-0031/0062).
        from novafabric.storage._s3_worm import S3WormAdapter

        self._worm_adapter = S3WormAdapter(bucket, client=self._client)

    def _key(self, relative: str) -> str:
        return self._prefix + relative

    def blob_exists(self, content_hash: str) -> bool:
        return self._head(self._key(blob_key(content_hash)))

    def _head(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self._bucket, Key=key)
            return True
        except Exception as exc:
            if _is_not_found(exc):
                return False
            _raise_if_store_refused(exc, "check", self._bucket, key, self._endpoint)
            raise

    def put_blob(self, content_hash: str, data: bytes, *, worm: bool = False) -> None:
        self._put(self._key(blob_key(content_hash)), data, worm=worm)

    def get_blob(self, content_hash: str) -> bytes | None:
        return self._get(self._key(blob_key(content_hash)))

    def get_manifest(self, name: str) -> bytes | None:
        return self._get(self._key(name))

    def _get(self, key: str) -> bytes | None:
        try:
            resp = self._client.get_object(Bucket=self._bucket, Key=key)
            return bytes(resp["Body"].read())
        except Exception as exc:
            if _is_not_found(exc):
                return None
            _raise_if_store_refused(exc, "read", self._bucket, key, self._endpoint)
            raise

    def lock_blob(self, content_hash: str) -> str | None:
        target = {"Bucket": self._bucket, "Key": self._key(blob_key(content_hash))}
        until = datetime.now(tz=timezone.utc) + timedelta(days=self._retention_days)
        until = until.replace(microsecond=0)  # a store need not keep sub-second digits
        refused: Exception | None = None
        try:
            resp = self._client.get_object(**target)
            if "sha256:" + compute_sha256(bytes(resp["Body"].read())) != content_hash:
                return _MISMATCH
            if resp.get("VersionId"):  # lock exactly the version that was checked
                target["VersionId"] = resp["VersionId"]
            try:
                self._client.put_object_retention(
                    **target,
                    Retention={"Mode": "COMPLIANCE", "RetainUntilDate": until},
                )
            except Exception as exc:
                # COMPLIANCE retention cannot be shortened: a longer one is refused.
                refused = exc
        except Exception as exc:
            return f"cannot apply Object Lock retention: {s3_failure_text(exc, self._endpoint)}"
        from novafabric.storage._s3_worm import WormLockUnverifiedError

        # An accepted request is not a lock; only what the store then shows is.
        try:
            self._confirm_lock(target, until)
        except WormLockUnverifiedError:
            if refused is None:
                raise
            return f"cannot apply Object Lock retention: {s3_failure_text(refused, self._endpoint)}"
        return None

    def _confirm_lock(self, target: dict[str, str], until: datetime) -> None:
        """Raise unless the store shows COMPLIANCE on *target* until at least *until*.

        Nothing is removed: the object was there before this export.
        """
        from novafabric.storage._s3_worm import WormLockUnverifiedError

        name = f"s3://{self._bucket}/{target['Key']}"
        try:
            held = self._client.get_object_retention(**target)["Retention"]
            mode, held_until = held.get("Mode"), held.get("RetainUntilDate")
            locked = mode == "COMPLIANCE" and held_until is not None and held_until >= until
        except Exception as exc:
            raise WormLockUnverifiedError(
                f"could not read back the Object Lock of {name}: "
                f"{s3_failure_text(exc, self._endpoint)}"
            ) from None
        if not locked:
            raise WormLockUnverifiedError(
                f"{name} is not COMPLIANCE-locked until {until.isoformat()} "
                f"(mode={mode!r}, until={held_until!r})"
            )

    def put_manifest(self, name: str, data: bytes, *, worm: bool = False) -> None:
        self._put(self._key(name), data, worm=worm)

    def _put(self, key: str, data: bytes, *, worm: bool) -> None:
        try:
            if worm:
                self._worm_adapter.put(key, data, retention_days=self._retention_days)
            else:
                self._client.put_object(Bucket=self._bucket, Key=key, Body=data)
        except Exception as exc:
            _raise_if_store_refused(exc, "write", self._bucket, key, self._endpoint)
            raise


def _is_botocore_error(exc: Exception) -> bool:
    """True for a failure botocore raised itself: no endpoint, no credentials, a timeout."""
    try:
        from botocore.exceptions import BotoCoreError
    except ImportError:  # an injected client without boto3
        return False
    return isinstance(exc, BotoCoreError)


def _raise_if_store_refused(
    exc: Exception, action: str, bucket: str, key: str, endpoint: str | None = None
) -> None:
    """Turn a store request that failed into :class:`DestinationError`.

    Neither a refusal (``ClientError``) nor a request that got no answer
    (``BotoCoreError``) is an ``OSError``, so left alone both escape the export as a
    traceback; as a ``DestinationError`` the command says the export is resumable. Any
    other exception (a lock that could not be verified, a bug) passes through unchanged.
    """
    if _is_botocore_error(exc):
        # ``from None``: the original text can quote the endpoint URL and its password.
        raise DestinationError(
            f"cannot {action} s3://{bucket}/{key}: {s3_failure_text(exc, endpoint)}"
        ) from None
    response = getattr(exc, "response", None)
    if not isinstance(response, dict) or not isinstance(response.get("Error"), dict):
        return
    error = response["Error"]
    code = str(error.get("Code", "")) or "error"
    detail = str(error.get("Message", "")).strip()
    raise DestinationError(
        f"the store refused to {action} s3://{bucket}/{key}: {code}"
        + (f" ({detail})" if detail else "")
    ) from exc


def _is_not_found(exc: Exception) -> bool:
    """True for boto3 ClientError shapes that mean 'object does not exist'."""
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    code = str(response.get("Error", {}).get("Code", ""))
    return code in ("404", "NoSuchKey", "NotFound")


def _file_uri_path(uri: str) -> str:
    """The absolute local path a ``file:`` URI names (RFC 8089), percent-decoded.

    Parsed by hand: ``urlsplit`` silently drops tabs and newlines from a path.

    Raises:
        DestinationError: another host, a relative form, a query, fragment, NUL,
            ``..`` segment or ``%2F``.
    """
    rest = uri[len("file:") :]
    if rest.startswith("//"):
        host, slash, path = rest[2:].partition("/")
        path = slash + path
        if host.lower() not in ("", "localhost"):
            raise DestinationError(
                "a file: destination must be on this host: use file:///path "
                "or file://localhost/path"
            )
    else:
        path = rest
    if not path.startswith("/"):
        raise DestinationError("a file: destination needs an absolute path: use file:///path")
    if "?" in path or "#" in path:
        raise DestinationError(
            "a file: destination has no query or fragment: percent-encode "
            "'?' as %3F and '#' as %23"
        )
    if "%2f" in path.lower():
        raise DestinationError("a file: destination cannot hide a '/' as %2F")
    decoded = os.fsdecode(unquote_to_bytes(path))
    if ".." in decoded.split("/"):
        raise DestinationError("a file: destination cannot hold a '..' segment")
    if "\0" in decoded:
        raise DestinationError("a file: destination path cannot hold a NUL byte")
    return decoded


def resolve_destination(
    dest: str,
    *,
    s3_client: object | None = None,
    s3_endpoint_url: str | None = None,
    worm_retention_days: int = 365,
) -> ExportDestination:
    """Resolve a ``--dest`` URI to a destination over an existing adapter.

    ``s3://bucket[/prefix]`` → :class:`S3Destination`; a ``file:`` URI → the
    local directory at its absolute path; anything else that is not a
    known-but-unimplemented cloud scheme is a local directory path.
    """
    if dest.startswith("s3://"):
        rest = dest[len("s3://") :]
        bucket, _, prefix = rest.partition("/")
        if not bucket:
            raise DestinationError(f"invalid s3:// destination (no bucket): {dest!r}")
        prefix = prefix.lstrip("/")
        if prefix and not prefix.endswith("/"):
            prefix += "/"
        return S3Destination(
            bucket,
            prefix,
            dest,
            client=s3_client,
            endpoint_url=s3_endpoint_url,
            worm_retention_days=worm_retention_days,
        )
    if dest.startswith(("azure://", "gcs://")):
        raise DestinationError(
            f"{dest.split('://', 1)[0]}:// destinations are planned (ADR-0141 P2) "
            "and not implemented in this release — use s3:// or a local directory."
        )
    if dest[: len("file:")].lower() == "file:":
        dest = _file_uri_path(dest)
    elif scheme := re.match(r"([A-Za-z][A-Za-z0-9+.-]+)://", dest):
        # Read as a path, gs://bucket is a local directory "gs:" reported as exported.
        raise DestinationError(
            f"{scheme[1]}:// is not a supported destination: use s3:// (lower case), a "
            f"file: URI or a local directory (for a directory with this name: ./{scheme[1]}:)"
        )
    return LocalDirDestination(Path(dest), uri=dest)


def worm_retain_until(retention_days: int, *, now: datetime | None = None) -> str:
    """RFC 3339 ``retain_until`` for a retention window starting *now*."""
    base = now if now is not None else datetime.now(tz=timezone.utc)
    retained = base.timestamp() + retention_days * 86400
    stamp = datetime.fromtimestamp(retained, tz=timezone.utc)
    return stamp.isoformat(timespec="microseconds").replace("+00:00", "Z")
