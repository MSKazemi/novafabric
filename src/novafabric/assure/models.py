from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, computed_field


class CheckStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    WARN = "WARN"
    SKIP = "SKIP"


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
        if any(r.status == CheckStatus.FAIL for r in self.results):
            return CheckStatus.FAIL
        if any(r.status == CheckStatus.WARN for r in self.results):
            return CheckStatus.WARN
        return CheckStatus.PASS
