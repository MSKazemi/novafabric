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
"""Rebuild, reconcile, and verify operations for the Object Capsule Store.

FR-04: rebuild_metadata_db() — scan chain log and rebuild metadata DB.
FR-09: reconcile_orphans()   — find data objects without chain commits.
FR-16: verify_capsule()      — off-path integrity check.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator

from novafabric._sqlite_util import refuse_database_in_sealed_capsule
from novafabric.object_capsule_store._failure import (
    NO_ANSWERS_TO_STOP,
    store_failure_text,
    store_gave_no_answer,
    store_is_failing,
)
from novafabric.object_capsule_store.cas import compute_sha256
from novafabric.object_capsule_store.checkpoint import CheckpointCompactor, MissingCommit
from novafabric.object_capsule_store.exceptions import ChainIntegrityError
from novafabric.object_capsule_store.manifest_chain import ManifestChainWriter
from novafabric.object_capsule_store.models import (
    IntegrityResult,
    OrphanReport,
    RebuildReport,
)
from novafabric.object_capsule_store.worm.base import WormAdapter

log = logging.getLogger(__name__)


class RebuildListingError(Exception):
    """The store that holds the chain log could not be listed."""


class RebuildSourceError(Exception):
    """The adapter cannot be the source of a disaster-recovery rebuild.

    The ``local`` backend is :class:`~novafabric.object_capsule_store.backend_router.
    InMemoryWormAdapter`: a dict that starts empty in every process. A rebuild from it
    always finds 0 capsules, and reporting that as "done" is a false success on the
    path an operator runs after losing the metadata DB.
    """


def require_durable_source(adapter: WormAdapter) -> None:
    """Refuse to rebuild from the in-memory test adapter (also behind a wrapper)."""
    from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter

    candidates = [adapter, getattr(adapter, "_inner", None), getattr(adapter, "inner", None)]
    if any(isinstance(c, InMemoryWormAdapter) for c in candidates):
        raise RebuildSourceError(
            "the 'local' backend is an in-memory test adapter that is empty in a new "
            "process, so a rebuild from it can only find 0 capsules. Rebuild from the "
            "WORM store that holds the chain log: --backend s3|minio|ceph_rgw|"
            "azure_blob|gcs (configured through that backend's environment)."
        )


# ---------------------------------------------------------------------------
# rebuild_metadata_db (FR-04)
# ---------------------------------------------------------------------------


def _prefix_components(prefix: str) -> tuple[str, ...]:
    """Split a ``tenant`` / ``tenant/run_id`` scope into its key components.

    Surrounding slashes are ignored (``"org/"`` is tenant ``org``); an empty
    prefix yields ``()``, which every key matches.
    """
    stripped = prefix.strip("/")
    return tuple(stripped.split("/")) if stripped else ()


def _listed(adapter: WormAdapter, prefix: str) -> Iterator[str]:
    """The keys under *prefix*; any failure of the store is a RebuildListingError."""
    try:
        yield from adapter.iter_objects(prefix)
    except Exception as exc:  # network, credentials, no such bucket: SDK-specific types
        raise RebuildListingError(
            f"cannot list the chain log: {store_failure_text(exc)}"
        ) from exc


def rebuild_metadata_db(
    adapter: WormAdapter,
    prefix: str,
    target_db: str = ":memory:",
) -> RebuildReport:
    """Scan ``_capsule_log/<prefix>`` and rebuild metadata from chain alone.

    This is the disaster-recovery path: if the metadata database is lost,
    the chain log is the source of truth.

    Args:
        adapter:   WormAdapter for reading chain-log objects.
        prefix:    Tenant (or ``tenant/run_id``) to scan, matched on whole key
                   components: ``acme`` selects tenant ``acme`` only, never
                   ``acme-eu``; ``acme/run-1`` never selects ``acme/run-10``.
                   Empty selects every tenant.
        target_db: Path to target SQLite database (default: ``:memory:``).

    Returns:
        ``RebuildReport`` with counts and timing.

    Raises:
        RebuildListingError: the store could not be listed; *target_db* is not touched.
    """
    import sqlite3

    start = time.monotonic()
    warnings: list[str] = []
    capsules_found = 0
    failures = 0

    refuse_database_in_sealed_capsule(target_db)
    # Discover unique (tenant, run_id) pairs by STREAMING the chain-log keys
    # (ADR-0175). `iter_objects` yields page-by-page from the backend paginator,
    # so peak memory is bounded by the number of distinct (tenant, run_id) pairs
    # rather than the total key count — safe for namespaces with millions of
    # capsules (OQ-028). (A checkpoint is no longer a read path: see the replay comment below.)
    log_prefix = f"_capsule_log/{prefix}"
    # The listing is a plain string prefix, so `_capsule_log/acme` also lists
    # tenant `acme-eu`. Keep only keys whose tenant (and run_id, when given)
    # equal the requested components, or a one-tenant rebuild writes another
    # tenant's capsules into its database.
    scope = _prefix_components(prefix)

    pairs: set[tuple[str, str]] = set()
    # A chain written before tenant and run_id had to be single key segments
    # (a "/" in either) sits nested under another pair's prefix: tenant
    # "acme/x" run "r" is listed as acme's run "x" with an extra segment.
    # read_chain reads direct children only, so those commit files are never
    # rebuilt under the key-path guess; count them here so the skip is reported.
    nested: dict[tuple[str, str], int] = {}
    for key in _listed(adapter, log_prefix):
        parts = key.split("/")
        if len(parts) >= 4 and tuple(parts[1 : 1 + len(scope)]) == scope:
            pair = (parts[1], parts[2])
            if len(parts) > 4:
                nested[pair] = nested.get(pair, 0) + 1
                # A commit that is not rebuilt is a capsule missing from the
                # database; a nested checkpoint is only a cache.
                if key.endswith(".json"):
                    failures += 1
            else:
                pairs.add(pair)
    for (tenant, run_id), count in sorted(nested.items()):
        warnings.append(
            f"{tenant}/{run_id}: skipped {count} commit file(s) nested under this "
            "chain's key path (a legacy chain whose tenant or run_id holds '/'); "
            "they were not rebuilt"
        )

    # Opened after the listing: a store that cannot be read leaves no empty database.
    conn = sqlite3.connect(target_db)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS capsules (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            tenant          TEXT NOT NULL,
            run_id          TEXT NOT NULL,
            capsule_uri     TEXT NOT NULL,
            capsule_sha256  TEXT NOT NULL,
            version         INTEGER NOT NULL,
            timestamp_ms    INTEGER NOT NULL,
            novaseal_leaf   TEXT,
            signed_at       TEXT,
            operation       TEXT NOT NULL DEFAULT 'put',
            UNIQUE (tenant, run_id, version)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_capsules_run ON capsules (tenant, run_id)
    """)
    conn.commit()

    # Per-(tenant, run_id): replay from the individual, hash-verified commit files. A
    # checkpoint is NOT trusted: it is not WORM-locked, so a forged one could put a wrong pin
    # into this DB with no warning (review storage-backup-03). Any disagreement between a
    # checkpoint and the verified commits becomes an integrity warning here.
    compactor = CheckpointCompactor(adapter)
    ordered = sorted(pairs)
    unanswered = 0  # runs in a row
    store_lost = False
    for number, (tenant, run_id) in enumerate(ordered):
        try:
            commits, problems = compactor.replay_checked(tenant, run_id)
        except Exception as exc:
            unanswered = unanswered + 1 if store_gave_no_answer(exc) else 0
            if unanswered == NO_ANSWERS_TO_STOP:
                # Not tried again for each run: every call to a store that is gone waits for
                # a timeout. First in the list, which callers cut.
                store_lost = True
                left = len(ordered) - number
                warnings.insert(
                    0,
                    f"the object store failed at {tenant}/{run_id}: {store_failure_text(exc)}; "
                    f"{left + unanswered - 1} run(s) not rebuilt",
                )
                failures += left
                break
            warnings.append(f"Replay error for {tenant}/{run_id}: {store_failure_text(exc)}")
            failures += 1
            continue
        unanswered = 0
        warnings.extend(f"{tenant}/{run_id}: {p}" for p in problems)
        failures += sum(isinstance(p, MissingCommit) for p in problems)

        # (tenant, run_id) above is a guess from the key path, and the chain
        # listing is recursive. A chain written before tenant and run_id were
        # required to be single key segments, with a "/" in either, sits
        # nested under another pair: tenant "acme/x" run "r" is listed as
        # tenant "acme" run "x", and so passes an "acme" scope. Only a commit
        # whose own record names this exact pair is rebuilt; the rest are
        # counted and reported, never attributed to the key-path guess.
        mismatched = [
            c for c in commits if (c.tenant, c.run_id) != (tenant, run_id)
        ]
        if mismatched:
            failures += sum(c.operation == "put" for c in mismatched)
            recorded = sorted({f"{c.tenant!r}/{c.run_id!r}" for c in mismatched})
            warnings.append(
                f"{tenant}/{run_id}: skipped {len(mismatched)} commit(s) whose record "
                f"names tenant/run {', '.join(recorded)}, not the key path's "
                f"{tenant!r}/{run_id!r}; they were not rebuilt"
            )
        for commit in commits:
            if commit.operation != "put":
                continue
            if (commit.tenant, commit.run_id) != (tenant, run_id):
                continue
            try:
                # One row per commit: identical bytes give several runs one capsule_uri.
                # Not INSERT OR REPLACE, which would drop another run's row without a word
                # from a database made while capsule_uri was unique.
                conn.execute(
                    "DELETE FROM capsules WHERE tenant = ? AND run_id = ? AND version = ?",
                    (commit.tenant, commit.run_id, commit.version),
                )
                conn.execute(
                    """
                    INSERT INTO capsules
                    (tenant, run_id, capsule_uri, capsule_sha256, version,
                     timestamp_ms, novaseal_leaf, signed_at, operation)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        commit.tenant, commit.run_id, commit.capsule_uri,
                        commit.capsule_sha256, commit.version, commit.timestamp_ms,
                        commit.novaseal_leaf_hash, commit.signed_at, commit.operation,
                    ),
                )
                capsules_found += 1
            except Exception as exc:
                hint = ""
                if "capsules.capsule_uri" in str(exc):
                    hint = (
                        " (an earlier version made this database and keeps one row per "
                        "capsule_uri: rebuild into a new file)"
                    )
                warnings.append(
                    f"DB insert error for {tenant}/{run_id} {commit.capsule_uri}: {exc}{hint}"
                )
                failures += 1

    conn.commit()
    conn.close()

    elapsed = time.monotonic() - start
    log.info(
        "rebuild_metadata_db complete: prefix=%s capsules=%d time=%.2fs warnings=%d",
        prefix, capsules_found, elapsed, len(warnings),
    )
    return RebuildReport(
        capsules_found=capsules_found,
        time_to_replay_seconds=elapsed,
        integrity_warnings=warnings,
        failures=failures,
        store_lost=store_lost,
    )


# ---------------------------------------------------------------------------
# reconcile_orphans (FR-09)
# ---------------------------------------------------------------------------

def reconcile_orphans(
    adapter: WormAdapter,
    tenant: str,
    dry_run: bool = True,
) -> OrphanReport:
    """Scan for data objects without a chain commit (orphans).

    An "orphan" is a data object at ``capsules/<tenant>/...`` that has no
    corresponding chain commit in ``_capsule_log/<tenant>/...``.

    If ``dry_run=False`` and the retention has expired (not possible to
    determine without backend metadata — assumed always non-expired here for
    safety), appends a chain-level tombstone.  NEVER hard-deletes WORM objects.

    If any chain under the tenant cannot be read, the capsules it commits are
    indistinguishable from orphans, so no tombstone is written at all and
    ``errors`` says why; ``orphans_found`` then counts candidates, not proven
    orphans. The same holds for a chain whose commits name a tenant/run other
    than the key path they are listed under (a legacy chain with a ``/`` in its
    tenant or run id): those commits are never attributed to the key-path guess.

    Args:
        adapter:  WormAdapter for reading.
        tenant:   Tenant to scan.
        dry_run:  If True (default), report only; do not write tombstones.

    Returns:
        ``OrphanReport``.
    """
    report = OrphanReport(dry_run=dry_run)
    chain_writer = ManifestChainWriter(adapter)

    # Collect all committed capsule URIs for this tenant
    all_chain_keys = adapter.list_objects(f"_capsule_log/{tenant}/")
    committed_uris: set[str] = set()
    pairs: set[tuple[str, str]] = set()
    # A chain written before tenant and run_id had to be single key segments
    # (a "/" in either) sits nested under another pair's prefix: tenant
    # "acme/x" run "r" is listed as acme's run "x" with an extra segment.
    # read_chain reads direct children only, so those commit files would just
    # vanish here; count them so they are reported (and block tombstones).
    nested: dict[tuple[str, str], int] = {}
    for key in all_chain_keys:
        parts = key.split("/")
        if len(parts) >= 4:
            pair = (parts[1], parts[2])
            if len(parts) > 4:
                nested[pair] = nested.get(pair, 0) + 1
            else:
                pairs.add(pair)
    for (t, run_id), count in sorted(nested.items()):
        report.errors.append(
            f"Chain identity mismatch {t}/{run_id}: {count} commit file(s) nested under "
            "this key path (a legacy chain whose tenant or run_id holds '/'); their "
            "capsules were not counted as committed"
        )

    for t, run_id in sorted(pairs):
        try:
            commits = chain_writer.read_chain(t, run_id)
        except ChainIntegrityError as exc:
            # read_chain refuses a chain holding a commit whose record names
            # another tenant/run. Re-read it unverified only to tell that case
            # apart (reported below as an identity mismatch, one error per
            # chain); either way the chain commits nothing and blocks tombstones.
            try:
                unverified = chain_writer.read_chain(t, run_id, verify_integrity=False)
            except Exception:
                unverified = []
            if not any((c.tenant, c.run_id) != (t, run_id) for c in unverified):
                report.errors.append(f"Chain read error {t}/{run_id}: {exc}")
                continue
            commits = [c for c in unverified if (c.tenant, c.run_id) != (t, run_id)]
        except Exception as exc:
            report.errors.append(f"Chain read error {t}/{run_id}: {exc}")
            continue
        # (t, run_id) is a guess from the key path, and the chain listing is
        # recursive: a chain whose tenant or run_id holds a "/" (tenant
        # "acme/x" run "r") is listed as tenant "acme" run "x". Only a commit
        # whose own record names this exact pair counts as committing its URI.
        # The rest are reported as errors, which also stops tombstone writes:
        # who commits those capsules is unknown, so the orphan set is unreliable.
        mismatched = [c for c in commits if (c.tenant, c.run_id) != (t, run_id)]
        for c in commits:
            if (c.tenant, c.run_id) == (t, run_id):
                committed_uris.add(c.capsule_uri)
        if mismatched:
            recorded = sorted({f"{c.tenant!r}/{c.run_id!r}" for c in mismatched})
            report.errors.append(
                f"Chain identity mismatch {t}/{run_id}: {len(mismatched)} commit(s) "
                f"whose record names tenant/run {', '.join(recorded)}, not the key "
                f"path's {t!r}/{run_id!r}; their capsules were not counted as committed"
            )

    # List all data objects under capsules/<tenant>/
    data_keys = adapter.list_objects(f"capsules/{tenant}/")
    data_keys = [k for k in data_keys if k.endswith("/data.zst")]

    # A chain that could not be read, or whose commits name another tenant/run,
    # contributes no committed URIs, so every capsule it commits would look like
    # an orphan here. Counting them is a report; tombstoning them would mark
    # committed capsules as orphaned. With any such chain the orphan set is
    # unreliable: report, never write.
    chains_unreadable = bool(report.errors)
    if chains_unreadable and not dry_run:
        report.errors.append(
            "No tombstones written: a chain above could not be read or names another "
            "tenant/run, so capsules it commits would be wrongly classed as orphans. "
            "Fix the chain and re-run."
        )

    report.scanned = len(data_keys)
    for key in data_keys:
        if key not in committed_uris:
            report.orphans_found += 1
            log.warning("Orphan found: %s", key)
            if not dry_run and not chains_unreadable:
                # Derive (run_id) is unknown for orphans — use a sentinel run_id
                # Extract sha256 from key: capsules/<tenant>/<sha4>/<sha256>/data.zst
                parts = key.split("/")
                if len(parts) == 5:
                    sha256 = parts[3]
                    try:
                        chain_writer.append_tombstone(
                            tenant=tenant,
                            run_id="_orphan_reconciliation",
                            capsule_uri=key,
                            capsule_sha256=sha256,
                        )
                        report.tombstones_written += 1
                    except Exception as exc:
                        report.errors.append(f"Tombstone error for {key}: {exc}")

    return report


# ---------------------------------------------------------------------------
# verify_capsule (FR-16)
# ---------------------------------------------------------------------------

def verify_capsule(
    adapter: WormAdapter,
    capsule_uri: str,
    expected_sha256: str,
) -> IntegrityResult:
    """Off-path integrity check for a single capsule (FR-16).

    Downloads the capsule data, computes SHA-256, and compares against
    *expected_sha256*.  Does NOT touch the hot write path.

    Args:
        adapter:         WormAdapter for reading.
        capsule_uri:     Canonical CAS key (``capsules/<t>/<sha4>/<sha>/data.zst``).
        expected_sha256: Expected SHA-256 hex.

    Returns:
        ``IntegrityResult(ok=True)`` if healthy; ``ok=False`` with
        ``observed_sha256`` populated if tampered.
    """
    try:
        data = adapter.get_object(capsule_uri)
    except Exception as exc:
        return IntegrityResult(
            capsule_uri=capsule_uri,
            ok=False,
            expected_sha256=expected_sha256,
            error=f"Failed to download: {store_failure_text(exc)}",
            no_answer=store_is_failing(exc),
        )

    observed = compute_sha256(data)
    if observed == expected_sha256:
        return IntegrityResult(
            capsule_uri=capsule_uri,
            ok=True,
            expected_sha256=expected_sha256,
            observed_sha256=observed,
        )
    return IntegrityResult(
        capsule_uri=capsule_uri,
        ok=False,
        expected_sha256=expected_sha256,
        observed_sha256=observed,
        error="SHA-256 mismatch — capsule may have been tampered with",
    )
