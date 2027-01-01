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
"""Issued-token store for ``nova serve`` (ADR-0252).

``POST /api/admin/tokens`` minted a token, told the operator *"Save this token —
it will not be shown again"*, and wrote it verbatim to
``~/.novafabric/tokens.jsonl``. Two things were wrong with that, both measured:

* the token authenticated nothing — ``verify_token`` compared only against the
  single server token, so every request with an issued token got **401**;
* the file was written at mode **0664** with the secret in cleartext, while
  ``auth.py`` takes deliberate care to create ``.serve-token`` at 0600
  atomically, with a comment explaining why.

This module is the fix. A record stores a **digest**, never the secret, the file
is created 0600 and rewritten 0600, and ``find_active()`` gives ``verify_token``
something to check against so an issued token works and a revoked one does not.

**Issued tokens carry a scope (ADR-0228 D5).** Until that ADR's first slice an
issued token was exactly as powerful as the server token, and this docstring said
so, because ``serve`` authenticated and did not authorize. It does now: a record
carries a ``scope`` field, ``serve.authz`` enforces it per route, and
``POST /api/admin/tokens`` can mint a ``read``-only credential.

A record written **before** that slice has no ``scope`` key and is read as
``admin`` — which is not a default chosen for convenience but the only truthful
reading of what such a credential could already do. Narrowing it retroactively
would silently revoke access an operator was granted.
"""

from __future__ import annotations

import errno
import hashlib
import hmac
import json
import os
import stat
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from novafabric import _paths as _nf_paths
from novafabric._lines import split_lines
from novafabric._safe_path import write_private_file
from novafabric.capture._line_append import append_line

#: Mode for any file holding (or having held) a bearer secret.
_SECRET_MODE = stat.S_IRUSR | stat.S_IWUSR  # 0600


def tokens_path() -> Path:
    """Path to the issued-token file."""
    return _nf_paths.tokens_path()


def fingerprint(token: str) -> str:
    """Short, non-secret handle for a token — what the API and audit log show."""
    return hashlib.sha256(token.encode()).hexdigest()[:16]


def digest(token: str) -> str:
    """Full digest stored in place of the token itself."""
    return "sha256:" + hashlib.sha256(token.encode()).hexdigest()


def record_of(line: str) -> dict[str, Any] | None:
    """The record *line* holds, or ``None`` when it is damaged.

    JSON can spell a lone surrogate (``"\\ud800"``). No digest is made of one and no answer
    can carry it, so a line that holds one is damaged too.
    """
    try:
        line.encode("utf-8")
        record = json.loads(line)
        if "\\ud" in line.lower():
            json.dumps(record, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError):
        return None
    return record if isinstance(record, dict) else None


def _read_lines(path: Path) -> list[tuple[str, dict[str, Any] | None]]:
    """Each line of the store with its record, or ``None`` for a line that holds none.

    A byte that is not UTF-8 damages its own line only: decoded strictly, it refused every
    issued token. ``surrogateescape`` keeps the byte, so :func:`_write_lines` writes it back.
    """
    text = path.read_bytes().decode("utf-8", "surrogateescape")
    return [(line, record_of(line)) for line in split_lines(text)]


def load() -> list[dict[str, Any]]:
    """Every record in the store, oldest first. Malformed lines are skipped."""
    path = tokens_path()
    if not path.exists():
        return []
    return [record for _line, record in _read_lines(path) if record is not None]


def _write_lines(path: Path, lines: list[str]) -> None:
    """Replace *path* with *lines* (one record each): mode 0600, durably, never through a link.

    :func:`~novafabric._safe_path.write_private_file` creates a fresh
    ``O_EXCL | O_NOFOLLOW`` temp file at 0600, fsyncs it, renames it and fsyncs
    the directory. The previous rewrite opened a fixed ``tokens.tmp`` with
    ``O_TRUNC``, so a link planted at that name was written through (and then
    renamed into place), and a crash could leave an empty store.
    """
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(path.parent)
    text = "".join(line + "\n" for line in lines)
    write_private_file(path, text.encode("utf-8", "surrogateescape"))


