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
"""Capsule Manifest Chain Writer (cap-001 — FR-01, FR-02, FR-05).

Writes one immutable JSON commit per ``put_capsule()`` call to:

    _capsule_log/<tenant>/<run_id>/<version>.json

Key design invariants:
- Per-(tenant, run_id) sharding — no global singleton (FR-05).
- Conditional-PUT via ``put_log_object_if_absent()`` (If-None-Match: * semantics)
  for the first commit; version-keyed files are already unique per version
  so subsequent commits write to a new key and never collide (FR-02).
- Only step 5 of the 5-step protocol makes a capsule visible to consumers
  (FR-06): writing the chain commit is the "commit point".
- Chain log objects are NOT WORM-locked (per build-prompt hard constraint).
"""

from __future__ import annotations

import hashlib
import logging
import time
from typing import Any

from novafabric.object_capsule_store._failure import failure_is_not_the_rows
from novafabric.object_capsule_store.cas import validate_key_component
from novafabric.object_capsule_store.exceptions import ChainCommitConflict, ChainIntegrityError
from novafabric.object_capsule_store.models import ManifestCommit
from novafabric.object_capsule_store.worm.base import ConditionalPutConflict, WormAdapter

log = logging.getLogger(__name__)

# Maximum retries on conditional-PUT conflict (version collision is impossible
# because version numbers are globally unique per (tenant, run_id) — but we
# include retry logic for robustness in pathological edge cases).
_MAX_RETRIES = 32

# ---------------------------------------------------------------------------
# Chain key helpers
# ---------------------------------------------------------------------------

def _version_key(tenant: str, run_id: str, version: int) -> str:
    """Return the object-store key for a single chain commit.

    Formatting only: the backup lister rebuilds keys it already found in the
    store. Writers validate the segments first (see :meth:`ManifestChainWriter.append`).
    """
    return f"_capsule_log/{tenant}/{run_id}/{version:010d}.json"


def _tombstone_key(tenant: str, run_id: str, version: int) -> str:
    """Return the key for a tombstone commit."""
    return f"_capsule_log/{tenant}/{run_id}/{version:010d}.json"


def _chain_prefix(tenant: str, run_id: str) -> str:
    """Return ``_capsule_log/<tenant>/<run_id>/``; each must be one key segment.

    The listing under this prefix is recursive, so a ``run_id`` of ``r1/x``
    (or a tenant of ``t/r1``) would nest a second chain inside run ``r1``'s
    and the two would be read, versioned and appended as one.
    """
    validate_key_component("tenant", tenant)
    validate_key_component("run_id", run_id)
    return f"_capsule_log/{tenant}/{run_id}/"


def _direct_children(prefix: str, keys: list[str]) -> tuple[list[str], int]:
    """Split a recursive listing of *prefix* into its direct children.

    Adapters list recursively (S3, GCS and Azure list every key under the
    prefix; :meth:`WormAdapter.list_objects` takes no delimiter). A chain
    written before tenant and run_id had to be single key segments sits
    nested under another chain's prefix (tenant ``acme/x`` run ``r`` is under
    tenant ``acme``'s run ``x``); its keys have a ``/`` after the prefix and
    are not this chain's.

    Returns ``(direct_keys, nested_count)``.
    """
    direct: list[str] = []
    nested = 0
    for key in keys:
        if not key.startswith(prefix):
            continue
        if "/" in key[len(prefix):]:
            nested += 1
            continue
        direct.append(key)
    return direct, nested


# ---------------------------------------------------------------------------
# Chain state — current head version
# ---------------------------------------------------------------------------

def _get_current_version(adapter: WormAdapter, tenant: str, run_id: str) -> int:
    """Scan chain log prefix and return the highest committed version number.

    Only direct children of the prefix count: a nested chain's versions
    must not move this chain's head. Returns 0 if no commits exist yet.
    """
    prefix = _chain_prefix(tenant, run_id)
    keys, _nested = _direct_children(prefix, adapter.list_objects(prefix))
    versions = []
    for k in keys:
        fname = k.split("/")[-1]
        # strip .json or .checkpoint.ndjson suffix
        stem = fname.replace(".checkpoint.ndjson", "").replace(".json", "")
        try:
            versions.append(int(stem))
        except ValueError:
            pass
    return max(versions) if versions else 0


