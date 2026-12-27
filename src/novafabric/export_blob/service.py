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

"""Batch export + offline verification (ADR-0141 D2–D4).

``export_batch`` writes members content-addressed (idempotent → resumable) and
emits the signed manifest **last** as the atomic completion marker.
``verify_export_manifest`` is offline and total: DSSE signature, batch digest,
and every member's bytes in the folder that holds the manifest, or at the
destination the caller names.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import tarfile
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timezone
from enum import Enum
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import yaml
from cryptography.hazmat.primitives import serialization

from novafabric import _bounded_yaml, _capsule_fs
from novafabric._capsule_fs import CapsuleRequiredFileError, read_required_capsule_member
from novafabric._capsule_incomplete import left_out_reason, shown_folder_name
from novafabric._command_line import quote
from novafabric._oneline import one_line
from novafabric._safe_path import capsule_ref_path
from novafabric.capture._ulid import new_ulid
from novafabric.compliance.export._redaction_gate import (
    RedactionProofError as RedactionProofError,
)
from novafabric.compliance.export._redaction_gate import (
    UnsafeSkipsExportError as UnsafeSkipsExportError,
)
from novafabric.compliance.export._redaction_gate import (
    count_unsafe_skips as _check_unsafe_skips,  # noqa: F401  (registry reads it here)
)
from novafabric.compliance.export._redaction_gate import refuse_unredacted
from novafabric.evidence.intoto import dsse_pae, dsse_sign_payload
from novafabric.evidence.signing import verify_with_pem
from novafabric.export_blob.destinations import (
    DestinationError,
    ExportDestination,
    LocalDirDestination,
    blob_key,
    read_bounded,
    resolve_destination,
)
from novafabric.export_blob.digest import (
    canonical_signing_payload,
    compute_batch_digest,
    sort_members,
)
from novafabric.export_blob.models import (
    LEFT_OUT_EXTENSION,
    MANIFEST_FILENAME,
    MANIFEST_PAYLOAD_TYPE,
    SCHEMA_VERSION,
    SEAL_COVERAGE_EXTENSION,
    TRUST_FLAGS_EXTENSION,
    WORM_UNLOCKED_EXTENSION,
    DsseEnvelope,
    ExportManifest,
    ExportMember,
    Producer,
    WormIntent,
)
from novafabric.export_blob.packing import (
    NOT_COVERED_HEADER,
    SEAL_COVERAGE_HEADER,
    CapsuleChangedError,
    CapsulePackError,
    CapsulePackLinkError,
    DuplicateCapsuleIdError,
    capsule_identifier,
    member_statement,
    pack_capsule,
)
from novafabric.object_capsule_store.cas import compute_sha256
from novafabric.trust.trust_flags import CaptureFlags, capsule_trust_flags, capture_flags

log = logging.getLogger(__name__)


class ExportSelectionError(Exception):
    """The capsule selection cannot be resolved."""


class KeyringSigner:
    """Ed25519 signer over the existing NovaFabric keyring (``trust.keyring``).

    Satisfies the ``dsse_sign_payload`` signer protocol (``sign`` + ``keyid``),
    like :class:`novafabric.evidence.signing.LocalSigner` does for explicit
    ``--key`` PEM files. Reuses the keyring path — no new crypto surface.
    """

    def __init__(self, identity: str | None = None) -> None:
        from novafabric.trust.keyring import ensure_keypair

        key, fingerprint = ensure_keypair(identity)
        self._key = key
        self.keyid = f"keyring:ed25519:{fingerprint}"
        self.public_pem: bytes = key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )

    def sign(self, data: bytes) -> bytes:
        return self._key.sign(data)


def _now_rfc3339() -> str:
    return (
        datetime.now(tz=timezone.utc)
        .isoformat(timespec="microseconds")
        .replace("+00:00", "Z")
    )


def _parse_ts(value: str, *, end_of_day: bool = False) -> datetime | None:
    """*value* in UTC, or ``None``. ``end_of_day`` reads a bare date as its last instant."""
    if end_of_day:
        try:
            return datetime.combine(date.fromisoformat(value), time.max, tzinfo=timezone.utc)
        except ValueError:
            pass
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _capsule_created_at(capsule_dir: Path) -> datetime | None:
    # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError.
    text = read_required_capsule_member(capsule_dir / "capsule.yaml", operation="export-blob")
    try:
        meta = _bounded_yaml.safe_load(text or "")
    except _bounded_yaml.YamlLimitError:
        raise
    except yaml.YAMLError:
        return None
    if not isinstance(meta, dict):
        return None
    raw = meta.get("created_at")
    return _parse_ts(str(raw)) if raw else None


@dataclass
class CapsuleSelection:
    """A frozen member set plus its provenance (ADR-0141 D1 / P4)."""

    capsule_dirs: list[Path]
    query: str | None
    query_resolved_at: str
    #: Capsules a filter could not be applied to, so left out of the batch.
    unusable: tuple[str, ...] = ()
    #: ``(folder, reason)`` of each folder a scan could not take for a capsule.
    left_out: tuple[tuple[str, str], ...] = ()


def _folders_matching_query(
    query_text: str, root: Path
) -> tuple[set[str], str, set[str]]:
    """Run an ADR-0129 query as a **filter** and return the matching folder names.

    Deliberately uses the query's ``where`` clause rather than its grouping:
    ``run_id`` is not one of the DSL's allow-listed ``DIMENSIONS``, so
    "group by run_id" is not expressible — and adding it would both widen a
    documented public surface and invite exactly the high-cardinality grouping
    the DSL's cardinality cap exists to prevent. Filtering needs neither.

    The index names a run by its manifest's ``run_id``, which need not be the name of
    its folder, and two folders can claim one. The selection is a set of folders, so
    here each row is keyed by the folder it was read from.

    Returns the folder names, the canonical query object as recorded provenance (so
    the manifest states what was asked, not merely what came back), and the
    names of the folders the query could not index.
    """
    from novafabric.query.engine import QueryIndex  # noqa: PLC0415
    from novafabric.query.errors import QueryError  # noqa: PLC0415
    from novafabric.query.executor import resolve_time_window  # noqa: PLC0415
    from novafabric.query.indexer import (  # noqa: PLC0415
        CallRow,
        IndexRows,
        UnusableCapsule,
        each_capsule_folder,
    )
    from novafabric.query.parser import parse_where  # noqa: PLC0415

    # parse_where, not plan_from_query_object: a full plan requires a `select`
    # clause, and fabricating one here would put an aggregate the user never
    # asked for into the manifest's recorded provenance. Selection needs only
    # the predicates.
    try:
        predicates = parse_where(query_text)
    except QueryError as exc:
        raise ExportSelectionError(f"invalid --query: {exc}") from exc

    # Unbounded window: --since/--until are applied separately by the caller,
    # so the query must not silently impose a second, different one.
    since_epoch, until_epoch, _s, _u = resolve_time_window(
        None, None, datetime.now(timezone.utc)
    )
    folders: list[str] = []
    calls: list[CallRow] = []
    unusable: list[UnusableCapsule] = []
    for folder, (found, _scores) in each_capsule_folder(root, unusable):
        # A number, not the folder name: a name need not be encodable for the index.
        calls += [replace(row, run_id=str(len(folders))) for row in found]
        folders.append(folder.name)
    index = QueryIndex.build(
        IndexRows(calls=calls, scores=[], capsule_count=len(folders), unusable=unusable),
        engine=None,
    )
    try:
        rows = index.fetch_calls(predicates, since_epoch, until_epoch)
    except QueryError as exc:
        raise ExportSelectionError(f"--query failed: {exc}") from exc
    finally:
        index.close()

    matched = {folders[int(row["run_id"])] for row in rows}
    # Predicate.normalized() is the spec's own canonical rendering — use it
    # rather than hand-formatting, so the manifest and `nova query` agree on
    # how a predicate is written.
    recorded = json.dumps(
        {"where": [p.normalized() for p in predicates]}, sort_keys=True
    )
    return matched, recorded, {u.capsule_id for u in unusable}


def select_capsules(
    capsule_refs: list[str] | None = None,
    *,
    root: Path | None = None,
    since: str | None = None,
    until: str | None = None,
    query: str | None = None,
) -> CapsuleSelection:
    """Freeze the batch member set (a batch is a snapshot; spec §Export 1).

    Explicit *capsule_refs* (ids under *root* or paths) win and record
    ``query: null``. Otherwise *root* is scanned for capsule directories
    (containing ``capsule.yaml``), optionally filtered by ``created_at`` within
    ``[since, until]`` (inclusive) and/or by an ADR-0129 ``query`` filter.
    Selection is read-only.

    A ``query`` is applied **on top of** the time window, not instead of it:
    the two compose, and the recorded provenance names both.
    """
    resolved_root = root if root is not None else _default_capsule_root()
    resolved_at = _now_rfc3339()

    if capsule_refs:
        if since or until or query:
            raise ExportSelectionError(
                "--capsule is mutually exclusive with --since/--until/--query"
            )
        dirs: list[Path] = []
        for ref in capsule_refs:
            candidate = capsule_ref_path(ref, resolved_root)
            if not (candidate.is_dir() and (candidate / "capsule.yaml").is_file()):
                raise ExportSelectionError(
                    f"not a valid capsule (path or id under {resolved_root}): {ref}"
                )
            dirs.append(candidate)
        return CapsuleSelection(dirs, query=None, query_resolved_at=resolved_at)

    since_ts = _parse_ts(since) if since else None
    if since and since_ts is None:
        raise ExportSelectionError(f"invalid --since timestamp: {since!r}")
    until_ts = _parse_ts(until, end_of_day=True) if until else None
    if until and until_ts is None:
        raise ExportSelectionError(f"invalid --until timestamp: {until!r}")

    matching_folders: set[str] | None = None
    query_object: str | None = None
    unindexed: set[str] = set()
    unusable: list[str] = []
    if query:
        matching_folders, query_object, unindexed = _folders_matching_query(
            query, resolved_root
        )

    dirs = []
    left_out: list[tuple[str, str]] = []
    if resolved_root.is_dir():
        for child in sorted(resolved_root.iterdir()):
            # A scan never lists a linked entry (novafabric._capsule_fs). A
            # capsule.yaml that is present but not a regular file refuses the
            # selection: a batch snapshot never silently omits a capsule.
            if child.is_symlink() or not child.is_dir():
                continue
            if not os.path.lexists(child / "capsule.yaml"):
                # No created_at to filter by, so it is named whatever the window.
                if reason := left_out_reason(child):
                    left_out.append((shown_folder_name(child.name), reason))
                continue
            if not (child / "capsule.yaml").is_file() or (child / "capsule.yaml").is_symlink():
                raise ExportSelectionError(
                    f"capsule {child.name} has a capsule.yaml that is not a regular "
                    "file (a link, FIFO or directory); the batch would silently omit "
                    "it. Repair or remove it, then try again."
                )
            if child.name in unindexed:
                unusable.append(child.name)
                continue
            if matching_folders is not None and child.name not in matching_folders:
                continue
            if since_ts or until_ts:
                try:
                    created = _capsule_created_at(child)
                except CapsuleRequiredFileError as exc:
                    raise ExportSelectionError(str(exc)) from exc
                except _bounded_yaml.YamlLimitError as exc:
                    raise ExportSelectionError(f"capsule {child.name}: {exc}") from exc
                if created is None:
                    log.debug(
                        "capsule %s has no parseable created_at; "
                        "excluded from time-filtered export",
                        child.name,
                    )
                    unusable.append(child.name)
                    continue
                if since_ts and created < since_ts:
                    continue
                if until_ts and created > until_ts:
                    continue
            dirs.append(child)

    parts = []
    if since:
        parts.append(f"created_at >= '{since}'")
    if until:
        parts.append(f"created_at <= '{until}'")
    if query_object is not None:
        # The canonical query object, not the raw string: provenance should
        # record what the DSL actually parsed, so a manifest reader is not
        # left re-deriving it from free text.
        parts.append(f"query={query_object}")
    provenance = " AND ".join(parts) if parts else "*"
    if unusable:
        from novafabric.query.indexer import first_ids  # noqa: PLC0415

        log.warning(
            "%d unusable capsule(s) left out of the export selection: %s",
            len(unusable),
            first_ids(unusable),
        )
    return CapsuleSelection(
        dirs,
        query=provenance,
        query_resolved_at=resolved_at,
        unusable=tuple(unusable),
        left_out=tuple(left_out),
    )


def _default_capsule_root() -> Path:
    from novafabric._paths import default_capsule_dir

    return default_capsule_dir()


@dataclass
class ExportResult:
    """Outcome of one batch export."""

    manifest: ExportManifest
    written: int
    skipped: int
    #: ``--worm`` only: content hash -> why that already-present blob is not protected.
    unlocked: dict[str, str] = field(default_factory=dict)


def _seal_coverage_record(
    capsule_dir: Path, excluded: Sequence[dict[str, str]]
) -> dict[str, Any] | None:
    """What must be said about a member the seal does not fully cover.

    *excluded* are the files left out of the member as not covered by the seal.
    """
    from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
        PRE_DIGEST_SEAL_NOTE,
        PROOF_NOT_COVERED_REASON,
        SKIPPED_UNSAFE,
        capsule_digest_binding,
        redaction_proof_not_covered,
        seal_is_broken,
        seal_predates_file_digests,
    )

    # A new export refuses a broken seal; an older batch can still hold one.
    binding = capsule_digest_binding(capsule_dir)
    if binding is not None and seal_is_broken(binding):
        return {"note": "the seal is broken; nothing it names is covered"}
    record: dict[str, Any] = {}
    if excluded:
        record["not_covered_by_seal"] = list(excluded)
    # At export, only reached uncovered when the operator passed allow_unsafe_skips.
    if any(item.get("path") == "redaction-proof.json" for item in excluded) or (
        redaction_proof_not_covered(capsule_dir)
    ):
        record |= {"check": "LLM02", "result": SKIPPED_UNSAFE, "reason": PROOF_NOT_COVERED_REASON}
    elif seal_predates_file_digests(capsule_dir):
        record["note"] = PRE_DIGEST_SEAL_NOTE
    return record or None


def seal_coverage_notes(extensions: dict[str, Any] | None) -> list[str]:
    """One line per recorded member, for ``export-blob`` and ``verify`` to print."""
    records = (extensions or {}).get(SEAL_COVERAGE_EXTENSION)
    notes: list[str] = []
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict):
            continue
        said: list[str] = []
        files = record.get("not_covered_by_seal")
        if isinstance(files, list) and files:
            from novafabric.trust.novaseal.capsule_verify import named_files  # noqa: PLC0415

            paths = [str(f.get("path")) for f in files if isinstance(f, dict)]
            said.append(f"not exported, not covered by the seal {named_files(paths)}")
        if record.get("check"):
            said.append(f"{record.get('check')} {record.get('result')}: {record.get('reason')}")
        if record.get("note"):
            said.append(str(record["note"]))
        notes.extend(f"{record.get('content_hash')}: {line}" for line in said)
    return notes


def trust_flag_notes(extensions: dict[str, Any] | None) -> list[str]:
    """One line per flag an export recorded, for ``export-blob`` to print."""
    records = (extensions or {}).get(TRUST_FLAGS_EXTENSION)
    notes: list[str] = []
    for record in records if isinstance(records, list) else []:
        flags = CaptureFlags(
            capture_incomplete=bool(record.get("capture_incomplete")),
            capture_tampered=record.get("capture_tampered"),
        )
        notes.extend(f"{record.get('content_hash')}: {line}" for line in flags.problems())
    return notes


@dataclass
class _MemberFindings:
    """What a verified member's own bytes say beyond its hash."""

    #: What its seal does not cover.
    note: str | None = None
    #: What its capture recorded about itself, one line each.
    flags: list[str] = field(default_factory=list)
    unsealed: bool = False


