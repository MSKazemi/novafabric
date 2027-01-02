"""Restore a ``manifest-only`` backup set against a live WORM bucket (ADR-0216 D6).

The set carries no capsule blobs — the bucket is the durability layer. Restore
therefore means: extract the home-side members (registry, redacted config),
then **prove the bucket still matches the signed listing**: every recorded
chain head must verify as an *ancestor* of the live chain (live chains may
have advanced past the backup — that is normal; a tampered or truncated chain
is not), chain integrity must hold end-to-end, and the metadata DB is rebuilt
from the chain (the ADR-0175 disaster-recovery path). An unreachable bucket
is a distinct failure (exit code 2 at the CLI) — a manifest-only set without
its bucket restores nothing.
"""

from __future__ import annotations

import sqlite3
from functools import partial
from pathlib import Path
from typing import Optional

from novafabric._capsule_fs import read_at_most
from novafabric._decode_error import without_document
from novafabric.backup._archive import (
    ManifestLimitError,
    load_manifest_json,
    manifest_limits,
    open_set,
)
from novafabric.backup.coverage import (
    CAPSULE_DIR_ORIGIN,
    HOME_CAPSULE_TREES,
    resolve_origin_root,
)
from novafabric.backup.models import (
    RestoreResult,
    RestoreStepResult,
)
from novafabric.backup.object_store_manifest import (
    OBJECT_STORE_MANIFEST_NAME,
    BackendFingerprint,
    ObjectStoreListing,
    commit_sha256,
)
from novafabric.backup.restore import (
    DEK_DB,
    RestoreError,
    _CarriedHolds,
    _decision_logs_or_refuse,
    _erased_since,
    _extract_members,
    _prepare_home,
    _refusal,
    _reject_member_path_collisions,
    _reject_misplaced_member,
    _reject_non_regular_members,
    _reject_unsafe_member,
    _replay_access_removals,
    _replay_capsule_erasures,
    _replay_destructions,
    _run_migrations,
    _stopped_restore,
    _verify_set,
    _verify_state_dbs,
)
from novafabric.backup.verify import read_manifest
from novafabric.object_capsule_store._failure import (
    NO_ANSWERS_TO_STOP,
    store_failure_text,
    store_is_failing,
)
from novafabric.object_capsule_store.worm.base import WormAdapter

#: The metadata database that a restore rebuilds from the chain, in the restored home.
_REBUILT_DB = "nova-metadata-rebuild.db"


class BucketUnreachableError(RestoreError):
    """The listed object-store bucket cannot be reached — CLI exit code 2."""


