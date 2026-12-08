"""Offline advisory snapshot for the air-gap bundle (ADR-0249 D4).

A snapshot lists, for each pinned package of a dependency closure, the OSV
advisories known when the snapshot was built. ``nova doctor --check-cves``
compares it with the packages installed here, without any network access.

The answer is only as current as the snapshot: an advisory published after
``snapshot_at`` is not in it. Every report carries that date so it is never
read as a live result.

A snapshot is plain JSON and is not signed on its own. Carrying it as a signed
air-gap bundle member is planned (ADR-0249 D4); until then, move it with the same
care as any other input to an isolated host.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, field_validator

SCHEMA = "novafabric-advisory-snapshot/0.1"
#: Any 0.x snapshot loads: minor versions only add optional fields.
SCHEMA_FAMILY = "novafabric-advisory-snapshot/0."
#: Largest snapshot read. A closure of ~200 packages is well under 1 MiB.
MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024

_SEPARATORS = re.compile(r"[-_.]+")


class AdvisorySnapshotError(Exception):
    """A snapshot is missing, too large, or not a valid snapshot."""


def normalize_name(name: str) -> str:
    """A distribution name as PEP 503 compares it (``Zope.Interface`` → ``zope-interface``)."""
    return _SEPARATORS.sub("-", name).lower()


class Advisory(BaseModel):
    """One OSV advisory as the snapshot recorded it."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    id: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    summary: str = ""
    #: ``CRITICAL``, ``HIGH``, ``MODERATE``, ``LOW`` or ``UNKNOWN`` when OSV gave none.
    severity: str = "UNKNOWN"
    #: Versions of this package that OSV lists as fixed.
    fixed_in: list[str] = Field(default_factory=list)


class SnapshotPackage(BaseModel):
    """One pinned package and the advisories that applied to that exact version."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    advisories: list[Advisory] = Field(default_factory=list)


class AdvisorySnapshot(BaseModel):
    """The whole snapshot file."""

    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)

    schema_id: str = Field(alias="schema")
    source: str = Field(min_length=1)
    ecosystem: Literal["PyPI"]
    snapshot_at: AwareDatetime
    packages: list[SnapshotPackage]

    @field_validator("schema_id")
    @classmethod
    def _known_schema(cls, value: str) -> str:
        if not value.startswith(SCHEMA_FAMILY):
            raise ValueError(f"unsupported snapshot schema {value!r}; this reader takes {SCHEMA}")
        return value

    @field_validator("packages")
    @classmethod
    def _one_entry_per_pin(cls, value: list[SnapshotPackage]) -> list[SnapshotPackage]:
        seen: set[tuple[str, str]] = set()
        for package in value:
            key = (normalize_name(package.name), package.version)
            if key in seen:
                raise ValueError(f"{package.name}=={package.version} is listed twice")
            seen.add(key)
        return value


def load_snapshot(path: Path) -> AdvisorySnapshot:
    """Read and validate a snapshot file, or raise :class:`AdvisorySnapshotError`."""
    try:
        if not path.exists():
            raise AdvisorySnapshotError(f"no advisory snapshot at {path}")
        if not path.is_file():
            raise AdvisorySnapshotError(f"{path} is not a regular file")
        size = path.stat().st_size
        if size > MAX_SNAPSHOT_BYTES:
            raise AdvisorySnapshotError(
                f"{path} is {size} bytes, larger than the {MAX_SNAPSHOT_BYTES}-byte limit"
            )
        raw = path.read_bytes()[: MAX_SNAPSHOT_BYTES + 1]
    except OSError as exc:
        raise AdvisorySnapshotError(f"cannot read {path}: {exc.strerror or exc}") from exc
    if len(raw) > MAX_SNAPSHOT_BYTES:  # it grew after the size check
        raise AdvisorySnapshotError(f"{path} is larger than the {MAX_SNAPSHOT_BYTES}-byte limit")
    try:
        doc = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AdvisorySnapshotError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise AdvisorySnapshotError(f"{path} must hold a JSON object")
    try:
        return AdvisorySnapshot.model_validate(doc)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or '(top)'}: {err['msg']}"
            for err in exc.errors()
        )
        raise AdvisorySnapshotError(f"{path} is not a valid advisory snapshot: {problems}") from exc


@dataclass(frozen=True)
class AffectedPackage:
    """An installed package with at least one advisory in the snapshot."""

    name: str
    version: str
    advisories: tuple[Advisory, ...]


@dataclass(frozen=True)
class UncoveredPackage:
    """An installed package the snapshot says nothing about, at this version."""

    name: str
    version: str
    #: The versions of this package the snapshot does cover (empty: none at all).
    snapshot_versions: tuple[str, ...]


@dataclass(frozen=True)
class CveReport:
    snapshot_at: dt.datetime
    source: str
    affected: tuple[AffectedPackage, ...]
    #: Installed packages the snapshot covers with no advisory.
    clean: int
    uncovered: tuple[UncoveredPackage, ...]


def check_installed(snapshot: AdvisorySnapshot, installed: Iterable[tuple[str, str]]) -> CveReport:
    """Compare installed ``(name, version)`` pairs with the snapshot.

    Versions are compared as written: the snapshot is built from the same pins
    that are installed, so they match exactly. A package installed at a version
    the snapshot did not record is *uncovered*, never clean.
    """
    by_pin = {(normalize_name(p.name), p.version): p for p in snapshot.packages}
    versions: dict[str, list[str]] = {}
    for package in snapshot.packages:
        versions.setdefault(normalize_name(package.name), []).append(package.version)

    affected: list[AffectedPackage] = []
    uncovered: list[UncoveredPackage] = []
    clean = 0
    for name, version in sorted({(normalize_name(n), v) for n, v in installed}):
        entry = by_pin.get((name, version))
        if entry is None:
            uncovered.append(UncoveredPackage(name, version, tuple(sorted(versions.get(name, [])))))
        elif entry.advisories:
            affected.append(AffectedPackage(name, version, tuple(entry.advisories)))
        else:
            clean += 1
    return CveReport(
        snapshot_at=snapshot.snapshot_at,
        source=snapshot.source,
        affected=tuple(affected),
        clean=clean,
        uncovered=tuple(uncovered),
    )


def installed_distributions() -> list[tuple[str, str]]:
    """``(name, version)`` for every distribution in this interpreter's environment."""
    from importlib import metadata

    found: set[tuple[str, str]] = set()
    for dist in metadata.distributions():
        name = dist.metadata.get("Name")
        if name and dist.version:
            found.add((normalize_name(name), dist.version))
    return sorted(found)
