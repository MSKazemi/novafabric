from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, computed_field


class CheckStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    WARN = "WARN"
    SKIP = "SKIP"


#: ADR-0336 D3. What the seal showed: the signature and the sealed digests. The signer
#: is not judged here (``signer_trust``).
IntegrityState = Literal[
    "not_checked",  # the report was built without looking at a seal
    "unsealed",  # no .seal: nothing to compare against
    "digests_match",  # the seal verifies and every file it names has its sealed digest
    "no_digests",  # no longer reported (now unbound_evidence); older reports carry it
    "digest_mismatch",  # the capsule differs from what was sealed
    # the files match the envelope and the seal does not verify, or the seal was removed
    "seal_invalid",
    "unbound_evidence",  # the seal records no evidence digests: it covers none of the files
    "unverifiable",  # a seal is present and cannot be read or checked
]
FAILING_INTEGRITY: frozenset[str] = frozenset(
    {"digest_mismatch", "seal_invalid", "unbound_evidence", "unverifiable"}
)


class AssuranceResult(BaseModel):
    check_id: str
    category: str
    status: CheckStatus
    message: str
    evidence: dict[str, Any] = {}


class AssuranceReport(BaseModel):
    run_id: str
    capsule_path: str
    results: list[AssuranceResult] = []
    integrity: IntegrityState = "not_checked"
    #: One line per difference when ``integrity`` is failing.
    integrity_detail: list[str] = []
    #: ``identity_trust`` of a seal that verified (ADR-0301); ``not_checked`` otherwise.
    #: ``self-asserted`` means no trust anchor vouches for who signed.
    signer_trust: str = "not_checked"
    #: Never "complete": a capsule cannot show that an event was never written.
    completeness: Literal["unknown", "incomplete"] = "unknown"
    #: One line per gap when ``completeness`` is ``incomplete``.
    completeness_detail: list[str] = []
    #: Files in the capsule that its (verifying) seal does not cover: added after sealing.
    #: Plain ``nova assure`` skips what would rest on them; ``--strict`` fails.
    not_covered_by_seal: list[str] = []
    #: ``nova assure --strict`` was given: a file outside the seal fails the report.
    strict: bool = False
    #: Check ids the caller demanded be PASS (``nova assure --require``, ADR-0336 D2).
    required: list[str] = []

    @computed_field  # type: ignore[prop-decorator]
    @property
    def pass_count(self) -> int:
        return sum(1 for r in self.results if r.status == CheckStatus.PASS)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def fail_count(self) -> int:
        return sum(1 for r in self.results if r.status == CheckStatus.FAIL)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def warn_count(self) -> int:
        return sum(1 for r in self.results if r.status == CheckStatus.WARN)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def skip_count(self) -> int:
        return sum(1 for r in self.results if r.status == CheckStatus.SKIP)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def not_assessed(self) -> list[str]:
        """The checks that returned SKIP: ``overall_status`` says nothing about them."""
        return [r.check_id for r in self.results if r.status == CheckStatus.SKIP]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def required_not_passed(self) -> list[str]:
        """Required ids that are not PASS, including any the report does not hold."""
        passed = {r.check_id for r in self.results if r.status == CheckStatus.PASS}
        return [check_id for check_id in self.required if check_id not in passed]

    @computed_field  # type: ignore[prop-decorator]
    @property
    def overall_status(self) -> CheckStatus:
        if (
            not self.results  # no check ran, so nothing can have passed
            or self.integrity in FAILING_INTEGRITY
            or self.completeness == "incomplete"
            or (self.strict and bool(self.not_covered_by_seal))
            or any(r.status == CheckStatus.FAIL for r in self.results)
        ):
            return CheckStatus.FAIL
        if any(r.status == CheckStatus.WARN for r in self.results):
            return CheckStatus.WARN
        return CheckStatus.PASS