def restore_manifest_backup(
    set_path: Path,
    *,
    home: Path,
    adapter: WormAdapter,
    force: bool = False,
    decision_log_path: Optional[Path] = None,
    audit_log_path: Optional[Path] = None,
    sample: int = 0,
) -> RestoreResult:
    """Restore the manifest-only set at *set_path*, verifying against *adapter*.

    Args:
        set_path: The ``manifest-only`` backup archive.
        home: Target NovaFabric home for the home-side members and the
            rebuilt metadata DB.
        adapter: Live WORM adapter for the bucket the listing describes.
        force: As in the local restore — never silently overwrite.
        decision_log_path: Shred decision log override (D4 replay).
        audit_log_path: Audit-log destination override.
        sample: Spot-check this many capsule payload hashes via
            ``verify_capsule`` (0 = off; cost honesty — a full sweep of a
            large bucket is a deliberate operator action, not a default).

    Raises:
        BucketUnreachableError: the bucket has none of the listed objects.
        RestoreError: set verification failed / unsafe members / non-empty
            home without force.
    """
    home = home.expanduser()
    steps: list[RestoreStepResult] = []

    # --- 1. verify the set offline ------------------------------------------
    verdict = _verify_set(set_path)
    steps.append(
        RestoreStepResult(
            name="verify-set",
            ok=True,
            detail=(
                f"{len(verdict.ok_members)}/{len(verdict.checks)} members ok; "
                f"signing: {verdict.signing_status}"
            ),
        )
    )
    manifest = read_manifest(set_path)
    # The same member checks as the local restore, before anything is written:
    # an absolute or traversal path, a key path, or a link/device entry is
    # refused with a named error. Without them a crafted path reached
    # _prepare_home (which moves ``home / parts[0]`` aside) and failed there
    # with a shutil traceback.
    for member in manifest.members:
        _reject_unsafe_member(member.path, allow_keys=manifest.includes_keys)
        _reject_misplaced_member(member)
    _reject_non_regular_members(set_path, [m.path for m in manifest.members])
    _reject_member_path_collisions(manifest.members)
    if not any(m.path == OBJECT_STORE_MANIFEST_NAME for m in manifest.members):
        # Only listed members are hash-checked by verification; an unlisted
        # listing in the archive is unverified input.
        raise RestoreError(
            f"manifest-only set does not list {OBJECT_STORE_MANIFEST_NAME} as a "
            "member, so its bytes were never verified — refusing to restore"
        )
    listing = _read_listing(set_path)

    # --- 2. resolve-backend: fingerprint sanity (warn, never fail) ----------
    live_fp = _live_fingerprint(adapter, listing.backend_fingerprint)
    if live_fp.fingerprint_sha256 != listing.backend_fingerprint.fingerprint_sha256:
        fp_detail = (
            "WARNING: live backend fingerprint differs from the listing "
            f"({live_fp.backend_tag!r} vs "
            f"{listing.backend_fingerprint.backend_tag!r}) — proceeding, but "
            "confirm this is the intended bucket (migrated buckets are "
            "legitimate; wrong buckets fail chain verification below)"
        )
    else:
        fp_detail = f"backend fingerprint matches ({live_fp.backend_tag})"
    steps.append(RestoreStepResult(name="resolve-backend", ok=True, detail=fp_detail))

    # --- 3. probe-bucket: unreachable = hard, distinct failure ---------------
    steps.append(_probe_bucket(adapter, listing))

    # --- 4. home-side members (registry snapshot, redacted config) ----------
    home_members = [
        m for m in manifest.members
        if m.origin == "home" and m.path != OBJECT_STORE_MANIFEST_NAME
    ]
    from novafabric.backup.coverage import default_audit_log_path

    log = decision_log_path or audit_log_path or default_audit_log_path()
    decision_logs = _decision_logs_or_refuse(home, log)
    # Read before anything is moved aside, which can take a log with it. A log that cannot
    # be read fails the restore after the files are restored, as for the other replays.
    erased: set[str] = set()
    log_error = ""
    try:
        erased = _erased_since(set_path, manifest, decision_logs)
    except RestoreError as exc:
        log_error = str(exc.__cause__)
    moved: list[Path] = []
    moved_aside: Optional[Path] = None
    # Files are moved and written from here on: an error has to become a report.
    try:
        # The rebuild adds to the database it finds, so an older one is moved aside as well.
        moved_aside = _prepare_home(
            home, [*(m.path for m in home_members), _REBUILT_DB], force=force, moved=moved
        )
        steps.append(
            RestoreStepResult(
                name="prepare-home",
                ok=True,
                detail=(
                    f"pre-existing data moved to {moved_aside}"
                    if moved_aside
                    else f"target home {home} ready"
                ),
            )
        )
        extracted = _extract_members(set_path, home, home_members, {})
        steps.append(
            RestoreStepResult(
                name="extract", ok=True, detail=f"{extracted} home member(s) extracted"
            )
        )
        steps.append(_run_migrations(home))
        if any(m.path == "registry.db" for m in home_members):
            steps.extend(_replay_access_removals(home, moved_aside, manifest.created_at))
        # The set's registry snapshot is older than a purge: its rows of the run go again.
        index_dbs = {m.path for m in home_members} & {"registry.db", "metadata.db"}
        if log_error and index_dbs:
            steps.append(
                RestoreStepResult(
                    name="capsule-erasure-replay",
                    ok=False,
                    detail=(
                        f"cannot read the retention decision log ({log_error}), so the restored "
                        "registry may list purged runs again. Make the log readable and restore "
                        "again with --force."
                    ),
                )
            )
        elif erased and index_dbs:
            stores = {home / name for name in HOME_CAPSULE_TREES} | {
                resolve_origin_root(CAPSULE_DIR_ORIGIN, home)
            }
            steps.append(
                _replay_capsule_erasures(
                    home, sorted(erased), index_dbs, is_pg=False, stores=sorted(stores)
                )
            )

        # --- 5. verify every pinned chain head against the live bucket -----------
        steps.append(_verify_chains(adapter, listing))

        # --- 6. rebuild the metadata DB from the chain (ADR-0175 DR path) --------
        steps.append(_rebuild_metadata(adapter, listing, home))

        # --- 7. optional capsule spot-checks -------------------------------------
        if sample > 0:
            steps.append(_sample_capsules(adapter, listing, sample))

        # --- 8. shred replay + state verification --------------------------------
        steps.extend(
            _replay_destructions(
                home,
                log,
                set_taken_at=(
                    manifest.created_at if any(m.path == DEK_DB for m in home_members) else None
                ),
                record_log=audit_log_path or default_audit_log_path(),
            )
        )
        steps.append(_verify_state_dbs(home, home_members))

        return RestoreResult(
            ok=all(step.ok for step in steps),
            set_id=verdict.set_id,
            profile=verdict.profile,
            home=str(home),
            steps=steps,
            moved_aside=str(moved_aside) if moved_aside else None,
        )
    except Exception as exc:  # noqa: BLE001 - whatever it is, the operator needs the report
        prepared = any(step.name == "prepare-home" for step in steps)
        if not prepared and not moved:
            raise  # nothing was moved or written: a refusal, or an error to be told as it is
        if moved_aside is None and moved:
            moved_aside = home / moved[0].relative_to(home).parts[0]
        stopped = _stopped_restore(
            exc,
            steps,
            home=home,
            carried=_CarriedHolds({}),
            purged=bool(erased),
            replay_access=(
                partial(_replay_access_removals, home, moved_aside, manifest.created_at)
                if prepared and any(m.path == "registry.db" for m in home_members)
                else None
            ),
            decision_log=log,
            record_log=audit_log_path or default_audit_log_path(),
            set_taken_at=(
                manifest.created_at
                if prepared and any(m.path == DEK_DB for m in home_members)
                else None
            ),
        )
        if isinstance(exc, RestoreError):  # a refused member stays a refusal
            raise _refusal(exc, steps, stopped) from exc
        steps.extend(stopped)
        return RestoreResult(
            ok=False,
            set_id=verdict.set_id,
            profile=verdict.profile,
            home=str(home),
            steps=steps,
            moved_aside=str(moved_aside) if moved_aside else None,
        )


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------

