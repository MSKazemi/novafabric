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
"""ObjectCapsuleStore — 5-step put_capsule() protocol (cap-002, FR-06).

Protocol (strict order — a kill between any two steps leaves the capsule
invisible to ``list_capsules()``):

    Step 1. Compute canonical SHA-256 and validate against caller assertion.
    Step 2. PutObject data with WORM policy.
    Step 3. NovaSeal.sign(sha256) → NovaSealLeaf   [synchronous, p99 < 200 ms]
    Step 4. PutObject NovaSeal sibling JSON at
            capsules/<tenant>/<sha[:4]>/<sha>/novaseal.json
            (identical WORM policy via WormAdapter.apply_identical()).
    Step 5. Append chain commit → capsule becomes visible.

If Step 3 raises ``NovaSealUnavailable``:
    - Enqueue to Local WAL (fsync-durable before returning).
    - Return ``CapsuleReceipt(status=PENDING_SIGNATURE)``.
    - Chain log commits == 0.
    - WAL row count == 1.

Idempotency (FR-08):
    If the data object already exists (same sha256 key), steps 2 and 4 are
    skipped (the object is already uploaded).  Only one chain commit is written.
    The existing object is reused only after its bytes are streamed through
    SHA-256 and match; otherwise ``CapsuleIntegrityError`` is raised, no chain
    commit is written and no receipt is returned.

Retention lock:
    Nothing is committed for an object whose lock the adapter looked for and
    could not confirm: a new upload reporting ``lock_verified=False``, or an
    existing data object or sibling for which ``WormAdapter.confirm_lock``
    answers ``False``.  Both raise ``WormPolicyViolation``.  An adapter that
    does not report locks (``None``) is not affected.  An upload marked
    ``accepted_unverified``, which an adapter does only when the operator
    configured it to, is committed although its lock was not verified.

OTel trace propagation:
    Propagates OpenTelemetry trace context from the upstream Event Envelope v1
    (FR: NFR-O02).  Uses stdlib ``opentelemetry.trace`` if available; no-ops
    gracefully if not installed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import sqlite3
import threading
from collections.abc import Callable
from typing import Any, Literal

from novafabric.object_capsule_store._failure import (
    NO_ANSWERS_TO_STOP,
    failure_is_not_the_rows,
    store_failure_text,
    store_gave_no_answer,
)
from novafabric.object_capsule_store.cas import (
    canonical_header,
    compute_sha256,
    derive_key,
    derive_novaseal_key,
    validate_key_component,
    validate_sha256,
)
from novafabric.object_capsule_store.checkpoint import CheckpointCompactor
from novafabric.object_capsule_store.exceptions import (
    CapsuleIntegrityError,
    CompressionDictNotFound,
    NovaSealUnavailable,
    WalDrainerAlreadyRunning,
    WormPolicyViolation,
)
from novafabric.object_capsule_store.local_wal import DEFAULT_MAX_WAL_ATTEMPTS, LocalWal
from novafabric.object_capsule_store.manifest_chain import ManifestChainWriter
from novafabric.object_capsule_store.models import CapsuleReceipt, ReceiptStatus, WalEntry
from novafabric.object_capsule_store.novaseal_client import (
    LOG_REF_KEYS,
    NovaSealClient,
    NovaSealLeaf,
)
from novafabric.object_capsule_store.wal_drainer import (
    DEFAULT_INTERVAL_S,
    DEFAULT_MAX_BACKOFF_S,
    DEFAULT_MAX_PER_TICK,
    DEFAULT_STOP_TIMEOUT_S,
    DrainResult,
    WalDrainer,
    age_seconds,
)
from novafabric.object_capsule_store.worm.base import WormAdapter, WormPutResult
from novafabric.object_capsule_store.zstd_dict import ZstdDictRegistry

log = logging.getLogger(__name__)

_DEFAULT_RETENTION_DAYS = 1825  # 5 years (MiFID II / SEC 17a-4)
_DEFAULT_CHECKPOINT_EVERY = 1_000
#: String fields of a ``novaseal.json`` sibling, besides ``capsule_sha256``.
_SIBLING_FIELDS = ("leaf_hash", "signed_at", "dsse_envelope")

_DrainOutcome = Literal[
    "drained", "unavailable", "no_answer", "store_error", "failed", "wal_failed"
]


class ObjectCapsuleStore:
    """Content-addressed, WORM-backed, NovaSeal-signed capsule store.

    The store is content-agnostic — it stores opaque bytes addressed by
    SHA-256.  Payload schema validation is the responsibility of upstream
    collectors (cross-study contract with parent-child capsule study).

    Args:
        adapter:         ``WormAdapter`` instance for the backend.
        novaseal_client: ``NovaSealClient`` wrapping the existing NovaSeal.
        wal:             ``LocalWal`` instance for WAL fallback.
        retention_days:  Default WORM retention in calendar days.
        checkpoint_every: Emit checkpoint every N commits.
    """

    def __init__(
        self,
        adapter: WormAdapter,
        novaseal_client: NovaSealClient,
        wal: LocalWal,
        retention_days: int = _DEFAULT_RETENTION_DAYS,
        checkpoint_every: int = _DEFAULT_CHECKPOINT_EVERY,
        zstd_registry: ZstdDictRegistry | None = None,
        max_wal_attempts: int = DEFAULT_MAX_WAL_ATTEMPTS,
    ) -> None:
        self._adapter = adapter
        self._novaseal = novaseal_client
        self._wal = wal
        self._retention_days = retention_days
        self._max_wal_attempts = max_wal_attempts
        self._chain = ManifestChainWriter(adapter)
        self._compactor = CheckpointCompactor(adapter, checkpoint_every=checkpoint_every)
        self._zstd = zstd_registry
        # Serialises drains: a manual drain_wal() racing the background drainer
        # would sign the same row twice and append two chain commits for it.
        self._drain_lock = threading.Lock()
        # All guarded by _drain_lock. Where limited drains are in their round over
        # the pending rows (the last row tried, and the newest row of the round);
        # and the leaves the WAL could not take.
        self._drain_after_id = 0
        self._drain_upto_id = 0
        self._unsaved_leaves: dict[int, NovaSealLeaf] = {}
        self._drainer_guard = threading.Lock()
        self._drainer: WalDrainer | None = None

    # -----------------------------------------------------------------------
    # put_capsule() — 5-step protocol
    # -----------------------------------------------------------------------

    def put_capsule(
        self,
        tenant: str,
        run_id: str,
        content_bytes: bytes,
        asserted_sha256: str | None = None,
        stats: dict[str, Any] | None = None,
        otel_context: Any | None = None,
        compression_dict_id: str | None = None,
    ) -> CapsuleReceipt:
        """Store *content_bytes* as a WORM-locked, NovaSeal-signed capsule.

        Args:
            tenant:             Tenant identifier.
            run_id:             Run identifier (per-run chain sharding, FR-05).
            content_bytes:      Raw capsule payload bytes (opaque — not parsed).
            asserted_sha256:    Caller-supplied SHA-256 hex.  If provided, must
                                match computed SHA-256 (FR-14).  If omitted,
                                computed value is used.  When *compression_dict_id*
                                is set, the assertion is checked against the
                                **uncompressed** bytes before compression.
            stats:              Optional stats dict forwarded to the chain commit.
            otel_context:       OpenTelemetry context for trace propagation
                                (FR-O02).
            compression_dict_id: If not None, compress *content_bytes* using the
                                 named zstd dictionary from the registry supplied
                                 at construction time.  The SHA-256 stored in the
                                 chain is of the **compressed** bytes so that the
                                 store remains content-agnostic (cap-005).
                                 Requires a ``ZstdDictRegistry`` to have been
                                 passed to the constructor.

        Returns:
            ``CapsuleReceipt`` with status ``OK`` or ``PENDING_SIGNATURE``.

        Raises:
            CapsuleHashMismatch: if *asserted_sha256* does not match computed
                                 (FR-14), raised BEFORE any network call.
            CompressionDictNotFound: if *compression_dict_id* is set but not
                                     present in the registry, or no registry was
                                     provided.
            ValueError: if *tenant* or *run_id* is empty, ``.``/``..``, or
                        contains ``/``, ``\\`` or a control character (each is
                        one object-key segment), raised before any upload.
            WormPolicyViolation: if the retention lock of the capsule or of its
                                 seal could not be confirmed, whether it was
                                 uploaded by this call or already stored.
                                 Nothing is committed and no receipt is returned.
        """
        span = _otel_start_span("put_capsule", otel_context)
        try:
            return self._put_capsule_inner(
                tenant, run_id, content_bytes, asserted_sha256, stats, compression_dict_id
            )
        finally:
            _otel_end_span(span)

    def _put_capsule_inner(
        self,
        tenant: str,
        run_id: str,
        content_bytes: bytes,
        asserted_sha256: str | None,
        stats: dict[str, Any] | None,
        compression_dict_id: str | None = None,
    ) -> CapsuleReceipt:
        # Both identifiers become object-key segments (data key, chain log).
        # Refuse a bad one before any upload: checked only at step 5, a bad
        # run_id would leave an uploaded, signed capsule with no chain commit.
        validate_key_component("tenant", tenant)
        validate_key_component("run_id", run_id)

        # ----
        # Step 0 (compression): If a compression_dict_id is provided, validate
        # the asserted SHA-256 against the *uncompressed* bytes, then compress
        # so that all subsequent steps (SHA-256 key derivation, PutObject, chain
        # commit) operate on the compressed bytes (cap-005).
        # ----
        if compression_dict_id is not None:
            if self._zstd is None:
                raise CompressionDictNotFound(compression_dict_id)
            # Validate against uncompressed bytes before transforming.
            if asserted_sha256 is not None:
                validate_sha256(content_bytes, asserted_sha256)
            # Compress; further steps use the compressed payload exclusively.
            content_bytes = self._zstd.compress(content_bytes, compression_dict_id)
            # SHA-256 assertion has been checked; reset so step 1 re-computes
            # against compressed bytes without raising a spurious mismatch.
            asserted_sha256 = None

        # ----
        # Step 1: Compute canonical SHA-256 (validate against assertion).
        # Raises CapsuleHashMismatch BEFORE any network call (FR-14).
        # ----
        if asserted_sha256 is not None:
            sha256 = validate_sha256(content_bytes, asserted_sha256)
        else:
            sha256 = compute_sha256(content_bytes)

        data_key = derive_key(tenant, sha256)
        novaseal_key = derive_novaseal_key(tenant, sha256)

        # ----
        # Step 2: PutObject data with WORM policy.
        # Idempotent: skip if already uploaded (FR-08).
        # ----
        if not self._adapter.object_exists(data_key):
            self._require_verified_put(self._adapter.put_object(
                key=data_key,
                data=content_bytes,
                sha256_hex=sha256,
                retention_days=self._retention_days,
            ))
            log.debug("Step 2 complete: data uploaded key=%s", data_key)
        else:
            # Reuse an existing object only if it holds these exact bytes. The
            # key is derived from the digest, but nothing guarantees what sits
            # at it; skipping unchecked committed a pin no read could satisfy
            # and returned an OK receipt for a capsule that was never stored.
            self._check_existing_object(data_key, sha256, len(content_bytes))
            # Nor does existing mean locked: a put whose lock could not be
            # confirmed may have left it behind.
            self._require_confirmed_lock(data_key)
            log.debug("Step 2 skipped (idempotent, digest verified): key=%s", data_key)

        # Checked before signing: a sibling that will not be replaced must be a
        # seal of this capsule, or nothing is committed.
        sibling_exists = self._adapter.object_exists(novaseal_key)
        if sibling_exists:
            self._check_existing_sibling(novaseal_key, sha256)
            self._require_confirmed_lock(novaseal_key)

        # ----
        # Step 3: NovaSeal.sign(sha256) — synchronous.
        # On NovaSealUnavailable → WAL fallback, return PENDING_SIGNATURE.
        # ----
        try:
            leaf = self._novaseal.sign(sha256)
            novaseal_leaf_hash = leaf.leaf_hash
            signed_at = leaf.signed_at

            # Build the NovaSeal sibling JSON
            novaseal_payload = json.dumps({
                "capsule_sha256": sha256,
                "leaf_hash": novaseal_leaf_hash,
                "signed_at": signed_at,
                "dsse_envelope": leaf.dsse_envelope_bytes.decode("utf-8"),
            }, separators=(",", ":")).encode("utf-8")
            novaseal_sha256 = compute_sha256(novaseal_payload)

            log.debug("Step 3 complete: NovaSeal signed leaf_hash=%s", novaseal_leaf_hash)

        except NovaSealUnavailable as exc:
            log.warning("NovaSeal unavailable — falling back to WAL: %s", exc)
            row_id = self._wal.enqueue(
                data_key, sha256, tenant, run_id,
                compression_dict_id=compression_dict_id, stats=stats,
            )
            return CapsuleReceipt(
                capsule_uri=data_key,
                capsule_sha256=sha256,
                status=ReceiptStatus.PENDING_SIGNATURE,
                wal_row_id=row_id,
            )

        # ----
        # Step 4: PutObject NovaSeal sibling JSON (identical WORM policy).
        # Use apply_identical() only if neither object exists.
        # Idempotent: skip if sibling already uploaded (FR-08).
        # ----
        if not sibling_exists:
            # Use apply_identical to enforce identical WORM policy (FR-07).
            # Data may already exist (uploaded in step 2 of a prior run);
            # in that case upload only the sibling. An existing data object was
            # digest-checked in step 2 of this call (or uploaded by it), so it
            # is not hashed a second time here.
            if not self._adapter.object_exists(data_key):
                self._require_verified_put(*self._adapter.apply_identical(
                    key_a=data_key,
                    data_a=content_bytes,
                    sha256_a=sha256,
                    key_b=novaseal_key,
                    data_b=novaseal_payload,
                    sha256_b=novaseal_sha256,
                    retention_days=self._retention_days,
                ))
            else:
                self._require_verified_put(self._adapter.put_object(
                    key=novaseal_key,
                    data=novaseal_payload,
                    sha256_hex=novaseal_sha256,
                    retention_days=self._retention_days,
                    content_type="application/json",
                ))
            log.debug("Step 4 complete: NovaSeal sibling uploaded key=%s", novaseal_key)
        else:
            log.debug("Step 4 skipped (idempotent): key=%s", novaseal_key)

        # ----
        # Step 5: Append chain commit — capsule becomes visible (FR-06).
        # ----
        commit = self._chain.append(
            tenant=tenant,
            run_id=run_id,
            capsule_uri=data_key,
            capsule_sha256=sha256,
            novaseal_leaf_hash=novaseal_leaf_hash,
            signed_at=signed_at,
            stats=stats or {},
            compression_dict_id=compression_dict_id,
        )
        log.debug("Step 5 complete: chain commit version=%d", commit.version)

        # Periodic checkpoint (fire-and-forget; errors are logged, not raised)
        try:
            self._compactor.maybe_checkpoint(tenant, run_id, last_version=commit.version)
        except Exception as exc:
            log.warning("Checkpoint failed (non-fatal): %s", exc)

        return CapsuleReceipt(
            capsule_uri=data_key,
            capsule_sha256=sha256,
            version=commit.version,
            status=ReceiptStatus.OK,
            novaseal_leaf_hash=novaseal_leaf_hash,
            wal_row_id=None,
        )

    def _require_confirmed_lock(self, key: str) -> None:
        """Raise ``WormPolicyViolation`` if the lock on the stored *key* is not confirmed.

        ``None`` from the adapter, which does not report locks, passes.
        """
        if self._adapter.confirm_lock(key, self._retention_days) is False:
            raise self._lock_refusal(
                key,
                f"{key} is already stored, but a retention lock lasting "
                f"{self._retention_days} days from when it was stored could not be "
                "confirmed",
            )

    def _require_verified_put(self, *results: WormPutResult) -> None:
        """Raise ``WormPolicyViolation`` for an upload whose lock could not be confirmed.

        Some adapters raise for this themselves; one that reports
        ``lock_verified=False`` instead must not be committed either, unless it marks
        the object ``accepted_unverified``.
        """
        for result in results:
            if result.lock_verified is False and not result.accepted_unverified:
                raise self._lock_refusal(
                    result.key,
                    f"{result.key} was uploaded, but its retention lock could not be "
                    "confirmed",
                )

    def _lock_refusal(self, key: str, reason: str) -> WormPolicyViolation:
        hint = self._adapter.lock_refusal_hint(key)
        return WormPolicyViolation(
            f"{reason}; nothing was committed" + (f". {hint}" if hint else "")
        )

    def _check_existing_sibling(self, key: str, capsule_sha256: str) -> None:
        """Raise ``CapsuleIntegrityError`` unless *key* holds a seal of this capsule.

        Checks that it is a JSON object naming *capsule_sha256* with the fields
        the store writes. The DSSE signature is not verified here (``nova verify``).
        """
        try:
            seal = json.loads(self._adapter.get_object(key))
        except ValueError:
            seal = None
        if not (
            isinstance(seal, dict)
            and seal.get("capsule_sha256") == capsule_sha256
            and all(isinstance(seal.get(f), str) for f in _SIBLING_FIELDS)
        ):
            raise CapsuleIntegrityError(key, capsule_sha256, "<not a seal of this capsule>")

    def _check_existing_object(self, key: str, expected_sha256: str, expected_size: int) -> None:
        """Raise ``CapsuleIntegrityError`` unless *key* holds exactly the expected bytes.

        Streams the object through SHA-256 (``WormAdapter.iter_object_chunks``),
        so memory stays bounded where the adapter streams. The size is checked
        as the chunks arrive: the hash stops as soon as the object is longer
        than the bytes being stored, and a shorter object fails without a
        digest comparison.

        *expected_sha256* is a canonical digest (:func:`compute_sha256`, which
        hashes a length header before the payload), so the stream is hashed the
        same way: header for *expected_size* first, then the object's bytes. An
        object of any other length fails the size check, so the header cannot
        make a wrong-length object match.
        """
        digest = hashlib.sha256(canonical_header(expected_size))
        size = 0
        for chunk in self._adapter.iter_object_chunks(key):
            size += len(chunk)
            if size > expected_size:
                raise CapsuleIntegrityError(
                    key, expected_sha256, f"<object larger than {expected_size} bytes>"
                )
            digest.update(chunk)
        observed = digest.hexdigest()
        if size != expected_size or observed != expected_sha256:
            raise CapsuleIntegrityError(key, expected_sha256, observed)

    # -----------------------------------------------------------------------
    # get_capsule() — read path with SHA-256 pin verification
    # -----------------------------------------------------------------------

    def get_capsule(
        self,
        tenant: str,
        run_id: str,
        capsule_uri: str,
        verify_chain: bool = True,
    ) -> bytes:
        """Fetch capsule bytes and verify SHA-256 against the manifest chain pin.

        What is verified:
          - The manifest chain for (tenant, run_id) contains a 'put' commit for
            capsule_uri with a trusted capsule_sha256 pin written at seal time.
          - SHA-256(fetched bytes) == chain pin.
          - By default (``verify_chain=True``): the full ``prev_commit_hash``
            chain is walked and every link is verified (OQ-027).  A corrupted
            chain, or one missing a commit before its newest, raises
            ``ChainIntegrityError``.  Removing the newest commit(s) is NOT
            detected: nothing in the chain records its head.  Commits are not
            signed, so a rewrite of the commit files that recomputes the links
            is not detected either.  This makes the read O(N) in the number of
            commits.

        What is NOT verified here:
          - NovaSeal cryptographic signature (use nova verify for that).
          - WORM retention policy (enforced at write time by the backend adapter).

        Args:
            tenant:       Tenant identifier.
            run_id:       Run identifier.
            capsule_uri:  URI of the specific capsule object to fetch.
            verify_chain: When True (the default), walk the entire
                          ``prev_commit_hash`` chain and raise
                          ``ChainIntegrityError`` if any link is broken (OQ-027).
                          Pass ``verify_chain=False`` only in performance-critical
                          paths where chain integrity has already been established
                          (e.g., bulk rebuild scans that verify the chain once
                          before iterating over individual capsules).

        Raises:
            KeyError: if capsule_uri has no committed 'put' entry in the chain.
            CapsuleIntegrityError: if fetched bytes SHA-256 != chain pin.
            ChainIntegrityError: if the ``prev_commit_hash`` chain is broken
                                 (raised by default; suppress with
                                 ``verify_chain=False``).
        """
        # read_chain() enforces version-contiguity and hash-chain linkage when
        # verify_integrity=True.  verify_chain defaults to True (OQ-027) so every
        # normal read walks the full prev_commit_hash chain.  Pass verify_chain=False
        # only for performance-critical bulk paths that have already verified the chain.
        commits = self._chain.read_chain(tenant, run_id, verify_integrity=verify_chain)
        expected_sha256: str | None = None
        commit_dict_id: str | None = None
        for commit in commits:
            if commit.capsule_uri == capsule_uri and commit.operation == "put":
                expected_sha256 = commit.capsule_sha256
                commit_dict_id = commit.compression_dict_id
                break
        if expected_sha256 is None:
            raise KeyError(
                f"Capsule '{capsule_uri}' not found in chain for "
                f"tenant={tenant!r} run_id={run_id!r}"
            )

        data = self._adapter.get_object(capsule_uri)
        observed = compute_sha256(data)
        if observed != expected_sha256:
            raise CapsuleIntegrityError(capsule_uri, expected_sha256, observed)

        # Decompress if the chain commit recorded a compression dictionary.
        if commit_dict_id is not None:
            if self._zstd is None:
                raise CompressionDictNotFound(commit_dict_id)
            data = self._zstd.decompress(data, commit_dict_id)

        return data

    def verify_capsule_chain(self, tenant: str, run_id: str, capsule_uri: str) -> bytes:
        """Fetch capsule bytes with full hash-chain verification (convenience wrapper).

        Equivalent to ``get_capsule(tenant, run_id, capsule_uri, verify_chain=True)``.
        Walks the entire ``prev_commit_hash`` chain for (tenant, run_id) before
        returning the capsule bytes.

        Note: As of G-A6, ``get_capsule()`` defaults to ``verify_chain=True``, so
        this method is now equivalent to a plain ``get_capsule()`` call.  It is
        retained for backward compatibility and to serve as a self-documenting
        alias that makes the caller's intent explicit.

        Args:
            tenant:      Tenant identifier.
            run_id:      Run identifier.
            capsule_uri: URI of the capsule object to fetch.

        Returns:
            Capsule bytes (same as ``get_capsule()``).

        Raises:
            KeyError: if capsule_uri has no committed 'put' entry in the chain.
            CapsuleIntegrityError: if fetched bytes SHA-256 != chain pin.
            ChainIntegrityError: if the ``prev_commit_hash`` chain is broken.
        """
        return self.get_capsule(tenant, run_id, capsule_uri, verify_chain=True)

    # -----------------------------------------------------------------------
    # list_capsules() — only committed (chain-visible) capsules
    # -----------------------------------------------------------------------

    def list_capsules(self, tenant: str, run_id: str) -> list[str]:
        """Return URIs of all committed capsules for (tenant, run_id).

        Only capsules with a chain commit are returned — partially-uploaded
        capsules (killed between steps 2-4) are invisible (FR-06).
        """
        commits = self._chain.read_chain(tenant, run_id)
        return [c.capsule_uri for c in commits if c.operation == "put"]

    # -----------------------------------------------------------------------
    # drain_wal() — idempotent WAL drainer
    # -----------------------------------------------------------------------

    def drain_wal(self, limit: int | None = None) -> int:
        """Attempt to drain pending WAL entries.

        For each undrained entry, re-attempts NovaSeal signing and chain commit.
        Entries that fail are left undrained for the next drain cycle. A failure
        of NovaSeal, the store, the network or the WAL itself is not counted
        against the entry. Any other failure, such as a missing or altered
        object, is counted, and after ``max_wal_attempts`` the entry is
        dead-lettered (see :meth:`requeue_dead_lettered`). Drains on one store
        never overlap: a second caller waits for the first. The pass ends early
        if a write to the WAL fails.

        Args:
            limit: Try at most this many entries (``None``: all pending, oldest
                   first). Drains with a limit work in rounds over the entries
                   waiting when the round began, then start again at the oldest,
                   so entries that keep failing cannot hold back the others.

        Returns:
            Number of entries successfully drained.

        Raises:
            ValueError: if *limit* is not ``None`` and below 1.
        """
        return self._drain_wal_batch(limit).drained

    def _drain_wal_batch(
        self,
        limit: int | None,
        *,
        stop_on_unavailable: bool = False,
        should_stop: Callable[[], bool] | None = None,
    ) -> DrainResult:
        """Drain up to *limit* rows; report how many were tried and drained.

        *stop_on_unavailable* ends the pass at the first ``NovaSealUnavailable``,
        or after ``NO_ANSWERS_TO_STOP`` rows in a row for which the store gave no
        answer (the background drainer's choice: the remaining rows would fail
        the same way). A failed WAL write always ends the pass: nothing done
        after it could be recorded. *should_stop* is checked before each row so a
        stop is prompt.
        """
        if limit is not None and limit < 1:
            raise ValueError(f"limit must be >= 1 or None, got {limit!r}")
        attempted = 0
        drained = 0
        no_answers = 0
        with self._drain_lock:
            for upto_id, row_id, entry in self._next_rows(limit):
                if should_stop is not None and should_stop():
                    break
                attempted += 1
                outcome = self._drain_one(row_id, entry)
                if outcome == "wal_failed":
                    break
                # NovaSeal being down is not about this row: try it again first.
                if limit is not None and outcome != "unavailable":
                    self._drain_after_id, self._drain_upto_id = row_id, upto_id
                if outcome == "drained":
                    drained += 1
                no_answers = no_answers + 1 if outcome == "no_answer" else 0
                if stop_on_unavailable and (
                    outcome == "unavailable" or no_answers >= NO_ANSWERS_TO_STOP
                ):
                    break
        return DrainResult(attempted=attempted, drained=drained)

    def _next_rows(self, limit: int | None) -> list[tuple[int, int, WalEntry]]:
        """The rows of one pass, as ``(last row id of their round, row_id, entry)``.

        A limited pass takes what is left of the running round and fills up from
        the next one. A round ends at the newest row there was when it began, so
        rows that arrive later cannot keep it from ending and starting over.
        """
        if limit is None:
            return [(0, row_id, entry) for row_id, entry in self._wal.pending_entries()]
        rows = []
        if self._drain_upto_id:
            rows = [
                (self._drain_upto_id, row_id, entry)
                for row_id, entry in self._wal.pending_entries(
                    limit=limit, after_id=self._drain_after_id, upto_id=self._drain_upto_id
                )
            ]
        if len(rows) < limit:
            newest = self._wal.newest_pending_id()
            taken = {row_id for _, row_id, _ in rows}
            fresh = [
                (newest, row_id, entry)
                for row_id, entry in self._wal.pending_entries(limit=limit, upto_id=newest)
                if row_id not in taken
            ]
            rows += fresh[: limit - len(rows)]
        return rows

    def _drain_one(self, row_id: int, entry: WalEntry) -> _DrainOutcome:
        """Sign and commit one WAL row.

        Returns ``"drained"``; ``"unavailable"`` when NovaSeal is still down;
        ``"no_answer"`` or ``"store_error"`` when the store, the network or the
        WAL failed (in these three the row stays pending, its attempt counter
        untouched); ``"wal_failed"`` when the WAL could not be written; or
        ``"failed"`` on any other error (counted, and the row is dead-lettered
        once it reaches ``max_wal_attempts``).
        """
        try:
            # A requeued or once-signed row may be listed already: the capsule was
            # stored again, or an earlier attempt committed it and could not say so.
            listed = (entry.requeued or entry.signed_leaf) and self._chain.has_put(
                entry.tenant, entry.run_id, entry.capsule_uri
            )
            # The object was uploaded by an earlier call, so its lock is asked for
            # before it is downloaded: an unlocked capsule is not fetched each pass.
            # A missing one is left to the download, which counts against the row.
            asked = not listed and self._adapter.object_exists(entry.capsule_uri)
            if asked:
                self._require_confirmed_lock(entry.capsule_uri)
            # The row may be old: committing over a lost or damaged object would
            # list a capsule that no read can return. Checked before signing so
            # nothing enters the Merkle log for it.
            observed = compute_sha256(self._adapter.get_object(entry.capsule_uri))
            if observed != entry.capsule_sha256:
                raise CapsuleIntegrityError(entry.capsule_uri, entry.capsule_sha256, observed)
            novaseal_key = derive_novaseal_key(entry.tenant, entry.capsule_sha256)
            sibling_exists = self._adapter.object_exists(novaseal_key)
            if sibling_exists:
                self._check_existing_sibling(novaseal_key, entry.capsule_sha256)
            if listed:
                self._wal.mark_drained(row_id)
                return "drained"
            if not asked:  # still before signing
                self._require_confirmed_lock(entry.capsule_uri)
            if sibling_exists:
                self._require_confirmed_lock(novaseal_key)
            leaf = self._leaf_for(row_id, entry)
            novaseal_payload = json.dumps({
                "capsule_sha256": entry.capsule_sha256,
                "leaf_hash": leaf.leaf_hash,
                "signed_at": leaf.signed_at,
                "dsse_envelope": leaf.dsse_envelope_bytes.decode("utf-8"),
            }, separators=(",", ":")).encode("utf-8")
            novaseal_sha256 = compute_sha256(novaseal_payload)
            if not sibling_exists:
                self._require_verified_put(self._adapter.put_object(
                    key=novaseal_key,
                    data=novaseal_payload,
                    sha256_hex=novaseal_sha256,
                    retention_days=self._retention_days,
                    content_type="application/json",
                ))
            self._chain.append(
                tenant=entry.tenant,
                run_id=entry.run_id,
                capsule_uri=entry.capsule_uri,
                capsule_sha256=entry.capsule_sha256,
                novaseal_leaf_hash=leaf.leaf_hash,
                signed_at=leaf.signed_at,
                stats=entry.stats,
                compression_dict_id=entry.compression_dict_id,
            )
            self._wal.mark_drained(row_id)
        except NovaSealUnavailable:
            # Transient: leave the row pending, retry on the next drain.
            log.debug("WAL drain: NovaSeal still unavailable for row_id=%d", row_id)
            return "unavailable"
        except sqlite3.Error as exc:
            return self._wal_failed(row_id, exc)
        except Exception as exc:
            if failure_is_not_the_rows(exc):
                # An outage of any length must not use up the row's attempts.
                log.warning(
                    "WAL drain: row_id=%d stays pending, the store or WAL failed: %s: %s",
                    row_id, type(exc).__name__, store_failure_text(exc),
                )
                return "no_answer" if store_gave_no_answer(exc) else "store_error"
            # The row's own failure. Count the attempt and dead-letter the row
            # once it exceeds the bound, so a poison entry can't be retried
            # forever on every drain cycle. (Enterprise-hardening 3.4.)
            try:
                attempts = self._wal.record_failure(row_id)
                if attempts >= self._max_wal_attempts:
                    self._wal.mark_poisoned(row_id)
            except sqlite3.Error as wal_exc:
                return self._wal_failed(row_id, wal_exc)
            if attempts >= self._max_wal_attempts:
                log.error(
                    "WAL drain: row_id=%d dead-lettered after %d attempts: %s",
                    row_id, attempts, exc,
                )
            else:
                log.error(
                    "WAL drain: error for row_id=%d (attempt %d/%d): %s",
                    row_id, attempts, self._max_wal_attempts, exc,
                )
            return "failed"
        return "drained"

    def _wal_failed(self, row_id: int, exc: sqlite3.Error) -> _DrainOutcome:
        log.error(
            "WAL drain: cannot write the WAL at row_id=%d, stopping this pass: %s", row_id, exc
        )
        return "wal_failed"

    def _leaf_for(self, row_id: int, entry: WalEntry) -> NovaSealLeaf:
        """The row's NovaSeal leaf: an earlier one, or a new one, saved before use.

        Saving comes before the upload and the commit, so a WAL that cannot be
        written stops the row here, and later attempts use the same leaf. A leaf
        made under another signing key, or that the Merkle log no longer holds,
        is dropped and the row signed again.
        """
        # One in memory is newer than the saved one: the WAL did not take it.
        leaf = self._unsaved_leaves.get(row_id)
        saved = False
        if leaf is None and entry.signed_leaf is not None:
            leaf, saved = _leaf_from_record(entry.signed_leaf), True
        is_current = getattr(self._novaseal, "is_current", None)
        if leaf is not None and is_current is not None and not is_current(leaf):
            self._unsaved_leaves.pop(row_id, None)
            leaf, saved = None, False
        if leaf is not None and saved:
            return leaf
        if leaf is None:
            leaf = self._novaseal.sign(entry.capsule_sha256)
        record = {
            **(leaf.log_ref or {}),
            "leaf_hash": leaf.leaf_hash,
            "signed_at": leaf.signed_at,
            "dsse_envelope": leaf.dsse_envelope_bytes.decode("utf-8"),
        }
        self._unsaved_leaves[row_id] = leaf
        self._wal.save_signed_leaf(row_id, record)
        del self._unsaved_leaves[row_id]
        return leaf

    # -----------------------------------------------------------------------
    # Opt-in background drainer and WAL backlog (experimental)
    # -----------------------------------------------------------------------

    def start_wal_drainer(
        self,
        interval_s: float = DEFAULT_INTERVAL_S,
        max_per_tick: int = DEFAULT_MAX_PER_TICK,
        max_backoff_s: float = DEFAULT_MAX_BACKOFF_S,
        *,
        rng: random.Random | None = None,
    ) -> WalDrainer:
        """Start draining the WAL periodically on a daemon thread (experimental).

        Never called automatically: whoever constructs the store decides to run
        it. The first tick runs at once, so rows left pending by an earlier
        process get one bounded attempt without the constructor waiting on
        NovaSeal. Each tick tries at most *max_per_tick* rows and stops at the
        first ``NovaSealUnavailable``; after a tick that drained nothing it had
        tried, the wait grows exponentially with jitter up to *max_backoff_s*,
        and a tick that drains a row resets it to *interval_s*.

        Returns:
            The running :class:`WalDrainer` (its ``stop(timeout)`` works too).

        Raises:
            WalDrainerAlreadyRunning: if a drainer started here is still running.
                Stop it with :meth:`stop_wal_drainer` first.
            ValueError: on an out-of-range argument.
        """
        with self._drainer_guard:
            if self._drainer is not None and self._drainer.running:
                raise WalDrainerAlreadyRunning()
            drainer = WalDrainer(
                self._drainer_tick,
                interval_s=interval_s,
                max_per_tick=max_per_tick,
                max_backoff_s=max_backoff_s,
                rng=rng,
            )
            drainer.start()
            self._drainer = drainer
            return drainer

    def stop_wal_drainer(self, timeout: float = DEFAULT_STOP_TIMEOUT_S) -> bool:
        """Stop the drainer started by :meth:`start_wal_drainer`, if any.

        Wakes it at once; a tick in progress finishes the row it is on first.

        Returns:
            True when no drainer is running any more (including when none was
            started); False if the tick in progress outlived *timeout*. A later
            call can wait again.
        """
        with self._drainer_guard:
            drainer = self._drainer
            if drainer is None:
                return True
            stopped = drainer.stop(timeout)
            if stopped:
                self._drainer = None
            return stopped

    def _drainer_tick(self, limit: int, should_stop: Callable[[], bool]) -> DrainResult:
        return self._drain_wal_batch(
            limit, stop_on_unavailable=True, should_stop=should_stop
        )

    def pending_signature_count(self) -> int:
        """Capsules uploaded but still waiting in the WAL for a NovaSeal signature.

        One indexed ``COUNT(*)`` on the WAL. Dead-lettered rows are not counted
        here: see :meth:`dead_lettered_count`.
        """
        return self._wal.pending_count()

    def dead_lettered_count(self) -> int:
        """Capsules uploaded but never committed, because their WAL row was dead-lettered."""
        return self._wal.poisoned_count()

    def dead_lettered_entries(self) -> list[tuple[int, WalEntry]]:
        """The dead-lettered rows as ``(row_id, WalEntry)`` tuples, oldest first."""
        return self._wal.poisoned_entries()

    def requeue_dead_lettered(self, row_id: int | None = None) -> int:
        """Make dead-lettered rows pending again, so the next drain retries them.

        Repair the cause first (restore the object, the chain or the key): a row
        that still fails is dead-lettered again after ``max_wal_attempts``.

        Args:
            row_id: Requeue only this row (``None``: every dead-lettered row).

        Returns:
            Number of rows requeued.
        """
        return self._wal.requeue_poisoned(row_id)

    def oldest_pending_age_s(self) -> float | None:
        """Age in seconds of the oldest capsule waiting for a signature, or None."""
        uploaded_at = self._wal.oldest_pending_uploaded_at()
        return None if uploaded_at is None else age_seconds(uploaded_at)


def _leaf_from_record(record: dict[str, str]) -> NovaSealLeaf:
    """A leaf as :meth:`ObjectCapsuleStore._leaf_for` saved it in the WAL."""
    log_ref = {k: record[k] for k in LOG_REF_KEYS if k in record}
    return NovaSealLeaf(
        leaf_hash=record["leaf_hash"],
        signed_at=record["signed_at"],
        dsse_envelope_bytes=record["dsse_envelope"].encode("utf-8"),
        log_ref=log_ref if len(log_ref) == len(LOG_REF_KEYS) else None,
    )


# ---------------------------------------------------------------------------
# OTel helpers (no-op if opentelemetry not installed)
# ---------------------------------------------------------------------------

def _otel_start_span(name: str, context: Any | None) -> Any:
    try:
        from opentelemetry import trace

        tracer = trace.get_tracer("novafabric.object_capsule_store")
        if context is not None:
            return tracer.start_span(name, context=context)
        return tracer.start_span(name)
    except ImportError:
        return None


def _otel_end_span(span: Any) -> None:
    if span is not None:
        try:
            span.end()
        except Exception:
            pass