def _member_findings(content_hash: str, data: bytes) -> _MemberFindings:
    """What the seal and manifest inside a verified member say, read from the member.

    Derived from the bytes the signed manifest pins (the member's own seal, and the
    global headers naming what was left out), never from the manifest's unsigned
    ``extensions``: removing or adding a note there changes nothing here.
    """
    from novafabric.compliance.export._seal_guard import files_outside_seal  # noqa: PLC0415
    from novafabric.import_blob.unpack import UnpackError, safe_extract_tar  # noqa: PLC0415

    with tempfile.TemporaryDirectory() as raw:
        capsule_dir = Path(raw) / "member"
        try:
            safe_extract_tar(data, capsule_dir)
            stated = json.loads(member_statement(data).get(NOT_COVERED_HEADER, "[]"))
            excluded = [item for item in stated if isinstance(item, dict)]
            # A batch from an earlier release packed such files instead.
            excluded += [f.as_record() for f in files_outside_seal(capsule_dir)]
            record = _seal_coverage_record(capsule_dir, excluded)
            found = _MemberFindings(
                flags=[f"{content_hash}: {p}" for p in capture_flags(capsule_dir).problems()],
                unsealed=not os.path.lexists(capsule_dir / ".seal"),
            )
        except (UnpackError, OSError, ValueError, TypeError, tarfile.TarError) as exc:
            return _MemberFindings(note=f"{content_hash}: seal coverage could not be read ({exc})")
    if record is not None:
        entry = {"content_hash": content_hash, **record}
        lines = seal_coverage_notes({SEAL_COVERAGE_EXTENSION: [entry]})
        said = "; ".join(line.removeprefix(f"{content_hash}: ") for line in lines)
        found.note = f"{content_hash}: {said}"
    return found