def _read_listing(set_path: Path) -> ObjectStoreListing:
    most, most_values = manifest_limits(set_path.stat().st_size)
    with open_set(set_path) as tar:
        size = tar.getmember(OBJECT_STORE_MANIFEST_NAME).size
        fh = tar.extractfile(OBJECT_STORE_MANIFEST_NAME)
        if fh is None:
            raise RestoreError(
                f"manifest-only set has no {OBJECT_STORE_MANIFEST_NAME} member"
            )
        with fh:
            raw = read_at_most(fh, size, most)
    if len(raw) > most:
        raise RestoreError(f"{OBJECT_STORE_MANIFEST_NAME} is larger than {most} bytes")
    try:
        return ObjectStoreListing.model_validate(
            load_manifest_json(raw, most_values, OBJECT_STORE_MANIFEST_NAME)
        )
    except ManifestLimitError as exc:
        raise RestoreError(str(exc)) from None
    except (ValueError, RecursionError) as exc:
        # JSONDecodeError, UnicodeDecodeError and pydantic's ValidationError are
        # ValueErrors; each used to escape as a traceback.
        raise RestoreError(
            f"{OBJECT_STORE_MANIFEST_NAME} is not a valid object-store listing: "
            f"{type(exc).__name__}: {exc}"
        ) from without_document(exc)


def _live_fingerprint(
    adapter: WormAdapter, recorded: BackendFingerprint
) -> BackendFingerprint:
    """The live side reuses the recorded coordinates but the real adapter tag.

    Endpoint/bucket/etc. are constructor-time facts not readable back from
    every adapter; the adapter class is the one live fact always available.
    """
    tag = type(adapter).__name__.replace("WormAdapter", "").lower() or "unknown"
    if tag == "inmemory":
        tag = "local"
    return recorded.model_copy(update={"backend_tag": tag}).with_hash()


