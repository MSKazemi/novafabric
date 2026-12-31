"""A signed index of which runs were sampled for review, and their Evidence Bundles.

The index is an in-toto Statement in a DSSE envelope. It names each bundle by digest and
repeats four fields of each run's signed ``capsule.yaml`` (when it ran and how it was
captured), so it adds no artifact format and no prompt, response or tool content. A reviewer needs
the index, the bundles and a public key obtained from the signer: no server, database or
network.

The population is what the exporter listed. Nothing here can show that the list is whole.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import zipfile
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, BinaryIO, Final

import yaml

from novafabric import _bounded_yaml
from novafabric._command_line import nova_command
from novafabric.evidence.bundle_verify import (
    ARCHIVE_OPEN_ERRORS,
    DEFAULT_MAX_MEMBERS,
    DEFAULT_MAX_UNCOMPRESSED_BYTES,
    BundleArchiveError,
    BundleVerification,
    TrustedKeysError,
    read_member,
    verify_bundle_archive,
)
from novafabric.evidence.completeness import recorded_capture_level
from novafabric.evidence.intoto import INTOTO_STATEMENT_TYPE, dsse_sign, dsse_verify
from novafabric.evidence.signing import verify_with_pem

PREDICATE_SAMPLE_INDEX = "https://novafabric.ai/audit-sample-index/v0"
#: Order the population by sha256(seed NUL run_id) and take the first N.
ALGORITHM = "sha256-rank-v1"
_CONTROL_ID = re.compile(r"[A-F]\d{3}(\.\d+)?")
#: A capture mode or level is a short name. Other text in the field is not repeated.
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
#: The signed capsule has no such field. Native captures record no capture level today.
NOT_RECORDED: Final = "not recorded"
#: It has the field, but not a time or a short name in it.
NOT_USABLE: Final = "recorded, but not usable"
_MAX_CAPSULE_YAML_BYTES: Final = 16 * 1024 * 1024
_UNREADABLE: tuple[type[BaseException], ...] = (*ARCHIVE_OPEN_ERRORS, BundleArchiveError)

#: Signed with the index, so the limits travel with the claim.
DOES_NOT_PROVE = (
    "that any control is met, or anything about an AIUC accreditation or endorsement",
    "that the population is every run that happened: the exporter listed it",
    "that the sample is representative, or that the seed was not chosen to fit it",
    "that a bundle's capture is complete, or which model really answered",
    "that the export was authorized, or that the runs belong to one tenant",
    "when it was signed: created_at is the signer's own clock",
)


class SampleStatus(str, Enum):
    VALID = "VALID"
    INVALID_SEAL = "INVALID_SEAL"
    UNSIGNED = "UNSIGNED"
    #: The index names a bundle that was not supplied, or that lacks the run.
    MISSING = "MISSING"
    INCOMPLETE = "INCOMPLETE"
    UNVERIFIABLE = "UNVERIFIABLE"
    #: The index records no bundle for the run.
    NOT_OBSERVED = "NOT_OBSERVED"


class SampleIndexError(ValueError):
    """An index cannot be built, or cannot be trusted at all."""


@dataclass(frozen=True)
class SampleResult:
    run_id: str
    bundle: str | None
    status: SampleStatus
    reason: str
    #: What the run's signed capsule records, when the index repeats it and the run is VALID;
    #: otherwise ``None``: for any other status nothing compared it with the capsule.
    recorded: dict[str, str] | None = None


@dataclass(frozen=True)
class SampleReport:
    index: dict[str, Any]
    results: list[SampleResult]
    #: Faults of the index itself, which no per-run status can express.
    problems: list[str]

    @property
    def ok(self) -> bool:
        return (
            not self.problems
            and bool(self.results)
            and all(r.status is SampleStatus.VALID for r in self.results)
        )


def select_seeded(population: Sequence[str], *, size: int, seed: str) -> list[str]:
    """*size* run ids from *population*; the order the ids are listed in does not matter."""
    if not 1 <= size <= len(population):
        raise SampleIndexError(f"sample size must be 1 to {len(population)}, not {size}")
    ranked = sorted(population, key=lambda r: hashlib.sha256(f"{seed}\0{r}".encode()).digest())
    return ranked[:size]


def _digest(handle: BinaryIO) -> str:
    digest = hashlib.sha256()
    while chunk := handle.read(1 << 20):
        digest.update(chunk)
    return digest.hexdigest()


def _verify_bundle(
    handle: BinaryIO, keys: Sequence[bytes]
) -> tuple[BundleVerification, dict[str, dict[str, str]]]:
    """The verdict on a bundle, and each signed run's :func:`_recorded` fields.

    Give the handle the digest was taken from, so both see the same file. The fields are
    empty when the bundle does not verify: nothing in it is then signed text.
    """
    with zipfile.ZipFile(handle) as zf:
        outcome = verify_bundle_archive(
            zf,
            trusted_public_pems=keys,
            max_uncompressed_bytes=DEFAULT_MAX_UNCOMPRESSED_BYTES,
            max_members=DEFAULT_MAX_MEMBERS,
        )
        if not outcome.ok:
            return outcome, {}
        signed = outcome.signatures
        recorded = {}
        for run_id in signed.signed_run_ids:
            own = f"run-capsule/{run_id}/"
            prefix = own if own in signed.capsule_copies else "run-capsule/"
            recorded[run_id] = _recorded(zf, f"{prefix}capsule.yaml")
        return outcome, recorded


def _recorded(zf: zipfile.ZipFile, member: str) -> dict[str, str]:
    """When the run was, and how it was captured, as its ``capsule.yaml`` says.

    The run statement signs that file with the rest of the capsule copy. Its other fields can
    hold anything the workload wrote, so only a time or a short name is repeated.
    """
    try:
        if zf.getinfo(member).file_size > _MAX_CAPSULE_YAML_BYTES:
            raise ValueError("too large")
        manifest = _bounded_yaml.safe_load_capsule(read_member(zf, member))
    except (KeyError, ValueError, RecursionError, yaml.YAMLError):
        manifest = None
    if not isinstance(manifest, dict):
        return dict.fromkeys(
            ("started_at", "finished_at", "capture_mode", "capture_level"), NOT_USABLE
        )
    return {
        "started_at": _time(manifest.get("created_at")),
        "finished_at": _time(manifest.get("finished_at")),
        "capture_mode": _name(manifest.get("capture_mode")),
        "capture_level": _name(recorded_capture_level(manifest)),
    }


def _time(value: object) -> str:
    if value is None:
        return NOT_RECORDED
    try:
        return datetime.fromisoformat(str(value)).isoformat()
    except ValueError:
        return NOT_USABLE


def _name(value: object) -> str:
    if value is None:
        return NOT_RECORDED
    return value if isinstance(value, str) and _NAME.fullmatch(value) else NOT_USABLE


def _repeated(values: Sequence[str]) -> list[str]:
    return sorted(v for v, n in Counter(values).items() if n > 1)


def build_sample_index(
    population: Sequence[str],
    bundles: Sequence[Path],
    signer: Any,
    *,
    now: datetime,
    size: int | None = None,
    seed: str | None = None,
    selected: Sequence[str] = (),
    controls: Sequence[str] = (),
    control_release: str | None = None,
) -> dict[str, Any]:
    """A signed DSSE envelope indexing a sample of *population* and its bundles.

    Give either *size* and *seed*, or *selected*. A sampled run no bundle covers is
    listed without one; it is never replaced by another run.

    Each bundle's signer is checked against the operator's evidence trust list, and
    ``signer_trust`` records the result.

    Raises:
        SampleIndexError: the input is ambiguous, a bundle does not verify or is signed by a
            key outside the trust list, or the configured trust list cannot be used.
    """
    if not population or (dup := _repeated(population)):
        raise SampleIndexError(
            f"population lists a run twice: {dup[0]}" if population else "population is empty"
        )
    if selected:
        if size is not None or seed is not None:
            raise SampleIndexError("give --select or --size with --seed, not both")
        if _repeated(selected) or not set(selected) <= set(population):
            raise SampleIndexError("selected runs must be listed once, and be in the population")
        chosen = list(selected)
        method: dict[str, Any] = {"kind": "manual"}
    else:
        if size is None or not seed:
            raise SampleIndexError("give --select, or both --size and --seed")
        chosen = select_seeded(population, size=size, seed=seed)
        method = {"kind": "seeded", "algorithm": ALGORITHM, "seed": seed, "size": size}
    if bad := [c for c in controls if not _CONTROL_ID.fullmatch(c)]:
        raise SampleIndexError(f"not an AIUC-1 control ID: {bad[0]!r}")
    if bool(controls) != bool(control_release):
        raise SampleIndexError("control IDs and their release go together")
    if dup := _repeated([p.name for p in bundles]):
        raise SampleIndexError(f"two bundles are named {dup[0]}")

    # Here, as the incident handover does: importing the CLI does not load the serve package.
    from novafabric.serve.evidence_verify import evidence_trust_anchors  # noqa: PLC0415

    try:
        anchors = evidence_trust_anchors()
    except TrustedKeysError as exc:
        raise SampleIndexError(str(exc)) from exc

    by_run: dict[str, dict[str, Any]] = {}
    recorded: dict[str, dict[str, str]] = {}
    for path in bundles:
        try:
            with path.open("rb") as handle:
                digest = _digest(handle)
                outcome, fields = _verify_bundle(handle, anchors)
        except _UNREADABLE as exc:
            raise SampleIndexError(f"{path.name} is not a readable Evidence Bundle") from exc
        if outcome.signatures.signer_not_trusted:
            raise SampleIndexError(
                f"{path.name} is signed by a key that is not in the evidence trust list"
            )
        if not outcome.ok:
            raise SampleIndexError(
                f"{path.name} does not verify; "
                f"run `{nova_command('nova verify', path)}` to see why"
            )
        held = set(outcome.signatures.signed_run_ids) & set(chosen)
        if not held:
            raise SampleIndexError(f"{path.name} holds no sampled run")
        for run_id in held:
            if run_id in by_run:
                raise SampleIndexError(f"two bundles hold run {run_id}")
            by_run[run_id] = {
                "bundle": path.name,
                "sha256": digest,
                "signer_trust": outcome.signer_trust,
            }
            recorded[run_id] = fields[run_id]

    samples = [
        # Without a bundle no signed capsule was read, so there is nothing to repeat.
        {
            "run_id": r,
            **by_run.get(r, {"bundle": None, "sha256": None}),
            "recorded": recorded.get(r),
        }
        for r in chosen
    ]
    predicate: dict[str, Any] = {
        "created_at": now.isoformat(),
        "selection": method,
        "population": sorted(population),
        "counts": {
            "population": len(population),
            "selected": len(chosen),
            "omitted": len(population) - len(chosen),
            "with_bundle": len(by_run),
            "without_bundle": len(chosen) - len(by_run),
        },
        "samples": samples,
        "does_not_prove": list(DOES_NOT_PROVE),
    }
    if controls:
        predicate["controls"] = {
            "framework": "AIUC-1",
            "release": control_release,
            "ids": sorted(set(controls)),
        }
    # In sample order, so that the order the bundles were given in does not show.
    in_sample = {s["bundle"]: s["sha256"] for s in samples if s["bundle"] is not None}
    subjects = [{"name": n, "digest": {"sha256": d}} for n, d in in_sample.items()]
    return dsse_sign(
        {
            "_type": INTOTO_STATEMENT_TYPE,
            "subject": subjects,
            "predicateType": PREDICATE_SAMPLE_INDEX,
            "predicate": predicate,
        },
        signer,
    )


def _selection_problems(predicate: dict[str, Any]) -> list[str]:
    """Why the signed sample is not what the signed method and population give."""
    population = predicate["population"]
    chosen = [s["run_id"] for s in predicate["samples"]]
    problems = []
    if _repeated(population) or _repeated(chosen):
        problems.append("a run is listed twice")
    if not set(chosen) <= set(population):
        problems.append("a sampled run is not in the population")
    method = predicate["selection"]
    if method["kind"] == "seeded":
        if method["algorithm"] != ALGORITHM:
            problems.append(f"unknown selection algorithm {method['algorithm']!r}")
        elif chosen != select_seeded(population, size=method["size"], seed=method["seed"]):
            problems.append("the sample is not what the seed and population give")
    elif method["kind"] != "manual":
        problems.append(f"unknown selection kind {method['kind']!r}")
    counts = predicate["counts"]
    with_bundle = sum(s["bundle"] is not None for s in predicate["samples"])
    if counts != {
        "population": len(population),
        "selected": len(chosen),
        "omitted": len(population) - len(chosen),
        "with_bundle": with_bundle,
        "without_bundle": len(chosen) - with_bundle,
    }:
        problems.append("the counts do not match the lists")
    return problems


def _sample_status(
    entry: dict[str, Any], bundle_dir: Path, keys: Sequence[bytes]
) -> tuple[SampleStatus, str]:
    name = entry["bundle"]
    if name is None:
        return SampleStatus.NOT_OBSERVED, "the index records no bundle for this run"
    # The name comes from the index, so it may only pick a file inside bundle_dir.
    if Path(name).name != name:
        return SampleStatus.UNVERIFIABLE, "bundle name is not a plain file name"
    path = bundle_dir / name
    if not path.is_file():
        return SampleStatus.MISSING, "bundle file not supplied"
    try:
        with path.open("rb") as handle:
            if _digest(handle) != entry["sha256"]:
                return SampleStatus.INVALID_SEAL, "bundle bytes differ from the indexed digest"
            outcome, fields = _verify_bundle(handle, keys)
    except _UNREADABLE:
        return SampleStatus.UNVERIFIABLE, "not a readable Evidence Bundle"
    signatures = outcome.signatures
    if signatures.attestations_checked == 0 and not signatures.bad_signatures:
        return SampleStatus.UNSIGNED, "no signed attestation"
    if signatures.signer_not_trusted:
        return SampleStatus.UNVERIFIABLE, "signed by a key that was not pinned"
    if not outcome.signed_content_ok or outcome.member_problems:
        return SampleStatus.INVALID_SEAL, "bundle verification failed"
    if entry["run_id"] not in signatures.signed_run_ids:
        return SampleStatus.MISSING, "the bundle does not hold this run"
    if outcome.incomplete_captures:
        return SampleStatus.INCOMPLETE, "the capture stopped part way"
    if not outcome.members_signed:
        return SampleStatus.UNVERIFIABLE, "some bundle files are not signed"
    claimed = entry.get("recorded")
    if claimed is not None and claimed != fields[entry["run_id"]]:
        return SampleStatus.INVALID_SEAL, "the index differs from what the signed capsule records"
    return SampleStatus.VALID, "seal verifies under a pinned key"


def verify_sample_index(
    envelope: object,
    bundle_dir: Path,
    *,
    public_pem: bytes,
    bundle_pems: Sequence[bytes] = (),
) -> SampleReport:
    """Check an index under *public_pem*, then each sampled bundle.

    Bundles must be signed by one of *bundle_pems*, or by *public_pem* when none is given.

    Raises:
        SampleIndexError: the index is not signed by *public_pem*, or is not an index.
    """
    try:
        if not isinstance(envelope, dict):
            raise ValueError("not a DSSE envelope")
        statement = dsse_verify(
            envelope, lambda pae, sig: verify_with_pem(public_pem, pae, sig)
        )
        # dsse_verify signs over the payload type it is given, so check the type as well.
        if statement["predicateType"] != PREDICATE_SAMPLE_INDEX:
            raise ValueError("not an audit sample index")
        predicate = statement["predicate"]
        problems = _selection_problems(predicate)
        keys = list(bundle_pems) or [public_pem]
        results = []
        for e in predicate["samples"]:
            status, reason = _sample_status(e, bundle_dir, keys)
            # Only a VALID run's fields were compared with its signed capsule.
            recorded = e.get("recorded") if status is SampleStatus.VALID else None
            results.append(SampleResult(e["run_id"], e["bundle"], status, reason, recorded))
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        raise SampleIndexError(f"the sample index is not valid: {exc}") from exc
    return SampleReport(index=predicate, results=results, problems=problems)


def decode_predicate(envelope: dict[str, Any]) -> dict[str, Any]:
    """The predicate of an envelope this process just built (no signature check)."""
    predicate: dict[str, Any] = json.loads(base64.b64decode(envelope["payload"]))["predicate"]
    return predicate