# ---------------------------------------------------------------------------
# Chain Writer
# ---------------------------------------------------------------------------

class ManifestChainWriter:
    """Appends immutable JSON commit objects to the per-(tenant, run_id) chain.

    Args:
        adapter:           WormAdapter instance (chain objects are written via
                           ``put_log_object`` / ``put_log_object_if_absent``).
        max_retries:       Maximum retries on conflict before raising
                           ``ChainCommitConflict``.
    """

    def __init__(self, adapter: WormAdapter, max_retries: int = _MAX_RETRIES) -> None:
        self._adapter = adapter
        self._max_retries = max_retries
        # Per-(tenant, run_id) version cache — avoids O(n) list_objects on every append.
        # This is an optimisation for sequential single-writer usage.
        # Concurrent writers must still handle ConditionalPutConflict.
        self._version_cache: dict[tuple[str, str], int] = {}

    def _get_next_version(self, tenant: str, run_id: str) -> int:
        """Return the next version for (tenant, run_id), using cache when possible."""
        key = (tenant, run_id)
        if key in self._version_cache:
            return self._version_cache[key] + 1
        # Cache miss — scan the store once
        current = _get_current_version(self._adapter, tenant, run_id)
        return current + 1

    def _commit_version(self, tenant: str, run_id: str, version: int) -> None:
        """Record that *version* was successfully committed."""
        self._version_cache[(tenant, run_id)] = version

    def append(
        self,
        tenant: str,
        run_id: str,
        capsule_uri: str,
        capsule_sha256: str,
        novaseal_leaf_hash: str | None = None,
        signed_at: str | None = None,
        operation: str = "put",
        stats: dict[str, Any] | None = None,
        compression_dict_id: str | None = None,
    ) -> ManifestCommit:
        """Append one commit to the chain and return the written ``ManifestCommit``.

        Uses optimistic concurrency:
        - Uses an in-process version cache for single-writer performance (O(1) per write).
        - On ConditionalPutConflict (concurrent writer), re-reads the store and retries.
        - Writes to ``<version+1>.json`` using ``put_log_object_if_absent``
          (If-None-Match: * semantics) for the very first commit.
        - For subsequent versions (version > 0), writes to a *new* key
          ``<next_version>.json`` — these never conflict because each version
          number is unique per (tenant, run_id).

        Each commit includes ``prev_commit_hash`` (OQ-027 hash-chain linkage):
        - Version 1: prev_commit_hash=None (genesis).
        - Version N>1: SHA-256 of the immediately preceding commit's canonical JSON.

        Raises:
            ChainCommitConflict: if retries are exhausted.
            ValueError: if ``tenant`` or ``run_id`` is not one key segment
                (checked before anything is read or written).
        """
        _chain_prefix(tenant, run_id)  # validates both segments
        for attempt in range(self._max_retries):
            next_version = self._get_next_version(tenant, run_id)

            # Compute prev_commit_hash for hash-chain linkage (OQ-027).
            # Hash is computed over model_dump_json() of the *parsed* previous commit
            # (not raw stored bytes) so that the verification path in _verify_chain_integrity
            # can reproduce the same value without raw-byte access.
            prev_commit_hash: str | None = None
            if next_version > 1:
                prev_key = _version_key(tenant, run_id, next_version - 1)
                try:
                    prev_raw = self._adapter.get_object(prev_key)
                    prev_commit_obj = ManifestCommit.model_validate_json(prev_raw)
                    prev_commit_hash = hashlib.sha256(
                        prev_commit_obj.model_dump_json().encode("utf-8")
                    ).hexdigest()
                except Exception as exc:
                    # Fail closed: a version > 1 whose predecessor cannot be read
                    # must not be written with prev_commit_hash=None — that would
                    # silently forge a genesis-looking commit and break the
                    # tamper-evident hash chain. (Enterprise-hardening 3.3.)
                    raise ChainIntegrityError(
                        tenant=tenant,
                        run_id=run_id,
                        reason=(
                            f"cannot read predecessor {prev_key!r} for "
                            f"version={next_version}: {exc}"
                        ),
                    ) from exc

            commit = ManifestCommit(
                version=next_version,
                timestamp_ms=int(time.time() * 1000),
                operation=operation,
                capsule_uri=capsule_uri,
                capsule_sha256=capsule_sha256,
                run_id=run_id,
                tenant=tenant,
                novaseal_leaf_hash=novaseal_leaf_hash,
                signed_at=signed_at,
                stats=stats or {},
                compression_dict_id=compression_dict_id,
                prev_commit_hash=prev_commit_hash,
            )
            data = commit.model_dump_json().encode("utf-8")
            key = _version_key(tenant, run_id, next_version)
            try:
                # Conditional-PUT (If-None-Match: *) for EVERY version, not just
                # the genesis commit. The in-process version cache is not shared
                # across writer processes, so two writers can compute the same
                # next_version; a plain PUT would let the second silently
                # overwrite the first and break the hash chain. If-None-Match
                # makes the loser raise ConditionalPutConflict and retry.
                # (Enterprise-hardening 3.2.)
                self._adapter.put_log_object_if_absent(key, data)
                self._commit_version(tenant, run_id, next_version)
                log.debug(
                    "Chain commit written: tenant=%s run_id=%s version=%d",
                    tenant, run_id, next_version,
                )
                return commit
            except ConditionalPutConflict:
                # Invalidate cache — another writer committed concurrently
                self._version_cache.pop((tenant, run_id), None)
                log.debug(
                    "Chain commit conflict (attempt %d/%d): tenant=%s run_id=%s next_version=%d",
                    attempt + 1, self._max_retries, tenant, run_id, next_version,
                )
                continue
        raise ChainCommitConflict(tenant=tenant, run_id=run_id, retries=self._max_retries)

    def read_chain(
        self, tenant: str, run_id: str, verify_integrity: bool = True
    ) -> list[ManifestCommit]:
        """Read and return all commits for (tenant, run_id) in version order.

        Args:
            verify_integrity: If True (default), enforce OQ-027 integrity checks:
                - Version contiguity: versions must be 1, 2, ..., N with no gaps
                  or duplicates.
                - Hash-chain linkage: ``prev_commit_hash`` must equal SHA-256
                  of the previous commit's canonical JSON, and version 1 must
                  not name a predecessor.  Only commits from before the field
                  existed (no ``prev_commit_hash`` key, with no commit before
                  them carrying one) are accepted unlinked; a ``null`` after
                  version 1 is refused.
                - Ownership: every commit names this ``tenant`` and ``run_id``.
                  A commit file of another chain copied in beside this
                  chain's commits is refused.

        Only direct children of ``_capsule_log/<tenant>/<run_id>/`` are read.
        A chain nested deeper (written before key segments were validated,
        e.g. tenant ``acme/x`` run ``r`` under tenant ``acme``'s run ``x``) is
        not this chain: its keys are skipped and counted in a warning log.

        Raises:
            ValueError: if ``tenant`` or ``run_id`` is not one key segment.
            ChainIntegrityError: if any integrity check fails and
                ``verify_integrity=True``.
        """
        prefix = _chain_prefix(tenant, run_id)
        keys, nested = _direct_children(prefix, self._adapter.list_objects(prefix))
        if nested:
            log.warning(
                "Chain read skipped %d nested key(s) under %s: they belong to "
                "another chain written before tenant and run_id had to be "
                "single key segments",
                nested, prefix,
            )
        commits: list[ManifestCommit] = []
        for key in sorted(keys):
            if key.endswith(".checkpoint.ndjson"):
                continue  # handled by checkpoint.py
            raw = self._adapter.get_object(key)
            commits.append(ManifestCommit.model_validate_json(raw))
        commits = sorted(commits, key=lambda c: c.version)

        if verify_integrity and commits:
            _verify_chain_integrity(tenant, run_id, commits)

        return commits

    def has_put(self, tenant: str, run_id: str, capsule_uri: str) -> bool:
        """Whether a readable commit of this chain puts *capsule_uri*.

        Reads newest first and stops at the first match. A commit that is gone or
        does not parse is skipped: :meth:`append` needs only the newest one, so it
        must not stop a later put. A store that cannot be asked raises.
        """
        prefix = _chain_prefix(tenant, run_id)
        keys, _ = _direct_children(prefix, self._adapter.list_objects(prefix))
        for key in sorted(keys, reverse=True):
            if key.endswith(".checkpoint.ndjson"):
                continue
            try:
                commit = ManifestCommit.model_validate_json(self._adapter.get_object(key))
            except Exception as exc:
                if failure_is_not_the_rows(exc):
                    raise
                log.warning("Chain lookup skipped the unreadable commit %s: %s", key,
                            type(exc).__name__)
                continue
            if commit.operation == "put" and commit.capsule_uri == capsule_uri:
                return True
        return False

    def read_since(self, tenant: str, run_id: str, after_version: int) -> list[ManifestCommit]:
        """Return all commits with version > *after_version*."""
        return [c for c in self.read_chain(tenant, run_id) if c.version > after_version]

    def append_tombstone(
        self,
        tenant: str,
        run_id: str,
        capsule_uri: str,
        capsule_sha256: str,
    ) -> ManifestCommit:
        """Append a tombstone (logical deletion marker) commit (FR-09)."""
        return self.append(
            tenant=tenant,
            run_id=run_id,
            capsule_uri=capsule_uri,
            capsule_sha256=capsule_sha256,
            operation="tombstone",
        )