@dataclass(frozen=True)
class _PackRecipe:
    """What builds one member's bytes again, so a batch never holds them all."""

    capsule_dir: Path
    excluded: frozenset[str]
    among: frozenset[str]
    headers: dict[str, str]

    def pack(self) -> bytes:
        return pack_capsule(
            self.capsule_dir, excluded=self.excluded, among=self.among, headers=self.headers
        )


def _blob_is_intact(dest: ExportDestination, content_hash: str) -> bool:
    present = dest.get_blob(content_hash)
    return present is not None and "sha256:" + compute_sha256(present) == content_hash


def _write_member(
    dest: ExportDestination, content_hash: str, recipe: _PackRecipe, *, worm: bool
) -> None:
    """Pack one member again and write it, if it still packs to *content_hash*.

    Raises:
        CapsuleChangedError: the capsule no longer packs to what was checked.
    """
    changed = (
        f"capsule {recipe.capsule_dir.name} changed while the batch was being exported; "
        "no manifest was written"
    )
    try:
        data = recipe.pack()
    except CapsulePackError as exc:
        raise CapsuleChangedError(f"{changed} ({exc})") from exc
    if "sha256:" + compute_sha256(data) != content_hash:
        raise CapsuleChangedError(changed)
    dest.put_blob(content_hash, data, worm=worm)