def _split_ended(path: Path) -> tuple[list[str], int]:
    """The store's lines to keep, and how many ended records were left out.

    A line that is blank is dropped; one that cannot be read as a record is kept as it is.
    """
    if not path.exists():
        return [], 0
    kept: list[str] = []
    dropped = 0
    for line, record in _read_lines(path):
        if not line.strip():
            continue
        if record is not None and _ended(record):
            dropped += 1
        else:
            kept.append(line)
    return kept, dropped


def _now() -> datetime:
    return datetime.now(tz=timezone.utc)


_THREAD_LOCK = threading.Lock()
#: What ``flock`` answers on a filesystem that does not provide it.
_NO_FLOCK_ERRNOS = frozenset(
    {errno.ENOSYS, errno.EOPNOTSUPP, getattr(errno, "ENOTSUP", errno.EOPNOTSUPP), errno.ENOLCK}
)


@contextmanager
def locked() -> Iterator[None]:
    """Hold the store exclusively: one writer at a time, across threads and processes.

    Issuing appends, revoking and pruning rewrite the whole file, so without this a token
    issued while another writer rewrites the store could be lost. The lock is a ``flock`` on
    a file beside the store (the store itself is replaced by rename, so it cannot carry the
    lock); where ``fcntl`` does not exist (Windows), or the filesystem refuses ``flock``,
    only the in-process lock applies.
    """
    with _THREAD_LOCK:
        try:
            import fcntl  # noqa: PLC0415
        except ImportError:  # pragma: no cover - POSIX only
            yield
            return
        from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

        path = tokens_path()
        check_export_directory(path.parent)
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_name(path.name + ".lock")
        fd = os.open(
            lock_path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), _SECRET_MODE
        )
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            except OSError as exc:
                # A filesystem with no flock (Lustre mounted without it answers ENOSYS):
                # the in-process lock still holds. Raising here would make revoke() fail
                # and leave the token active, so it is the lesser evil; the capture line
                # writer degrades the same way. Any other failure is not "no flock here".
                if exc.errno not in _NO_FLOCK_ERRNOS:
                    raise
            yield
        finally:
            os.close(fd)  # closing releases the flock


def _expired(record: dict[str, Any]) -> bool:
    """Whether *record* has a lifetime and it is over.

    A record with no ``expires_at`` never expires. One whose value cannot be read as
    a time counts as expired: a damaged end must not keep a credential alive.
    """
    if "expires_at" not in record:
        return False
    try:
        end = datetime.fromisoformat(str(record["expires_at"]))
    except ValueError:
        return True
    if end.tzinfo is None:
        return True
    return _now() >= end


def _ended(record: dict[str, Any]) -> bool:
    """Whether *record* has a readable lifetime that is over: what pruning may remove.

    Unlike :func:`_expired`, a record with no ``expires_at`` or a damaged one is NOT
    ended here: it is refused by :func:`_expired` already, and removing what cannot be
    read would throw away evidence of what was written.
    """
    if "expires_at" not in record:
        return False
    try:
        end = datetime.fromisoformat(str(record["expires_at"]))
    except ValueError:
        return False
    return end.tzinfo is not None and _now() >= end


class ParentTokenRevoked(ValueError):
    """The issued token that asked for a child token is no longer accepted."""


