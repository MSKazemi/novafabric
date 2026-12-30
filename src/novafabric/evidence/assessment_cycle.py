"""Compare the evidence of two assessment cycles of one agent system (experimental).

A *cycle manifest* is what an operator declares about one assessment period: scope,
the pinned standard version and control-map revision, inventories, evaluation
results, and the digests of the Evidence Bundles behind them. :func:`sign_cycle`
signs it; :func:`diff_cycles` verifies **both** cycles (every signature, then every
referenced bundle and that its runs fall inside the cycle's period) before it compares
anything, and raises instead of returning a partial comparison.

The comparison is internal. It is not an audit, a test by a third party or a
certification, and the inventories are the signer's declarations: they are not
derived from the bundles. Only an evaluation result's ``run_id`` is checked
against the runs the bundles sign. A run whose signed capsule names a system
(``system_id``) has to name the cycle's; one that names none is listed as unknown.
That name is a declaration too, made by whoever captured the run.

``None`` means "not known" throughout and is reported as an uncertainty, never as
"unchanged". Controls appear as identifiers only.
"""

from __future__ import annotations

import binascii
import hashlib
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Final, Literal

import yaml
from cryptography.exceptions import UnsupportedAlgorithm
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, model_validator

from novafabric._bounded_yaml import safe_load_capsule
from novafabric._oneline import visible
from novafabric.evidence.bundle import CURATION_FILENAME
from novafabric.evidence.bundle_verify import (
    ARCHIVE_OPEN_ERRORS,
    DEFAULT_MAX_MEMBERS,
    DEFAULT_MAX_UNCOMPRESSED_BYTES,
    MAX_MANIFEST_BYTES,
    MEMBER_READ_ERRORS,
    BundleArchiveError,
    BundleVerification,
    read_member,
    verify_bundle_archive,
)
from novafabric.evidence.intoto import (
    DSSE_PAYLOAD_TYPE,
    INTOTO_STATEMENT_TYPE,
    dsse_sign,
    dsse_verify,
)
from novafabric.evidence.selection import CURATED_NOTE
from novafabric.evidence.signing import LocalSigner, verify_with_pem

PREDICATE_ASSESSMENT_CYCLE = "https://novafabric.io/assessment-cycle/v0"
#: Upper bound on the base64 payload of a signed cycle manifest.
MAX_PAYLOAD_CHARS = 16 * 1024 * 1024
#: Upper bound on the signatures of one cycle envelope; each one is checked.
MAX_SIGNATURES = 16
#: Periods may be written to the second (``23:59:59Z``, then ``00:00:00Z``).
_ADJOINING = timedelta(seconds=1)

Name = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$")]
#: Identifier shape only, so criteria prose cannot be pasted where an ID belongs.
ControlId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")]
Digest = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
Outcome = Literal["pass", "fail", "error", "not_run"]

_FAILED = ("fail", "error")