def export_batch(
    selection: CapsuleSelection,
    dest: ExportDestination,
    signer: object,
    *,
    worm: WormIntent | None = None,
    allow_unsafe_skips: bool = False,
    strict: bool = False,
) -> ExportResult:
    """Write the frozen member set content-addressed, then the signed manifest last.

    Idempotent and resumable (spec §Export 2/4): a blob already at *dest* whose
    bytes match its CAS address is skipped (a damaged one is written again, except
    under *worm*, where it is reported in ``unlocked``), and the manifest — the
    completion marker — is the final object written. Source capsules are never mutated.

    Under *worm*, a skipped blob is checked and locked in place. If any cannot
    be, they are returned in ``unlocked``, listed under the manifest's
    ``extensions``, and the manifest records no ``worm`` intent. A store that
    accepts a lock and does not show it raises ``WormLockUnverifiedError``.

    Mirrors the ``nova export-evidence`` redaction gate (THREAT_MODEL I-11): a
    member whose ``redaction-proof.json`` records ``unsafe_skips`` — or that has
    no usable proof at all — refuses the whole batch unless *allow_unsafe_skips*
    is set: exporting distributes the capsule bytes, so an incompletely-redacted
    capsule must not leave quietly. A member whose ``.seal`` fails verification
    refuses the batch (:class:`CapsuleSealInvalidError`), waived or not.

    One member's bytes are in memory at a time. Every member is checked, packed
    and hashed before anything is written, then packed again as it is written; a
    capsule that changed in between raises :class:`CapsuleChangedError`, leaving
    the blobs already written and no manifest.
    """
    members: list[ExportMember] = []
    seen: dict[str, tuple[str, Path]] = {}  # capsule_id -> first (content_hash, dir)
    recipes: dict[str, _PackRecipe] = {}  # content_hash -> how to build its bytes
    coverage: dict[str, dict[str, Any]] = {}  # content_hash -> seal coverage record
    trust: dict[str, dict[str, Any]] = {}  # content_hash -> trust flags
    from novafabric.compliance.export._seal_guard import (  # noqa: PLC0415
        files_outside_seal,
        note_seal_limits,
        refuse_uncovered,
        seal_is_valid_or_refuse,
    )

    for capsule_dir in selection.capsule_dirs:
        # As the Evidence Bundle does: a seal that is present and fails is refused,
        # waived or not. Unsealed is allowed.
        seal_is_valid_or_refuse(capsule_dir)
        if strict:
            refuse_uncovered(capsule_dir)
        refuse_unredacted(capsule_dir, allow_unsafe_skips=allow_unsafe_skips)
        # Listed before the seal is compared: a file added after that is not packed.
        listed = _capsule_fs.list_capsule(
            capsule_dir, operation="a blob export", error=CapsulePackLinkError
        ).files
        outside = files_outside_seal(capsule_dir)
        excluded = [item.as_record() for item in outside]
        record = _seal_coverage_record(capsule_dir, excluded)
        headers: dict[str, str] = {}
        if excluded:
            headers[NOT_COVERED_HEADER] = json.dumps(excluded, sort_keys=True)
        if record and record.get("note"):
            headers[SEAL_COVERAGE_HEADER] = str(record["note"])
        note_seal_limits(capsule_dir, outside, run=capsule_dir.resolve().name)
        recipe = _PackRecipe(
            capsule_dir,
            excluded=frozenset(item.path for item in outside),
            among=frozenset(listed),
            headers=headers,
        )
        data = recipe.pack()
        content_hash = "sha256:" + compute_sha256(data)
        capsule_id = capsule_identifier(capsule_dir)
        first_hash, first_dir = seen.setdefault(capsule_id, (content_hash, capsule_dir))
        if first_hash != content_hash:
            raise DuplicateCapsuleIdError(
                f"{first_dir} and {capsule_dir} are different capsules with the "
                f"same id {capsule_id!r}; an import can keep only one of them. "
                "Export them in separate batches or remove the copy."
            )
        members.append(
            ExportMember(capsule_id=capsule_id, content_hash=content_hash, size=len(data))
        )
        recipes[content_hash] = recipe
        del data  # before the next member is packed
        if record is not None:
            coverage[content_hash] = {"content_hash": content_hash, **record}
        trust[content_hash] = {
            "content_hash": content_hash,
            **capsule_trust_flags(capsule_dir).fields(),
        }
    members = sort_members(members)

    written = skipped = 0
    unlocked: dict[str, str] = {}
    for content_hash, recipe in sorted(recipes.items()):
        if dest.blob_exists(content_hash):
            if worm is not None:
                skipped += 1
                reason = dest.lock_blob(content_hash)  # checks the bytes itself
                if reason is not None:
                    unlocked[content_hash] = reason
                continue
            # The name alone proves nothing: a truncated or altered blob skipped
            # here would be signed into a manifest that can never verify.
            if _blob_is_intact(dest, content_hash):
                skipped += 1
                continue
            log.warning("blob %s at the destination is damaged; writing it again", content_hash)
        _write_member(dest, content_hash, recipe, worm=worm is not None)
        written += 1

    batch_digest = compute_batch_digest(members)
    export_id = new_ulid()
    count = len(members)
    payload = canonical_signing_payload(
        schema_version=SCHEMA_VERSION,
        export_id=export_id,
        dest=dest.uri,
        members=members,
        count=count,
        batch_digest=batch_digest,
    )
    envelope = dsse_sign_payload(payload, MANIFEST_PAYLOAD_TYPE, signer)

    extensions: dict[str, Any] = {}
    if unlocked:
        extensions[WORM_UNLOCKED_EXTENSION] = [
            {"content_hash": content_hash, "reason": reason}
            for content_hash, reason in unlocked.items()
        ]
    if coverage:
        extensions[SEAL_COVERAGE_EXTENSION] = [coverage[key] for key in sorted(coverage)]
    if trust:
        extensions[TRUST_FLAGS_EXTENSION] = [trust[key] for key in sorted(trust)]
    if selection.left_out:
        extensions[LEFT_OUT_EXTENSION] = [
            {"directory": name, "reason": reason} for name, reason in selection.left_out
        ]
    manifest = ExportManifest(
        export_id=export_id,
        created_at=_now_rfc3339(),
        dest=dest.uri,
        members=members,
        count=count,
        batch_digest=batch_digest,
        signature=DsseEnvelope.model_validate(envelope),
        query=selection.query,
        query_resolved_at=selection.query_resolved_at,
        worm=None if unlocked else worm,
        producer=Producer(version=_pkg_version()),
        extensions=extensions or None,
    )
    manifest_bytes = (
        json.dumps(manifest.to_json_dict(), indent=2, sort_keys=False) + "\n"
    ).encode("utf-8")
    _keep_earlier_manifest(dest, members)
    # Written LAST — the manifest's presence means "this batch is complete".
    # The manifest records worm=None when any blob is unlocked, so it is written without a lock
    # request too: asking a store to lock what the manifest says is unlocked would fail the export.
    dest.put_manifest(MANIFEST_FILENAME, manifest_bytes, worm=worm is not None and not unlocked)
    return ExportResult(
        manifest=manifest, written=written, skipped=skipped, unlocked=unlocked
    )