def issue(
    label: str,
    token: str,
    scope: str = "admin",
    *,
    ttl_s: float | None = None,
    parent_digest: str | None = None,
) -> dict[str, Any]:
    """Append a hash-only record for *token* and return it.

    The returned record is what the API may echo: it carries no secret.

    *scope* is one of ``read`` / ``operate`` / ``admin`` / ``audit``
    (:class:`novafabric.serve.authz.Scope`) and defaults to ``admin`` so that a
    caller that has not been updated mints exactly the credential it minted
    before — the ADR-0228 D4 rule that the existing behaviour stays
    byte-identical. An unrecognised value is rejected here, at the one place a
    scope enters the store, rather than being quietly downgraded on every later
    read.

    *parent_digest*, when given, is the :func:`digest` of the issued token that asked for
    this one: :func:`revoke` of that token revokes this one too. It raises
    :class:`ParentTokenRevoked` if that token is no longer accepted.

    *ttl_s*, when given, is how many seconds the token lives: the record carries
    ``expires_at`` and the store stops finding the token once that time has come.
    Without it the token lives until revoked, as before.

    Issuing also removes the records whose lifetime is over, so a viewer that mints a
    short-lived token every few minutes does not grow the store for ever. Nothing else
    is removed: records without an end, revoked ones still running, and unreadable ones
    stay.
    """
    if ttl_s is not None and (
        isinstance(ttl_s, bool) or not isinstance(ttl_s, int | float) or not 0 < ttl_s < 1e9
    ):
        raise ValueError(f"ttl_s must be a positive, finite number of seconds; not {ttl_s!r}")
    from novafabric.serve.authz import Scope, grantable_scopes

    try:
        label.encode("utf-8")
    except UnicodeEncodeError:  # its line would read as damaged: see record_of
        raise ValueError("the label holds a character that is not valid Unicode") from None
    try:
        parsed = Scope(scope)
    except ValueError as exc:
        raise ValueError(
            f"unknown scope {scope!r}; expected one of "
            f"{sorted(s.value for s in grantable_scopes())}"
        ) from exc
    if parsed not in grantable_scopes():
        raise ValueError(
            f"scope {scope!r} is a route classification, not a grantable scope; "
            f"expected one of {sorted(s.value for s in grantable_scopes())}"
        )
    created = _now()
    record: dict[str, Any] = {
        "label": label,
        "fingerprint": fingerprint(token),
        "token_digest": digest(token),
        "scope": parsed.value,
        "created_at": created.isoformat(),
        "revoked": False,
    }
    if ttl_s is not None:
        record["expires_at"] = (created + timedelta(seconds=ttl_s)).isoformat()
    if parent_digest is not None:
        record["parent_digest"] = parent_digest
    path = tokens_path()
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(path.parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    with locked():
        # Under the lock: a revocation that ran since the caller was checked must
        # not leave a child that nothing would revoke.
        if parent_digest is not None and find_by_digest(parent_digest) is None:
            raise ParentTokenRevoked("the token that asked for this one was revoked")
        kept, dropped = _split_ended(path)
        if dropped:
            # Something ended: write what is left plus the new record in one atomic replace.
            # Lines that cannot be read as a record are kept byte for byte: they are not
            # provably over, and may be evidence of what was written.
            _write_lines(path, [*kept, json.dumps(record)])
            harden(path)
            return record
        # O_APPEND with an explicit mode: a write-then-chmod leaves a window where
        # the file is readable at the umask default (auth.py makes the same point).
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, _SECRET_MODE)
        # append_line: glued onto a torn last line, the new token would never work.
        with os.fdopen(fd, "a+b") as fh:
            append_line(fh, (json.dumps(record) + "\n").encode("utf-8"), name=path.name)
            os.fsync(fh.fileno())  # an issued token must survive a crash
        harden(path)
    return record


def harden(path: Path | None = None) -> bool:
    """Narrow the store to 0600 if it is wider. Returns True if it changed.

    Called on every write, and on the first read after startup, so a file left
    world-readable by an older version is repaired rather than merely reported.
    """
    target = path or tokens_path()
    try:
        current = stat.S_IMODE(target.stat().st_mode)
    except OSError:
        return False
    if current == _SECRET_MODE:
        return False
    try:
        os.chmod(target, _SECRET_MODE)
    except OSError:
        return False
    return True


def find_active(candidate: str) -> dict[str, Any] | None:
    """Return the non-revoked record matching *candidate*, or None.

    Legacy records written before ADR-0252 hold the secret under ``token``
    instead of a digest. They are still accepted — locking an operator out of
    their own dashboard to punish them for an old file would be the wrong trade
    — but nothing writes that shape any more, and the file is hardened to 0600
    on the way past.
    """
    if not candidate:
        return None
    harden()
    wanted = digest(candidate).encode()
    for record in load():
        if record.get("revoked") or _expired(record):
            continue
        stored = record.get("token_digest")
        if isinstance(stored, str) and hmac.compare_digest(stored.encode(), wanted):
            return record
        legacy = record.get("token")
        if isinstance(legacy, str) and hmac.compare_digest(
            digest(legacy).encode(), wanted
        ):
            return record
    return None