def _probe_bucket(adapter: WormAdapter, listing: ObjectStoreListing) -> RestoreStepResult:
    name = "probe-bucket"
    probe_keys: list[str] = []
    for tenant in listing.tenants:
        for run in tenant.runs:
            probe_keys.append(
                f"_capsule_log/{tenant.tenant}/{run.run_id}/"
                f"{run.head_version:010d}.json"
            )
            if len(probe_keys) >= 3:
                break
        if len(probe_keys) >= 3:
            break
    if not probe_keys:
        return RestoreStepResult(
            name=name, ok=True, detail="listing records no chains — nothing to probe"
        )
    try:
        reachable = any(adapter.object_exists(k) for k in probe_keys)
    except Exception as exc:  # noqa: BLE001 — network/auth failures land here
        raise BucketUnreachableError(
            "Cannot reach the object store the listing describes: "
            f"{store_failure_text(exc)}. "
            "Point restore at the right store (--backend / NOVA_OCS_BACKEND, NOVA_S3_BUCKET)."
        ) from exc
    if not reachable:
        raise BucketUnreachableError(
            "None of the listed chain heads exist in the reachable bucket — "
            "this is not the bucket the backup describes (or it lost the "
            "chain log). Point restore at the right store "
            "(--backend / NOVA_OCS_BACKEND, NOVA_S3_BUCKET)."
        )
    return RestoreStepResult(
        name=name, ok=True, detail=f"bucket reachable ({len(probe_keys)} head(s) probed)"
    )


def _store_lost(exc: Exception) -> str:
    """For a step after the probe. It fails and the restore goes on.

    The home is already changed by then, and the steps that need no store, the replay of
    the crypto shreds first of all, must still run.
    """
    return f"the object store failed: {type(exc).__name__}: {store_failure_text(exc)}"


def _not_read(exc: Exception) -> str:
    """For one chain that the store refuses or returns damaged; the next one is still read."""
    return f"the chain cannot be read: {type(exc).__name__}: {store_failure_text(exc)}"


def _verify_chains(adapter: WormAdapter, listing: ObjectStoreListing) -> RestoreStepResult:
    """Every recorded head must verify as an ANCESTOR of the live chain."""
    from novafabric.object_capsule_store.exceptions import ChainIntegrityError
    from novafabric.object_capsule_store.manifest_chain import ManifestChainWriter

    name = "verify-chains"
    writer = ManifestChainWriter(adapter)
    verified = 0
    advanced = 0
    failures: list[str] = []
    unanswered = 0  # chains in a row
    chains = [(tenant.tenant, run) for tenant in listing.tenants for run in tenant.runs]
    for number, (tenant_id, run) in enumerate(chains):
        label = f"{tenant_id}/{run.run_id}"
        try:
            commits = writer.read_chain(tenant_id, run.run_id, verify_integrity=True)
        except ChainIntegrityError as exc:
            unanswered = 0
            failures.append(f"{label}: chain integrity broken ({exc})")
            continue
        except ValueError as exc:  # its text can repeat what is stored
            unanswered = 0
            failures.append(f"{label}: a commit cannot be read ({type(exc).__name__})")
            continue
        except Exception as exc:  # noqa: BLE001 — network, auth: SDK-specific types
            unanswered = unanswered + 1 if store_is_failing(exc) else 0
            if unanswered < NO_ANSWERS_TO_STOP:
                failures.append(f"{label}: {_not_read(exc)}")
                continue
            # Not tried again for each chain: a store that is gone takes a timeout every time.
            left = len(chains) - number + unanswered - 1
            failures.insert(0, f"{label}: {_store_lost(exc)}; {left} chain(s) not checked")
            break
        unanswered = 0
        by_version = {c.version: c for c in commits}
        head = by_version.get(run.head_version)
        if head is None:
            failures.append(
                f"{label}: recorded head v{run.head_version} missing from live chain"
            )
            continue
        if commit_sha256(head) != run.head_commit_sha256:
            failures.append(
                f"{label}: head v{run.head_version} hash mismatch — "
                "live chain history differs from the signed listing"
            )
            continue
        verified += 1
        if max(by_version) > run.head_version:
            advanced += 1
    if failures:
        return RestoreStepResult(
            name=name, ok=False, detail="; ".join(failures[:5])
        )
    detail = f"{verified} chain(s) verified against the live bucket"
    if advanced:
        detail += f" ({advanced} advanced past the backup — normal for append-only)"
    return RestoreStepResult(name=name, ok=True, detail=detail)


