"""Capsule format migration: v0.1.x → v1.0.0.

Per ADR-0034 §6: the migrator copies the source capsule to the output path,
bumps all schema_version fields, and appends a migration_source lineage edge.
The source directory is never modified. A redaction proof is re-chained only if
its chain_hash checked out; any other is copied byte for byte.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CAPSULE_MANIFEST_NAMES,
    CapsuleEntryError,
    CapsuleLinkError,
    copy_capsule_tree,
    open_capsule_member_for_write,
    read_capsule_manifest_member,
    read_capsule_text,
    read_manifest_text,
    refuse_capsule_links,
    sha256_required_capsule_file,
)
from novafabric._capsule_incomplete import STRICT_STREAM_FILES, strict_append_refused
from novafabric._capsule_version import CAPSULE_SCHEMA_VERSION
from novafabric._decode_error import without_document
from novafabric.capsule._manifest_write import is_sealed
from novafabric.capsule._relist import RelistError, matching_entries, relist
from novafabric.capture._line_append import append_line
from novafabric.capture._ulid import new_ulid
from novafabric.lineage._types import LineageEdge

SOURCE_VERSION = CAPSULE_SCHEMA_VERSION  # what every writer stamps
TARGET_VERSION = "1.0.0"

_OPERATION = "a migration"

# YAML files inside a capsule directory that may carry schema_version
_YAML_FILES = frozenset({"capsule.yaml", "replay.yaml", "env.lock"})

# JSON files inside a capsule directory that may carry schema_version
_PROOF_FILE = "redaction-proof.json"
_JSON_FILES = frozenset({_PROOF_FILE, "manifest.json"})


@dataclass
class MigrationResult:
    source: Path
    output: Path
    files_updated: list[str]
    lineage_edge_id: str
    #: Set when the copy carries a seal that cannot verify it, or a redaction
    #: proof that was left at the source version.
    warning: str | None = None


_SEALED_WARNING = (
    "the source capsule is sealed, and its seal does not cover the migrated copy: "
    "`nova verify` on the copy will report modified evidence. Keep the source as the "
    "sealed record."
)
_PROOF_KEPT_WARNING = (
    "redaction-proof.json was copied unchanged, still at schema_version "
    f"{SOURCE_VERSION}: its chain_hash does not check out, or writing a new one would "
    "hide a repeated key or break a signature."
)


class CapsuleMigrationError(Exception):
    """Structured error from capsule migration.

    Carries field, rule, and spec_section so CLI callers can emit
    machine-readable errors via --json-errors (ADR-0034 §6).
    """

    def __init__(
        self,
        message: str,
        *,
        field: str | None = None,
        rule: str | None = None,
        spec_section: str | None = None,
    ) -> None:
        super().__init__(message)
        self.field = field
        self.rule = rule
        self.spec_section = spec_section

    def as_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"error": str(self)}
        if self.field is not None:
            d["field"] = self.field
        if self.rule is not None:
            d["rule"] = self.rule
        if self.spec_section is not None:
            d["spec_section"] = self.spec_section
        return d


class CapsuleMigrationLinkError(CapsuleMigrationError, CapsuleLinkError):
    """The source capsule holds a symbolic link; a migration never follows one.

    Following it would copy the link's target (anything the migrating user can
    read) into the migrated capsule as if it were capsule content. Nothing is
    written: a partial output directory is removed.
    """

    def __init__(self, message: str, *, links: tuple[str, ...] = ()) -> None:
        CapsuleMigrationError.__init__(
            self,
            message,
            rule="a capsule holds no symbolic links",
            spec_section="ADR-0034 §6",
        )
        self.links = links


def _can_rechain(path: Path) -> bool:
    """Whether a new chain_hash on this proof would hide nothing a check reports.

    Only a proof that matches its own chain_hash gets a new one: re-hashing any
    other would make an altered scan record look genuine. A repeated key (a
    rewrite drops all but the last) or a signature over the old hash also keep
    the file as it is.
    """
    from novafabric.capture.secrets import recompute_chain_hash  # noqa: PLC0415

    repeated: list[bool] = []

    def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        record = dict(pairs)
        repeated.append(len(record) != len(pairs))
        return record

    proof = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_pairs)
    if any(repeated) or proof.get("signature"):
        return False
    return bool(proof.get("chain_hash") == recompute_chain_hash(proof)["chain_hash"])


def _read_mapping(path: Path, loader: Callable[[str], Any]) -> dict[str, Any]:
    """Parse a capsule YAML or JSON file that must hold a mapping."""
    try:
        data = loader(
            read_capsule_manifest_member(path, operation=_OPERATION)
            if path.name in CAPSULE_MANIFEST_NAMES
            else read_capsule_text(path.parent, path.name, operation=_OPERATION)
        )
    except (OSError, ValueError, RecursionError, yaml.YAMLError, CapsuleEntryError) as exc:
        # ValueError covers bad JSON, non-UTF-8 bytes and over-long numbers.
        raise CapsuleMigrationError(
            f"{path.name} cannot be read: {exc}",
            field=path.name,
            rule="capsule files must be readable and well formed",
            spec_section="ADR-0034 §6",
        ) from without_document(exc)
    if not isinstance(data, dict):
        raise CapsuleMigrationError(
            f"{path.name} does not hold a mapping",
            field=path.name,
            rule="capsule files must hold a mapping",
            spec_section="ADR-0034 §6",
        )
    return data


class CapsuleMigrator:
    """Converts a v0.1.x capsule directory to v1.0.0.

    Usage::

        result = CapsuleMigrator().migrate(source=Path("my-run"), output=Path("my-run-v1"))
    """

    def migrate(self, source: Path, output: Path) -> MigrationResult:
        """Copy *source* to *output* and upgrade all schema_version fields."""
        self._validate_source(source)

        if output.exists():
            raise CapsuleMigrationError(
                f"Output path already exists: {output}",
                rule="output must not exist before migration",
                spec_section="ADR-0034 §6",
            )

        # The source is never modified, so the copy cannot be made inside it.
        if output.resolve().is_relative_to(source.resolve()):
            raise CapsuleMigrationError(
                f"Output path is inside the source capsule: {output}",
                rule="output must be outside the source capsule",
                spec_section="ADR-0034 §6",
            )

        # Never shutil.copytree: it follows links, so inputs/x -> ~/.ssh/id_rsa
        # copied the key into the output as a capsule file. Any link refuses.
        # On a refusal copy_capsule_tree removes the partial output it made
        # itself; a refusal before it created *output* (the source listing) must
        # not touch a directory another process created since the check above,
        # so nothing here removes anything until the copy has returned.
        copy_capsule_tree(source, output, operation=_OPERATION, error=CapsuleMigrationLinkError)
        try:
            # The files of the copy that are as capsule.yaml lists them, asked before
            # any is rewritten: only those are listed again.
            listed = matching_entries(output)
            new_log = not os.path.lexists(output / "lineage.jsonl")
            files_updated, proof_kept = self._bump_versions(output)
            edge_id = self._write_migration_edge(source, output)
            relist(output, listed, created=["lineage.jsonl"] if new_log else [])
        except RelistError as exc:
            shutil.rmtree(output, ignore_errors=True)
            raise CapsuleMigrationError(
                f"evidence_digests of the copy could not be updated: {exc}",
                field="capsule.yaml/evidence_digests",
                rule="the copy must list the files the migration rewrote",
                spec_section="ADR-0034 §6",
            ) from exc
        except BaseException:
            # Never leave a half-built output: a re-run would find it and refuse.
            shutil.rmtree(output, ignore_errors=True)
            raise

        return MigrationResult(
            source=source,
            output=output,
            files_updated=files_updated,
            lineage_edge_id=edge_id,
            warning=" ".join(
                text
                for text, applies in (
                    (_SEALED_WARNING, is_sealed(source)),
                    (_PROOF_KEPT_WARNING, proof_kept),
                )
                if applies
            )
            or None,
        )

    def _bump_versions(self, output: Path) -> tuple[list[str], bool]:
        """Bump every file; also say whether the redaction proof was left as it was."""
        files_updated: list[str] = []
        proof_kept = False

        for name in _YAML_FILES:
            path = output / name
            if path.exists() and self._bump_yaml_version(path):
                files_updated.append(name)

        for name in _JSON_FILES:
            path = output / name
            if not path.exists():
                continue
            if name == _PROOF_FILE:
                data = _read_mapping(path, json.loads)
                if data.get("schema_version") == SOURCE_VERSION and not _can_rechain(path):
                    proof_kept = True
                    continue
            if self._bump_json_version(path):
                files_updated.append(name)

        for jsonl_path in sorted(output.glob("*.jsonl")):
            if self._bump_jsonl_versions(jsonl_path):
                files_updated.append(jsonl_path.name)
        return files_updated, proof_kept

    # ── Validation ────────────────────────────────────────────────────────────

    def _validate_source(self, source: Path) -> None:
        if not source.exists():
            raise CapsuleMigrationError(
                f"Source capsule not found: {source}",
                rule="source path must exist",
                spec_section="ADR-0034 §6",
            )
        if not source.is_dir():
            raise CapsuleMigrationError(
                f"Source must be a capsule directory (tarballs not yet supported): {source}",
                rule="source must be a directory",
                spec_section="ADR-0034 §6",
            )
        # Before reading anything: capsule.yaml itself may be a planted link.
        refuse_capsule_links(source, operation=_OPERATION, error=CapsuleMigrationLinkError)
        capsule_yaml = source / "capsule.yaml"
        if not capsule_yaml.exists():
            raise CapsuleMigrationError(
                f"No capsule.yaml found in {source}",
                field="capsule.yaml",
                rule="capsule directory must contain capsule.yaml",
                spec_section="Run Capsule v1 spec §Structure",
            )
        data = _read_mapping(capsule_yaml, _bounded_yaml.safe_load)
        version = data.get("schema_version", "")
        if version == TARGET_VERSION:
            raise CapsuleMigrationError(
                f"Capsule is already at schema_version {TARGET_VERSION}",
                field="capsule.yaml/schema_version",
                rule=f"source schema_version must be {SOURCE_VERSION}",
                spec_section="ADR-0034 §6",
            )
        if version != SOURCE_VERSION:
            # Only the 0.1.0 -> 1.0.0 mapping exists. Accepting any 0.1.x bumped
            # nothing for a later one yet recorded a 0.1.0 -> 1.0.0 edge and
            # reported success (review storage-backup-06).
            raise CapsuleMigrationError(
                f"Unsupported source schema_version '{version}': only "
                f"{SOURCE_VERSION} can be migrated to {TARGET_VERSION}",
                field="capsule.yaml/schema_version",
                rule=f"source schema_version must be {SOURCE_VERSION}",
                spec_section="ADR-0034 §6",
            )
        # A stream whose reader rejects a line that is not JSON must not end in
        # a partial record: the migration would carry it into the output, where
        # the next append is refused. Checked before anything is copied.
        for name in STRICT_STREAM_FILES:
            if strict_append_refused(source, name):
                raise CapsuleMigrationError(
                    f"{name}: the last line is a partial record (an earlier append was "
                    "cut short) or cannot be checked; remove that line (nova validate "
                    "shows it) and migrate again",
                    field=name,
                    rule="a strict capsule stream must not end in a partial record",
                    spec_section="ADR-0034 §6",
                )

    # ── Per-format bumpers ────────────────────────────────────────────────────

    def _bump_yaml_version(self, path: Path) -> bool:
        data = _read_mapping(path, _bounded_yaml.safe_load)
        if data.get("schema_version") != SOURCE_VERSION:
            return False
        data["schema_version"] = TARGET_VERSION
        with open(path, "w") as f:
            yaml.safe_dump(data, f, default_flow_style=False, sort_keys=False, allow_unicode=True)
        return True

    def _bump_json_version(self, path: Path) -> bool:
        data = _read_mapping(path, json.loads)
        if data.get("schema_version") != SOURCE_VERSION:
            return False
        data["schema_version"] = TARGET_VERSION
        if path.name == _PROOF_FILE:
            from novafabric.capture.secrets import recompute_chain_hash  # noqa: PLC0415

            data = recompute_chain_hash(data)
        with open(path, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        return True

    def _bump_jsonl_versions(self, path: Path) -> bool:
        # Split on "\n" only and keep the original final terminator: a stream
        # ending in a partial record keeps it unterminated, so it is still
        # reported (and refused by a strict append) rather than turned into a
        # whole garbage line. surrogateescape keeps undecodable bytes as they are.
        # Untouched lines are kept byte for byte; a line whose schema_version is
        # bumped is re-serialized (json.dumps), so its spacing, a trailing "\r"
        # and any invalid UTF-8 inside it are not kept exactly.
        raw = path.read_bytes().decode("utf-8", "surrogateescape")
        lines = raw.split("\n")
        updated = False
        new_lines: list[str] = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                new_lines.append(line)
                continue
            try:
                record = json.loads(stripped)
            except (ValueError, RecursionError):
                new_lines.append(line)
                continue
            if isinstance(record, dict) and record.get("schema_version") == SOURCE_VERSION:
                record["schema_version"] = TARGET_VERSION
                new_lines.append(json.dumps(record, separators=(",", ":")))
                updated = True
            else:
                new_lines.append(line)
        if updated:
            path.write_bytes("\n".join(new_lines).encode("utf-8", "surrogateescape"))
        return updated

    # ── Lineage edge ──────────────────────────────────────────────────────────

    def _write_migration_edge(self, source: Path, output: Path) -> str:
        capsule_yaml = output / "capsule.yaml"
        capsule = _bounded_yaml.safe_load(read_manifest_text(capsule_yaml))
        run_id: str = (capsule or {}).get("run_id", new_ulid())

        # Both endpoints are the same run in two formats (ADR-0034 §6). The source
        # is identified by run id plus a digest of its capsule.yaml, never by a
        # filesystem path: a path is operator layout, not evidence. The edge is
        # written after the JSONL bump, so it carries the target version itself.
        source_digest = "sha256:" + str(
            sha256_required_capsule_file(source, "capsule.yaml", operation=_OPERATION)
        )
        edge = LineageEdge(
            edge_type="migration_source",
            source={"kind": "run", "run_id": run_id, "schema_version": SOURCE_VERSION},
            target={"kind": "run", "run_id": run_id, "schema_version": TARGET_VERSION},
            confidence="declared",
            capsule_run_id=run_id,
            schema_version=TARGET_VERSION,
            facets={
                "from_schema_version": SOURCE_VERSION,
                "source_capsule_sha256": source_digest,
            },
        )

        lineage_path = output / "lineage.jsonl"
        line = (json.dumps(edge.as_dict(), separators=(",", ":")) + "\n").encode()
        with open_capsule_member_for_write(lineage_path, mode="a", operation=_OPERATION) as f:
            # Never through a link; a failed write leaves no partial line, and a
            # lineage.jsonl ending in a partial record is refused (strict).
            append_line(f, line, strict=True, name="lineage.jsonl", path=lineage_path)

        # Ensure capsule.yaml references lineage.jsonl
        if not (capsule or {}).get("lineage_ref"):
            capsule["lineage_ref"] = "lineage.jsonl"
            with open(capsule_yaml, "w") as f:
                yaml.safe_dump(
                    capsule, f, default_flow_style=False, sort_keys=False, allow_unicode=True
                )

        return edge.edge_id