def _keep_earlier_manifest(dest: ExportDestination, members: Sequence[ExportMember]) -> None:
    """Copy aside a manifest whose members the new one does not all list.

    It is the only signed statement of that earlier batch. The copy is named by
    its own digest, never by a field read from it. A re-run of the same or a
    grown batch keeps nothing: the new manifest states all the old one did.
    """
    earlier = dest.get_manifest(MANIFEST_FILENAME)
    if earlier is None:
        return
    worm = False
    try:
        parsed = ExportManifest.model_validate(json.loads(earlier))
    except (ValueError, RecursionError):
        pass  # unreadable: keep it, something was there
    else:
        worm = parsed.worm is not None
        listed = {(m.capsule_id, m.content_hash) for m in members}
        if all((m.capsule_id, m.content_hash) in listed for m in parsed.members):
            return
    name = f"export-manifest.{compute_sha256(earlier)}.json"
    dest.put_manifest(name, earlier, worm=worm)
    log.warning("the destination held a manifest of another batch; kept as %s", name)


def _pkg_version() -> str:
    try:
        return version("novafabric")
    except PackageNotFoundError:  # pragma: no cover — dev tree without metadata
        return "0.0.0"


class VerifyStatus(str, Enum):
    """Spec §Verify verdicts."""

    VALID = "VALID"
    INCOMPLETE = "INCOMPLETE"
    INVALID = "INVALID"