def _rebuild_metadata(
    adapter: WormAdapter, listing: ObjectStoreListing, home: Path
) -> RestoreStepResult:
    from novafabric.object_capsule_store.rebuild import RebuildListingError, rebuild_metadata_db

    name = "rebuild-metadata"
    target = home / _REBUILT_DB
    total = 0
    warnings: list[str] = []
    for number, tenant in enumerate(listing.tenants, start=1):
        try:
            report = rebuild_metadata_db(adapter, tenant.tenant, target_db=str(target))
        except RebuildListingError as exc:
            before = "".join(f"; {warning}" for warning in warnings[:3])
            return RestoreStepResult(
                name=name,
                ok=False,
                detail=f"{exc}; {total} capsule(s) rebuilt before that{before}",
            )
        except (sqlite3.Error, OSError) as exc:  # as a full disk: the later steps still run
            return RestoreStepResult(
                name=name,
                ok=False,
                detail=f"{target.name} cannot be written: {type(exc).__name__}: {exc}",
            )
        total += report.capsules_found
        if report.store_lost:  # the next tenant is in the same store
            lost, *others = report.integrity_warnings
            if later := listing.tenants[number:]:
                runs = sum(len(t.runs) for t in later)
                lost += f", nor {runs} run(s) of {len(later)} later tenant(s)"
            warnings = [lost, *others, *warnings]
            break
        warnings.extend(report.integrity_warnings)
    if warnings:
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=(
                f"{total} capsule(s) rebuilt but {len(warnings)} integrity "
                f"warning(s): {'; '.join(warnings[:3])}"
            ),
        )
    return RestoreStepResult(
        name=name, ok=True, detail=f"{total} capsule(s) rebuilt into {target.name}"
    )


_SAMPLE_STEP = "verify-capsule-sample"


def _sample_failed(failures: list[str]) -> RestoreStepResult:
    return RestoreStepResult(name=_SAMPLE_STEP, ok=False, detail="; ".join(failures[:3]))


def _sample_capsules(
    adapter: WormAdapter, listing: ObjectStoreListing, sample: int
) -> RestoreStepResult:
    from novafabric.object_capsule_store.manifest_chain import ManifestChainWriter
    from novafabric.object_capsule_store.rebuild import verify_capsule

    writer = ManifestChainWriter(adapter)
    checked = 0
    # Reads in a row. A chain that can be read says nothing about the payloads, and each run
    # starts with one, so it does not reset their number.
    unanswered = 0
    payloads_unanswered = 0
    failures: list[str] = []
    for tenant in listing.tenants:
        for run in tenant.runs:
            if checked >= sample:
                break
            try:
                commits = writer.read_chain(tenant.tenant, run.run_id, verify_integrity=False)
            except ValueError as exc:
                unanswered = 0
                checked += 1
                failures.append(
                    f"{tenant.tenant}/{run.run_id}: a commit cannot be read "
                    f"({type(exc).__name__})"
                )
                continue
            except Exception as exc:  # noqa: BLE001 — network, auth: SDK-specific types
                unanswered = unanswered + 1 if store_is_failing(exc) else 0
                if unanswered + payloads_unanswered == NO_ANSWERS_TO_STOP:
                    lost = f"{_store_lost(exc)}; {checked} read(s) tried before that"
                    return _sample_failed([lost, *failures])
                checked += 1  # or a sample of one would go through all runs
                failures.append(f"{tenant.tenant}/{run.run_id}: {_not_read(exc)}")
                continue
            unanswered = 0
            for commit in commits:
                if checked >= sample:
                    break
                if commit.operation != "put":
                    continue
                result = verify_capsule(adapter, commit.capsule_uri, commit.capsule_sha256)
                payloads_unanswered = payloads_unanswered + 1 if result.no_answer else 0
                if payloads_unanswered == NO_ANSWERS_TO_STOP:
                    lost = (
                        f"the object store failed: {commit.capsule_uri}: {result.error}; "
                        f"{checked} read(s) tried before that"
                    )
                    return _sample_failed([lost, *failures])
                checked += 1
                if not result.ok:
                    failures.append(f"{commit.capsule_uri}: {result.error}")
        if checked >= sample:
            break
    if failures:
        return _sample_failed(failures)
    return RestoreStepResult(
        name=_SAMPLE_STEP, ok=True, detail=f"{checked} capsule payload(s) spot-checked ok"
    )
