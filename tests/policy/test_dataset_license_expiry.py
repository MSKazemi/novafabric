"""The packaged dataset-licence policy compares instants, not strings."""

from __future__ import annotations

import shutil

import pytest

from novafabric.policy import (
    OpaEngine,
    PolicyInput,
    PolicyResource,
    PolicySubject,
)

pytestmark = pytest.mark.skipif(shutil.which("opa") is None, reason="opa not installed")


@pytest.mark.parametrize(
    ("expires", "now", "allowed"),
    [
        ("2026-05-10T01:00:00+02:00", "2026-05-09T23:30:00Z", False),
        ("2026-05-09T23:00:00-02:00", "2026-05-10T00:00:00Z", True),
        ("2027-01-01T00:00:00Z", "2026-05-10T00:00:00Z", True),
        ("2027-01-01T00:00:00Z", "not a time", False),
        ("2027-01-01T00:00:00", "2026-05-10T00:00:00Z", False),  # no offset
    ],
)
def test_expiry_is_compared_as_a_time(expires: str, now: str, allowed: bool) -> None:
    decision = OpaEngine().evaluate(
        PolicyInput(
            action="dataset_license",
            subject=PolicySubject(user="u"),
            resource=PolicyResource(kind="asset", ref="d@1", dataset_expires_at=expires),
            context={"timestamp": now},
        )
    )
    assert decision.allow is allowed, decision.reason