@dataclass
class VerifyReport:
    """Outcome of an offline manifest verification."""

    status: VerifyStatus
    problems: list[str] = field(default_factory=list)
    members_total: int = 0
    members_ok: int = 0
    #: What the members' seals do not cover, read from the members; not problems.
    notes: list[str] = field(default_factory=list)
    #: What the members' captures recorded about themselves (incomplete, tampered).
    flags: list[str] = field(default_factory=list)
    #: Verified members that carry no seal: their bytes are the signed batch's, but
    #: nothing checked them against what was captured.
    unsealed: int = 0
    #: Folders the export says it left out of the batch. From the unsigned extensions,
    #: so it is said and changes no verdict.
    left_out: list[str] = field(default_factory=list)
    #: The folder or URI the member blobs were looked for in; "" if none was opened.
    read_from: str = ""
    #: Set when blobs in that folder are symbolic links to bytes held elsewhere.
    linked: str | None = None


def _left_out(extensions: dict[str, Any] | None) -> list[str]:
    records = (extensions or {}).get(LEFT_OUT_EXTENSION)
    # The manifest is untrusted input: neither field may start a line of its own.
    return [
        f"{one_line(r.get('directory'), 255)} ({one_line(r.get('reason'))})"
        for r in (records if isinstance(records, list) else [])
        if isinstance(r, dict)
    ]