class AssessmentCycleError(ValueError):
    """A cycle could not be verified, or the two cycles cannot be compared."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AgentRecord(_Strict):
    permissions: tuple[Name, ...] | None = None
    model: Name | None = None
    deployment_digest: Digest | None = None


class EvaluationResult(_Strict):
    suite_revision: Name
    outcome: Outcome
    source: Literal["internal", "third_party"] = "internal"
    run_id: Name | None = None


class Remediation(_Strict):
    case_id: Name
    status: Literal["open", "closed"]


class CycleManifest(_Strict):
    """What an operator declares about one assessment period."""

    schema_version: Literal["assessment-cycle/0.1"] = "assessment-cycle/0.1"
    cycle_id: Name
    system_id: Name
    period_start: AwareDatetime
    period_end: AwareDatetime
    standard_id: ControlId
    standard_version: ControlId
    control_map_revision: ControlId
    bundles: tuple[Digest, ...] = Field(..., min_length=1, max_length=1000)
    agents: dict[Name, AgentRecord] | None = None
    tools: dict[Name, Digest | None] | None = None
    policies: dict[Name, Digest | None] | None = None
    evaluations: dict[Name, EvaluationResult] | None = None
    approvals: dict[Name, Digest | None] | None = None
    remediations: dict[Name, Remediation] | None = None
    controls: dict[ControlId, Literal["covered", "missing", "unknown"]] | None = None
    third_party_reports: dict[Name, Digest | None] | None = None
    expected_third_party_reports: tuple[Name, ...] = ()
    declared_unknown: tuple[Name, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> CycleManifest:
        if self.period_end < self.period_start:
            raise ValueError("period_end is before period_start")
        if len(set(self.bundles)) != len(self.bundles):
            raise ValueError("a bundle digest is listed twice")
        return self


class Finding(_Strict):
    section: str
    item: str
    kind: str
    detail: str = ""


class CycleDiff(_Strict):
    """The verified comparison of two cycles."""

    system_id: str
    previous_cycle: str
    current_cycle: str
    previous_standard: str
    current_standard: str
    changes: tuple[Finding, ...]
    gaps: tuple[Finding, ...]
    uncertainties: tuple[Finding, ...]
    inventory_basis: Literal["signer_declared"] = "signer_declared"
    external_assurance: Literal["none"] = "none"

    @property
    def equivalent(self) -> bool:
        """True only with no change, no gap and nothing unknown."""
        return not (self.changes or self.gaps or self.uncertainties)

    def render_text(self) -> str:
        lines = [
            f"Assessment cycles {self.previous_cycle} -> {self.current_cycle} "
            f"({self.system_id})",
            f"Standard: {self.previous_standard} -> {self.current_standard}",
            "Internal comparison of signer-declared inventories. "
            "Not an audit result or a certification.",
        ]
        for title, found in (
            ("Changes", self.changes),
            ("Gaps", self.gaps),
            ("Unknown or not comparable", self.uncertainties),
        ):
            lines.append(f"{title}: {len(found)}")
            lines += [
                f"  {f.section} {f.item}: {f.kind}" + (f" ({f.detail})" if f.detail else "")
                for f in found
            ]
        # Names are the signer's text: none may start a line or drive the terminal.
        return "".join(visible(line) + "\n" for line in lines)


def sign_cycle(manifest: CycleManifest, signer: LocalSigner) -> dict[str, Any]:
    """The manifest as a signed DSSE in-toto envelope whose subjects are its bundles.

    A field with no value is left out, so that a reader which refuses unknown fields
    can read a cycle that uses none of the fields it lacks.

    Raises:
        AssessmentCycleError: the manifest is over the size a reader accepts.
    """
    predicate = manifest.model_dump(mode="json")
    records = [
        predicate,
        *(predicate["agents"] or {}).values(),
        *(predicate["evaluations"] or {}).values(),
    ]
    # Fields only: a null inside a mapping such as ``tools`` says "digest not known".
    for record in records:
        for name in [name for name, value in record.items() if value is None]:
            del record[name]
    statement = {
        "_type": INTOTO_STATEMENT_TYPE,
        "subject": [
            {"name": "evidence-bundle", "digest": {"sha256": d.removeprefix("sha256:")}}
            for d in manifest.bundles
        ],
        "predicateType": PREDICATE_ASSESSMENT_CYCLE,
        "predicate": predicate,
    }
    envelope = dsse_sign(statement, signer)
    if len(envelope["payload"]) > MAX_PAYLOAD_CHARS:
        raise AssessmentCycleError("the cycle manifest is too large for a reader to open")
    return envelope


@dataclass(frozen=True)
class _Verified:
    manifest: CycleManifest
    signed_run_ids: frozenset[str]
    #: ``(bundle digest, finding kind, note)``: what a bundle that verified says it lacks.
    notes: tuple[tuple[str, str, str], ...] = ()


def _check_keys(pems: Sequence[bytes], label: str) -> None:
    """Refuse a trust list with an unusable key, even when another key would verify."""
    for number, pem in enumerate(pems, 1):
        try:
            verify_with_pem(pem, b"", b"")  # raises for a key that cannot verify anything
        except (ValueError, TypeError) as exc:
            raise AssessmentCycleError(
                f"trusted {label} signer {number} is not an Ed25519 public key in PEM format"
            ) from exc


def _verified_statement(
    envelope: Mapping[str, Any], signature: object, trusted: Sequence[bytes]
) -> object:
    """The payload, parsed, when *signature* verifies under a trusted key; else None."""
    for pem in trusted:
        try:
            return dsse_verify(
                {**envelope, "signatures": [signature]},
                lambda pae, sig, pem=pem: verify_with_pem(pem, pae, sig),
            )
        except (
            ValueError, KeyError, IndexError, TypeError, RecursionError,
            binascii.Error, UnsupportedAlgorithm,
        ):
            continue
    return None


def _open_envelope(
    envelope: Mapping[str, Any], trusted_cycle_signers: Sequence[bytes], label: str
) -> CycleManifest:
    payload = envelope.get("payload")
    if envelope.get("payloadType") != DSSE_PAYLOAD_TYPE or not isinstance(payload, str):
        raise AssessmentCycleError(f"{label} cycle: not a signed in-toto envelope")
    if len(payload) > MAX_PAYLOAD_CHARS:
        raise AssessmentCycleError(f"{label} cycle: manifest is too large")
    refused = f"{label} cycle: unsigned, altered, or not signed by a trusted cycle signer"
    signatures = envelope.get("signatures")
    if not isinstance(signatures, list) or not 0 < len(signatures) <= MAX_SIGNATURES:
        raise AssessmentCycleError(refused)
    # Every one, not the first: an envelope with a signature nobody can vouch for is refused.
    statement: object = None
    for signature in signatures:
        statement = _verified_statement(envelope, signature, trusted_cycle_signers)
        if not isinstance(statement, dict):
            raise AssessmentCycleError(refused)
    assert isinstance(statement, dict)  # the list is not empty
    if statement.get("_type") != INTOTO_STATEMENT_TYPE:
        raise AssessmentCycleError(f"{label} cycle: wrong statement type")
    if statement.get("predicateType") != PREDICATE_ASSESSMENT_CYCLE:
        raise AssessmentCycleError(f"{label} cycle: wrong predicate type")
    try:
        manifest = CycleManifest.model_validate(statement.get("predicate"))
    except ValidationError as exc:
        raise AssessmentCycleError(
            f"{label} cycle: invalid manifest ({exc.error_count()} errors)"
        ) from exc
    try:
        subjects = sorted("sha256:" + s["digest"]["sha256"] for s in statement["subject"])
    except (KeyError, TypeError) as exc:
        raise AssessmentCycleError(f"{label} cycle: malformed subject list") from exc
    if subjects != sorted(manifest.bundles):
        raise AssessmentCycleError(f"{label} cycle: subjects differ from the listed bundles")
    return manifest


#: A listed bundle that raises one of these cannot be verified at all.
_CANNOT_VERIFY: Final[tuple[type[BaseException], ...]] = (
    *ARCHIVE_OPEN_ERRORS,
    BundleArchiveError,
)


#: A signed capsule that raises one of these names no time that can be checked.
_UNDATED: Final[tuple[type[BaseException], ...]] = (
    KeyError,
    TypeError,
    ValueError,
    yaml.YAMLError,
    *MEMBER_READ_ERRORS,
)


def _check_runs(
    zf: zipfile.ZipFile, copies: Sequence[str], manifest: CycleManifest, where: str
) -> bool:
    """Refuse a bundle unless each run it signs is of the period and of no other system.

    A run has to start and end inside the period. Returns True when a run names no
    system. Both are read from the signed ``capsule.yaml`` of each capsule copy, so
    call this only on a bundle that verified.
    """
    unnamed = False
    undated = f"{where} does not date its run, so it cannot be placed in the period"
    if not copies:
        raise AssessmentCycleError(undated)
    for copy in copies:
        try:
            info = zf.getinfo(f"{copy}capsule.yaml")
            if info.file_size > MAX_MANIFEST_BYTES:
                raise AssessmentCycleError(undated)
            record = safe_load_capsule(read_member(zf, info))
            started, finished = (
                datetime.fromisoformat(record[key]) for key in ("created_at", "finished_at")
            )
        except _UNDATED as exc:
            raise AssessmentCycleError(undated) from exc
        if started.tzinfo is None or finished.tzinfo is None:
            raise AssessmentCycleError(undated)
        if not manifest.period_start <= started <= finished <= manifest.period_end:
            raise AssessmentCycleError(f"{where} holds a run outside the cycle's period")
        if "system_id" not in record:
            unnamed = True
        elif record["system_id"] != manifest.system_id:
            # The other name is not repeated: the reader asked about their own system.
            raise AssessmentCycleError(f"{where} holds a run of another system")
    return unnamed


def _scope_limit(result: BundleVerification, names: Sequence[str]) -> str | None:
    """Why a bundle that verified may lack runs of its producer: it is partial or curated.

    One that holds every run it lists is not limited: that declaration must not count for
    less than none. ``scope_note`` alone does not do, as it names a complete selection and
    then hides that the runs were picked.
    """
    if result.selection is not None and result.selection.partial:
        return result.selection.note()
    return CURATED_NOTE if CURATION_FILENAME in names else None


def _verify_cycle(
    envelope: Mapping[str, Any],
    bundle_paths: Sequence[Path],
    trusted_cycle_signers: Sequence[bytes],
    trusted_bundle_signers: Sequence[bytes],
    label: str,
) -> _Verified:
    manifest = _open_envelope(envelope, trusted_cycle_signers, label)
    seen: set[str] = set()
    run_ids: set[str] = set()
    notes: list[tuple[str, str, str]] = []
    for path in bundle_paths:
        try:
            # Hash and verify through one handle, so both see the same file.
            with open(path, "rb") as handle:
                digest = "sha256:" + hashlib.file_digest(handle, "sha256").hexdigest()
                if digest not in manifest.bundles or digest in seen:
                    raise AssessmentCycleError(
                        f"{label} cycle: {path.name} is altered, repeated or not listed"
                    )
                handle.seek(0)
                with zipfile.ZipFile(handle) as zf:
                    result = verify_bundle_archive(
                        zf,
                        trusted_public_pems=trusted_bundle_signers,
                        max_uncompressed_bytes=DEFAULT_MAX_UNCOMPRESSED_BYTES,
                        max_members=DEFAULT_MAX_MEMBERS,
                    )
                    if not result.fully_verified:
                        raise AssessmentCycleError(
                            f"{label} cycle: {path.name} failed verification: "
                            + "; ".join(result.problems()[:3] or ["not every member is signed"])
                        )
                    unnamed = _check_runs(
                        zf,
                        result.signatures.capsule_copies,
                        manifest,
                        f"{label} cycle: {path.name}",
                    )
                    limit = _scope_limit(result, zf.namelist())
        except _CANNOT_VERIFY as exc:
            raise AssessmentCycleError(
                f"{label} cycle: cannot verify {path.name} ({type(exc).__name__})"
            ) from exc
        seen.add(digest)
        run_ids.update(result.signatures.signed_run_ids)
        # None of these fails a bundle, but a reader has to know.
        if unnamed:
            notes.append((digest, "bundle_names_no_system", ""))
        if limit is not None:
            notes.append((digest, "bundle_scope_limited", limit))
        notes += [
            (digest, "seal_does_not_cover_everything", note)
            for note in result.signatures.seal_notes
        ]
    missing = len(set(manifest.bundles) - seen)
    if missing:
        raise AssessmentCycleError(f"{label} cycle: {missing} listed bundle(s) not supplied")
    return _Verified(manifest, frozenset(run_ids), tuple(notes))


class _Report:
    def __init__(self) -> None:
        self.changes: list[Finding] = []
        self.gaps: list[Finding] = []
        self.uncertain: list[Finding] = []

    def change(self, section: str, item: str, kind: str, detail: str = "") -> None:
        self.changes.append(Finding(section=section, item=item, kind=kind, detail=detail))

    def gap(self, section: str, item: str, kind: str, detail: str = "") -> None:
        self.gaps.append(Finding(section=section, item=item, kind=kind, detail=detail))

    def unknown(self, section: str, item: str, kind: str, detail: str = "") -> None:
        self.uncertain.append(Finding(section=section, item=item, kind=kind, detail=detail))

    def keys(
        self,
        section: str,
        old: Mapping[str, object] | None,
        new: Mapping[str, object] | None,
    ) -> list[str]:
        """Report added/removed identifiers; return those present in both."""
        if old is None or new is None:
            self.unknown(section, "*", "not_inventoried")
            return []
        for item in sorted(new.keys() - old.keys()):
            self.change(section, item, "added")
        for item in sorted(old.keys() - new.keys()):
            self.change(section, item, "removed")
        return sorted(old.keys() & new.keys())

    def value(self, section: str, item: str, kind: str, old: object, new: object) -> None:
        if old is None or new is None:
            self.unknown(section, item, f"{kind}_unknown")
        elif old != new:
            self.change(section, item, f"{kind}_changed", f"{old} -> {new}")


def _agents(report: _Report, old: CycleManifest, new: CycleManifest) -> None:
    for item in report.keys("agents", old.agents, new.agents):
        before, after = (old.agents or {})[item], (new.agents or {})[item]
        if before.permissions is None or after.permissions is None:
            report.unknown("agents", item, "permissions_unknown")
        else:
            for p in sorted(set(after.permissions) - set(before.permissions)):
                report.change("agents", item, "permission_added", p)
            for p in sorted(set(before.permissions) - set(after.permissions)):
                report.change("agents", item, "permission_removed", p)
        report.value("agents", item, "model", before.model, after.model)
        report.value(
            "agents", item, "deployment", before.deployment_digest, after.deployment_digest
        )


def _controls(report: _Report, old: CycleManifest, new: CycleManifest) -> None:
    before, after = old.controls, new.controls
    if before is None or after is None:
        report.unknown("controls", "*", "not_inventoried")
    a, b = before or {}, after or {}
    # A control ID in one cycle only may simply not have been assessed, so it is
    # reported as unknown, never as an addition or a removal.
    for item in sorted(a.keys() ^ b.keys()):
        side = "current" if item in a else "previous"
        report.unknown("controls", item, "not_comparable", f"absent from the {side} cycle")
    for item in sorted(a.keys() & b.keys()):
        report.value("controls", item, "coverage", a[item], b[item])


def _evaluations(report: _Report, old: CycleManifest, new: CycleManifest) -> None:
    before_all, after_all = old.evaluations, new.evaluations
    both = report.keys("evaluations", before_all, after_all)
    if before_all is not None and after_all is not None:
        for item in sorted(after_all.keys() - before_all.keys()):
            if after_all[item].outcome in _FAILED:
                report.change("evaluations", item, "new_failure", after_all[item].outcome)
    # Leaving out the whole section must not hide more than leaving out one case.
    for item, result in sorted((before_all or {}).items()):
        if result.outcome in _FAILED and item not in (after_all or {}):
            report.gap("evaluations", item, "failing_case_dropped")
    for item in both:
        before, after = (before_all or {})[item], (after_all or {})[item]
        if before.suite_revision != after.suite_revision:
            detail = f"{before.suite_revision} -> {after.suite_revision}"
            report.change("evaluations", item, "suite_revision_changed", detail)
            report.unknown("evaluations", item, "results_not_directly_comparable")
        if before.source != after.source:
            detail = f"{before.source} -> {after.source}"
            report.change("evaluations", item, "source_changed", detail)
        detail = f"{before.outcome} -> {after.outcome}"
        if after.outcome in _FAILED and before.outcome not in _FAILED:
            report.change("evaluations", item, "new_failure", detail)
        elif before.outcome != after.outcome:
            report.change("evaluations", item, "outcome_changed", detail)
        if before.outcome in _FAILED:
            # "fail" turning into "error" is no improvement, and neither is not running it.
            if after.outcome in _FAILED:
                report.gap("evaluations", item, "still_failing")
            elif after.outcome == "not_run":
                report.gap("evaluations", item, "failing_case_not_rerun")
    # A closed remediation for a case that still fails does not account for it.
    remediated = {r.case_id for r in (new.remediations or {}).values() if r.status == "open"}
    # These need the current cycle only, so an earlier cycle without results hides none.
    for item, result in sorted((after_all or {}).items()):
        if result.outcome in _FAILED and item not in remediated:
            report.gap("evaluations", item, "failure_without_open_remediation")
        if result.outcome == "not_run":
            report.unknown("evaluations", item, "not_run")


def _compare(old: _Verified, new: _Verified) -> CycleDiff:
    a, b = old.manifest, new.manifest
    if a.system_id != b.system_id:
        raise AssessmentCycleError("the cycles describe different systems")
    if b.period_end <= a.period_end:
        raise AssessmentCycleError("the current cycle does not end after the previous one")
    report = _Report()
    if a.cycle_id == b.cycle_id:
        # An ID names one cycle. Used twice, either it was not updated or these are two
        # versions of the same cycle; the files alone cannot tell which.
        report.unknown("cycle", b.cycle_id, "same_cycle_id_in_both")
    if b.period_start < a.period_end:
        report.unknown("cycle", b.cycle_id, "periods_overlap")
    if b.period_start - a.period_end > _ADJOINING:
        between = f"{a.period_end.isoformat()} to {b.period_start.isoformat()}"
        report.unknown("cycle", b.cycle_id, "time_between_periods_not_covered", between)
    for digest in sorted(set(a.bundles) & set(b.bundles)):
        report.unknown("cycle", digest, "bundle_reused_from_previous_cycle")
    for label, cycle in (("previous", old), ("current", new)):
        for digest, kind, note in cycle.notes:
            report.unknown("cycle", digest, f"{label}_{kind}", note)

    _agents(report, a, b)
    digest_sections = (
        ("tools", a.tools, b.tools),
        ("policies", a.policies, b.policies),
        ("approvals", a.approvals, b.approvals),
        ("third_party_reports", a.third_party_reports, b.third_party_reports),
    )
    for section, before, after in digest_sections:
        for item in report.keys(section, before, after):
            report.value(section, item, "digest", (before or {})[item], (after or {})[item])
    _evaluations(report, a, b)
    for item in report.keys("remediations", a.remediations, b.remediations):
        was, now = (a.remediations or {})[item], (b.remediations or {})[item]
        report.value("remediations", item, "case", was.case_id, now.case_id)
        report.value("remediations", item, "status", was.status, now.status)

    pin_a = (a.standard_id, a.standard_version, a.control_map_revision)
    pin_b = (b.standard_id, b.standard_version, b.control_map_revision)
    if pin_a != pin_b:
        # Never map one version's IDs onto another's.
        report.unknown("controls", "*", "standard_or_control_map_version_mismatch")
    else:
        _controls(report, a, b)
    for item, state in sorted((b.controls or {}).items()):
        if state != "covered":
            report.gap("controls", item, f"coverage_{state}")

    # A report named without a digest is not evidence that it exists.
    supplied = {name for name, digest in (b.third_party_reports or {}).items() if digest}
    for item in sorted(set(b.expected_third_party_reports) - supplied):
        report.gap("third_party_reports", item, "missing_report")
    expected = set(b.expected_third_party_reports) | supplied
    for item in sorted(set(a.expected_third_party_reports) - expected):
        report.gap("third_party_reports", item, "expected_report_dropped")
    # By digest, so that the earlier report under another name is found too.
    earlier = {digest for digest in (a.third_party_reports or {}).values() if digest}
    for item, report_digest in sorted((b.third_party_reports or {}).items()):
        if report_digest in earlier:
            report.unknown("third_party_reports", item, "report_reused_from_previous_cycle")
    for label, cycle in (("previous", old), ("current", new)):
        for item, result in sorted((cycle.manifest.evaluations or {}).items()):
            if result.run_id not in cycle.signed_run_ids:
                report.unknown("evaluations", item, f"{label}_result_not_backed_by_a_bundle")
        for item in cycle.manifest.declared_unknown:
            report.unknown("declared", item, f"{label}_declared_unknown")

    return CycleDiff(
        system_id=a.system_id,
        previous_cycle=a.cycle_id,
        current_cycle=b.cycle_id,
        previous_standard="/".join(pin_a),
        current_standard="/".join(pin_b),
        changes=tuple(report.changes),
        gaps=tuple(report.gaps),
        uncertainties=tuple(report.uncertain),
    )


def diff_cycles(
    previous: Mapping[str, Any],
    previous_bundles: Sequence[Path],
    current: Mapping[str, Any],
    current_bundles: Sequence[Path],
    *,
    trusted_cycle_signers: Sequence[bytes],
    trusted_bundle_signers: Sequence[bytes],
) -> CycleDiff:
    """Verify both signed cycles and their bundles, then compare them.

    Args:
        previous: envelope from :func:`sign_cycle` for the earlier cycle.
        previous_bundles: every Evidence Bundle that cycle lists, and no other.
        current: envelope for the later cycle.
        current_bundles: its bundles.
        trusted_cycle_signers: PEM public keys allowed to sign a cycle manifest.
        trusted_bundle_signers: PEM public keys allowed to sign a bundle.

    Raises:
        AssessmentCycleError: a trust list is empty or holds something that is not an
            Ed25519 public key, either side does not verify, or the cycles are of
            different systems or out of order.
    """
    # Read once: a generator would be used up by the first check, and none is no trust list.
    trusted_cycle_signers = tuple(trusted_cycle_signers)
    trusted_bundle_signers = tuple(trusted_bundle_signers)
    if not trusted_cycle_signers or not trusted_bundle_signers:
        raise AssessmentCycleError("both trust lists need at least one public key")
    _check_keys(trusted_cycle_signers, "cycle")
    _check_keys(trusted_bundle_signers, "bundle")
    old = _verify_cycle(
        previous, previous_bundles, trusted_cycle_signers, trusted_bundle_signers, "previous"
    )
    new = _verify_cycle(
        current, current_bundles, trusted_cycle_signers, trusted_bundle_signers, "current"
    )
    return _compare(old, new)


__all__ = [
    "PREDICATE_ASSESSMENT_CYCLE",
    "AgentRecord",
    "AssessmentCycleError",
    "CycleDiff",
    "CycleManifest",
    "EvaluationResult",
    "Finding",
    "Remediation",
    "diff_cycles",
    "sign_cycle",
]