# ---------------------------------------------------------------------------
# Integrity helpers (OQ-027)
# ---------------------------------------------------------------------------

def _verify_chain_integrity(
    tenant: str, run_id: str, commits: list[ManifestCommit]
) -> None:
    """Verify version contiguity and hash-chain linkage for a sorted commit list.

    Old commits are told apart by the JSON key, not the value: the writer that
    predates linking had no ``prev_commit_hash`` field, while every later one
    serializes it (``null`` only at version 1). The check cannot catch someone
    who can rewrite commit files and drops the key from all of them or
    recomputes the hashes: commits are not signed.

    Args:
        tenant:  Tenant identifier (for error messages).
        run_id:  Run identifier (for error messages).
        commits: Sorted list of ``ManifestCommit`` objects (version ascending).

    Raises:
        ChainIntegrityError: on version gap, duplicate, or a broken or missing
            hash-chain link.
    """
    prev_bytes: bytes | None = None
    linking_started = False
    for i, commit in enumerate(commits):
        if commit.tenant != tenant or commit.run_id != run_id:
            raise ChainIntegrityError(
                tenant=tenant,
                run_id=run_id,
                reason=(
                    f"commit version {commit.version} belongs to "
                    f"tenant={commit.tenant!r} run_id={commit.run_id!r}, "
                    "not to this chain"
                ),
            )
        expected_version = i + 1
        if commit.version != expected_version:
            raise ChainIntegrityError(
                tenant=tenant,
                run_id=run_id,
                reason=(
                    f"Version contiguity failure at position {i}: "
                    f"expected version {expected_version}, got {commit.version}"
                ),
            )
        has_link_field = "prev_commit_hash" in commit.model_fields_set
        if commit.prev_commit_hash is None:
            if commit.version > 1 and (has_link_field or linking_started):
                raise ChainIntegrityError(
                    tenant=tenant,
                    run_id=run_id,
                    reason=(
                        f"Hash-chain link missing at version {commit.version}: "
                        "no prev_commit_hash, but this is not a commit from "
                        "before hash linking"
                    ),
                )
        elif prev_bytes is None:
            raise ChainIntegrityError(
                tenant=tenant,
                run_id=run_id,
                reason=(
                    f"Hash-chain break at version {commit.version}: the first "
                    "commit names a predecessor"
                ),
            )
        else:
            expected_hash = hashlib.sha256(prev_bytes).hexdigest()
            if commit.prev_commit_hash != expected_hash:
                raise ChainIntegrityError(
                    tenant=tenant,
                    run_id=run_id,
                    reason=(
                        f"Hash-chain break at version {commit.version}: "
                        f"expected prev_commit_hash={expected_hash!r}, "
                        f"got {commit.prev_commit_hash!r}"
                    ),
                )
        linking_started = linking_started or has_link_field
        prev_bytes = commit.model_dump_json().encode("utf-8")