def verify_export_manifest(
    manifest_path: Path,
    public_key_pem: bytes,
    *,
    dest_override: str | None = None,
    s3_client: object | None = None,
    max_manifest_bytes: int | None = None,
    max_blob_bytes: int | None = None,
) -> VerifyReport:
    """Offline, total verification of an export manifest (spec §Verify).

    Member blobs are read from the folder *manifest_path* is in, or from
    *dest_override*. The destination the manifest records is never opened on its
    own: a copy that lost its blobs must not pass because the original has them.

    ``INVALID`` — bad structure, DSSE signature, count, or batch digest.
    ``INCOMPLETE`` — a member missing where it was looked for, or size/hash mismatch.
    ``VALID`` — signature + digest + every member check pass.

    The ``max_*`` limits bound what is read from a local directory; None is no limit.
    """
    try:
        raw = json.loads(
            manifest_path.read_text()
            if max_manifest_bytes is None
            else read_bounded(manifest_path, max_manifest_bytes)
        )
        manifest = ExportManifest.model_validate(raw)
    except (OSError, ValueError, RecursionError) as exc:
        return VerifyReport(VerifyStatus.INVALID, [f"manifest unreadable/invalid: {exc}"])

    problems: list[str] = []

    # 1. DSSE signature over the reconstructed canonical payload.
    payload = canonical_signing_payload(
        schema_version=manifest.schema_version,
        export_id=manifest.export_id,
        dest=manifest.dest,
        members=manifest.members,
        count=manifest.count,
        batch_digest=manifest.batch_digest,
    )
    envelope = manifest.signature
    # Untrusted input: malformed base64 is INVALID, never a traceback that skips
    # the import receipt (review storage-backup-20).
    if envelope.payload is not None:
        try:
            embedded = base64.b64decode(envelope.payload, validate=True)
        except ValueError:
            problems.append("embedded DSSE payload is not valid base64")
        else:
            if embedded != payload:
                problems.append("embedded DSSE payload does not match the manifest fields")
    if not problems and not envelope.signatures:
        problems.append("the DSSE envelope carries no signature")
    if not problems:
        pae = dsse_pae(envelope.payloadType, payload)
        try:
            sig = base64.b64decode(envelope.signatures[0].sig, validate=True)
        except ValueError:
            problems.append("the DSSE signature is not valid base64")
        else:
            try:
                if not verify_with_pem(public_key_pem, pae, sig):
                    problems.append("DSSE signature verification failed")
            except ValueError as exc:
                problems.append(f"signature check failed: {exc}")

    # 2. Internal consistency: count and batch digest.
    if manifest.count != len(manifest.members):
        problems.append(
            f"count={manifest.count} does not equal len(members)={len(manifest.members)}"
        )
    recomputed = compute_batch_digest(manifest.members)
    if recomputed != manifest.batch_digest:
        problems.append(
            f"batch_digest mismatch: stored {manifest.batch_digest}, "
            f"recomputed {recomputed}"
        )
    if problems:
        return VerifyReport(
            VerifyStatus.INVALID, problems, members_total=len(manifest.members)
        )

    # 3. Every member's bytes, in this folder or at the named destination.
    try:
        dest = _resolve_verify_destination(manifest_path, dest_override, s3_client=s3_client)
        if isinstance(dest, LocalDirDestination):
            dest.max_blob_bytes = max_blob_bytes
    except DestinationError as exc:
        return VerifyReport(
            VerifyStatus.INCOMPLETE,
            [f"destination unavailable: {exc}"],
            members_total=len(manifest.members),
        )

    members_ok = 0
    missing = 0
    notes: list[str] = []
    flags: list[str] = []
    unsealed = 0
    for member in manifest.members:
        try:
            data = dest.get_blob(member.content_hash)
        except Exception as exc:  # noqa: BLE001 — S3 clients raise their own types
            problems.append(f"member unreadable: {member.capsule_id} ({type(exc).__name__})")
            continue
        if data is None:
            missing += 1
            problems.append(
                f"member missing at dest: {member.capsule_id} ({member.content_hash}), "
                f"looked in {dest.uri}"
            )
            continue
        actual_hash = "sha256:" + compute_sha256(data)
        if actual_hash != member.content_hash:
            problems.append(
                f"member content mismatch: {member.capsule_id} "
                f"expected {member.content_hash}, got {actual_hash}"
            )
            continue
        if len(data) != member.size:
            problems.append(
                f"member size mismatch: {member.capsule_id} "
                f"expected {member.size}, got {len(data)}"
            )
            continue
        members_ok += 1
        found = _member_findings(member.content_hash, data)
        if found.note is not None:
            notes.append(found.note)
        flags.extend(found.flags)
        unsealed += found.unsealed

    if missing and dest_override is None and not _is_same_folder(manifest.dest, dest.uri):
        problems.append(
            f"only the folder of the manifest was checked ({dest.uri}). The export was "
            "written to the destination the manifest records; to check that one instead "
            f"of this folder, add --dest {quote(manifest.dest)}"
        )
    status = VerifyStatus.VALID if not problems else VerifyStatus.INCOMPLETE
    return VerifyReport(
        status,
        problems,
        members_total=len(manifest.members),
        members_ok=members_ok,
        notes=notes,
        flags=flags,
        unsealed=unsealed,
        left_out=_left_out(manifest.extensions),
        read_from=dest.uri,
        linked=_linked_blobs(dest, manifest.members),
    )