def is_active_digest(token_digest: str) -> bool:
    """True when :func:`find_by_digest` finds a record."""
    return find_by_digest(token_digest) is not None


def was_issued(token_digest: str) -> bool:
    """True when the store holds a record of this digest, revoked or expired included."""
    return any(_digest_of(record) == token_digest for record in load())


def find_by_digest(token_digest: str) -> dict[str, Any] | None:
    """Return the non-revoked record whose token has :func:`digest` *token_digest*.

    For a holder of the digest only, never of the token: a download ticket keeps
    the digest of the issued token that minted it and re-checks it here, so
    revoking that token also voids its outstanding tickets.
    """
    if not token_digest:
        return None
    wanted = token_digest.encode()
    for record in load():
        if record.get("revoked") or _expired(record):
            continue
        stored = record.get("token_digest")
        if isinstance(stored, str) and hmac.compare_digest(stored.encode(), wanted):
            return record
        legacy = record.get("token")
        if isinstance(legacy, str) and hmac.compare_digest(digest(legacy).encode(), wanted):
            return record
    return None


def _digest_of(record: dict[str, Any]) -> str | None:
    """The digest of *record*'s token; a record from before ADR-0252 holds the token."""
    stored = record.get("token_digest")
    if isinstance(stored, str):
        return stored
    legacy = record.get("token")
    return digest(legacy) if isinstance(legacy, str) else None


def _with_children(
    records: list[dict[str, Any] | None], chosen: set[int]
) -> set[int]:
    """*chosen*, and every active record a chosen token asked for, however indirectly."""
    found = set(chosen)
    newest = set(chosen)
    while newest:
        parents = {d for i in newest if (r := records[i]) is not None and (d := _digest_of(r))}
        newest = {
            i
            for i, r in enumerate(records)
            if i not in found
            and r is not None
            and not r.get("revoked")
            and isinstance(r.get("parent_digest"), str)
            and r["parent_digest"] in parents
        }
        found |= newest
    return found


def _revoke_where(matches: Callable[[dict[str, Any]], bool]) -> int:
    """Mark the records *matches* accepts as revoked; returns how many.

    A token that a revoked one asked for is revoked with it, and counted. Every other
    line is written back byte for byte: one that cannot be read as a record may be
    evidence of what was written.
    """
    path = tokens_path()
    with locked():
        if not path.exists():
            return 0
        rows = list(_read_lines(path))
        records = [record for _, record in rows]
        chosen = _with_children(
            records, {i for i, r in enumerate(records) if r is not None and matches(r)}
        )
        lines: list[str] = []
        for i, (line, record) in enumerate(rows):
            if i in chosen and record is not None:
                record["revoked"] = True
                line = json.dumps(record)
            lines.append(line)
        if chosen:
            _write_lines(path, lines)
    return len(chosen)


def revoke(fp: str) -> bool:
    """Revoke the token with fingerprint *fp*, and every token it asked for.

    False if there is no such token.
    """
    return _revoke_where(lambda r: r.get("fingerprint") == fp) > 0


def revoke_digest(token_digest: str) -> bool:
    """Revoke the active record stored under *token_digest*. False if there is none."""
    return _revoke_where(
        lambda r: r.get("token_digest") == token_digest and not r.get("revoked")
    ) > 0


def revoke_label(label: str) -> int:
    """Revoke every active record issued under *label*; returns how many."""
    return _revoke_where(lambda r: r.get("label") == label and not r.get("revoked"))


def legacy_plaintext_count() -> int:
    """How many records still store the secret itself. For `nova doctor`."""
    return sum(1 for record in load() if isinstance(record.get("token"), str))


def unreadable_lines() -> list[int]:
    """Numbers of the lines :func:`load` skips. For `nova doctor`.

    Such a line authenticates nothing, but a torn one can still hold the secret an old
    record stored. Raises ``OSError`` for a store that is there and cannot be read, a
    link loop and a link to nothing included.
    """
    path = tokens_path()
    try:
        lines = _read_lines(path)
    except FileNotFoundError:
        if path.is_symlink():
            raise
        return []
    return [
        number
        for number, (line, record) in enumerate(lines, start=1)
        if line.strip() and record is None
    ]