def _is_same_folder(recorded: str, folder: str) -> bool:
    return "://" not in recorded and os.path.realpath(recorded) == os.path.realpath(folder)


def _linked_blobs(dest: ExportDestination, members: Sequence[ExportMember]) -> str | None:
    """What to say when a local folder's blobs are links to bytes it does not hold."""
    if not isinstance(dest, LocalDirDestination):
        return None
    blobs = [dest.root / blob_key(h) for h in sorted({m.content_hash for m in members})]
    links = [path for path in (dest.root / "objects", *blobs) if path.is_symlink()]
    if not links:
        return None
    return (
        f"read through a symbolic link: {links[0]} points to {os.path.realpath(links[0])}. "
        "This folder does not hold those bytes itself"
    )


def _resolve_verify_destination(
    manifest_path: Path,
    dest_override: str | None,
    *,
    s3_client: object | None,
) -> ExportDestination:
    """Where to read member bytes from during verification.

    The named override, else the folder the manifest file is in (the manifest is
    written at the destination root). The folder is not resolved: a linked
    manifest file does not move the check to where it points.
    """
    if dest_override is None:
        folder = manifest_path.parent.absolute()
        return LocalDirDestination(folder, uri=str(folder))
    if not dest_override:
        raise DestinationError("--dest is empty")
    return resolve_destination(dest_override, s3_client=s3_client)
