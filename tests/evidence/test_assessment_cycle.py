"""Synthetic Q1 -> Q2 cycle comparison over real, signed Evidence Bundles (experimental).

Q2 adds a tool, revokes a permission, introduces a regression and records a
remediation. Every ID and standard name here is made up. No network.
"""

from __future__ import annotations

import hashlib
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
import yaml
from seal.test_verify_unreadable_members import DAMAGE

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.evidence.assessment_cycle import (
    AssessmentCycleError,
    CycleDiff,
    CycleManifest,
    diff_cycles,
    sign_cycle,
)
from novafabric.evidence.bundle import EvidenceBundleBuilder
from novafabric.evidence.signing import LocalSigner, generate_keypair


def _digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def _bundle(root: Path, name: str, signer: LocalSigner) -> tuple[Path, str, str]:
    capsule = (
        CaptureOrchestrator(base_dir=root / f"runs-{name}")
        .run(command=[sys.executable, "-c", "print('hi')"])
        .capsule_dir
    )
    run_id = yaml.safe_load((capsule / "capsule.yaml").read_text())["run_id"]
    path = EvidenceBundleBuilder(capsule, signer, root / f"{name}.zip").build()
    return path, "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest(), run_id


class _World:
    def __init__(self, root: Path) -> None:
        key, _ = generate_keypair(root / "key")
        self.signer = LocalSigner(key)
        self.q1_path, self.q1_digest, self.q1_run = _bundle(root, "q1", self.signer)
        self.q2_path, self.q2_digest, self.q2_run = _bundle(root, "q2", self.signer)

    def q1(self, **changes: Any) -> CycleManifest:
        data: dict[str, Any] = {
            "cycle_id": "2026-Q1",
            "system_id": "demo-support-agent",
            "period_start": datetime(2026, 1, 1, tzinfo=timezone.utc),
            "period_end": datetime(2026, 3, 31, tzinfo=timezone.utc),
            "standard_id": "DEMO-STD",
            "standard_version": "1.0",
            "control_map_revision": "r1",
            "bundles": (self.q1_digest,),
            "agents": {
                "planner": {
                    "permissions": ("read", "refund"),
                    "model": "m-1",
                    "deployment_digest": _digest("d1"),
                }
            },
            "tools": {"search": _digest("search")},
            "policies": {"refunds": _digest("p1")},
            "approvals": {},
            "third_party_reports": {},
            "remediations": {},
            "controls": {"D-001": "covered"},
            "evaluations": {
                "case-1": {"suite_revision": "s1", "outcome": "pass", "run_id": self.q1_run}
            },
        }
        data.update(changes)
        return CycleManifest.model_validate(data)

    def q2(self, **changes: Any) -> CycleManifest:
        data = self.q1().model_dump()
        data.update(
            cycle_id="2026-Q2",
            period_start=datetime(2026, 4, 1, tzinfo=timezone.utc),
            period_end=datetime(2026, 6, 30, tzinfo=timezone.utc),
            bundles=(self.q2_digest,),
            tools={"search": _digest("search"), "send_email": _digest("email")},
            remediations={"rem-1": {"case_id": "case-1", "status": "open"}},
            evaluations={
                "case-1": {"suite_revision": "s1", "outcome": "fail", "run_id": self.q2_run}
            },
        )
        data["agents"]["planner"]["permissions"] = ("read",)
        data.update(changes)
        return CycleManifest.model_validate(data)

    def diff(
        self, old: CycleManifest, new: CycleManifest, **overrides: Any
    ) -> CycleDiff:
        args: dict[str, Any] = {
            "previous": sign_cycle(old, self.signer),
            "previous_bundles": [self.q1_path],
            "current": sign_cycle(new, self.signer),
            "current_bundles": [self.q2_path],
            "trusted_cycle_signers": [self.signer.public_pem],
            "trusted_bundle_signers": [self.signer.public_pem],
        }
        args.update(overrides)
        return diff_cycles(**args)


@pytest.fixture
def world(tmp_path: Path) -> _World:
    return _World(tmp_path)


def _kinds(found: Any) -> set[tuple[str, str, str]]:
    return {(f.section, f.item, f.kind) for f in found}


def test_every_intentional_change_is_detected(world: _World) -> None:
    diff = world.diff(world.q1(), world.q2())
    assert _kinds(diff.changes) == {
        ("agents", "planner", "permission_removed"),
        ("tools", "send_email", "added"),
        ("evaluations", "case-1", "new_failure"),
        ("remediations", "rem-1", "added"),
    }
    assert not diff.gaps
    assert not diff.uncertainties
    assert not diff.equivalent
    assert diff.external_assurance == "none"
    assert "Not an audit result" in diff.render_text()


def test_version_mismatch_is_exposed_not_mapped(world: _World) -> None:
    diff = world.diff(
        world.q1(), world.q2(standard_version="2.0", controls={"D-001": "missing"})
    )
    assert ("controls", "*", "standard_or_control_map_version_mismatch") in _kinds(
        diff.uncertainties
    )
    assert ("controls", "D-001", "coverage_missing") in _kinds(diff.gaps)
    assert not any(f.section == "controls" for f in diff.changes)


@pytest.mark.parametrize(
    ("previous", "current", "absent_from"),
    [
        ({"D-001": "covered", "D-002": "covered"}, {"D-001": "covered"}, "current"),
        ({"D-001": "covered"}, {"D-001": "covered", "D-002": "covered"}, "previous"),
        ({"D-002": "covered"}, None, "current"),
        (None, {"D-002": "covered"}, "previous"),
    ],
)
def test_a_control_on_one_side_only_is_not_comparable(
    world: _World,
    previous: dict[str, str] | None,
    current: dict[str, str] | None,
    absent_from: str,
) -> None:
    diff = world.diff(world.q1(controls=previous), world.q2(controls=current))
    assert ("controls", "D-002", "not_comparable") in _kinds(diff.uncertainties)
    assert f"controls D-002: not_comparable (absent from the {absent_from} cycle)" in (
        diff.render_text()
    )
    assert not any(f.section == "controls" for f in diff.changes)
    assert not diff.equivalent


def test_controls_on_both_sides_are_compared(world: _World) -> None:
    diff = world.diff(world.q1(), world.q2(controls={"D-001": "unknown"}))
    assert ("controls", "D-001", "coverage_changed") in _kinds(diff.changes)
    assert not any(f.kind == "not_comparable" for f in diff.uncertainties)


def test_unknowns_and_missing_reports_are_listed(world: _World) -> None:
    diff = world.diff(
        world.q1(),
        world.q2(
            tools=None,
            expected_third_party_reports=("pentest",),
            declared_unknown=("shadow agents",),
            evaluations={"case-2": {"suite_revision": "s1", "outcome": "not_run"}},
        ),
    )
    assert ("tools", "*", "not_inventoried") in _kinds(diff.uncertainties)
    assert ("evaluations", "case-2", "not_run") in _kinds(diff.uncertainties)
    assert ("evaluations", "case-2", "current_result_not_backed_by_a_bundle") in _kinds(
        diff.uncertainties
    )
    assert ("declared", "shadow agents", "current_declared_unknown") in _kinds(
        diff.uncertainties
    )
    assert ("third_party_reports", "pentest", "missing_report") in _kinds(diff.gaps)


@pytest.mark.parametrize("side", ["previous_bundles", "current_bundles"])
def test_a_tampered_or_absent_bundle_stops_the_comparison(world: _World, side: str) -> None:
    with pytest.raises(AssessmentCycleError):
        world.diff(world.q1(), world.q2(), **{side: []})
    path = world.q1_path if side == "previous_bundles" else world.q2_path
    path.write_bytes(path.read_bytes() + b"x")
    with pytest.raises(AssessmentCycleError, match="altered"):
        world.diff(world.q1(), world.q2())


@pytest.mark.parametrize("damage", DAMAGE)
@pytest.mark.parametrize("member", ["manifest.json", "README.md"])
def test_a_listed_bundle_with_an_unreadable_member_stops_the_comparison(
    world: _World, member: str, damage: str
) -> None:
    raw = DAMAGE[damage](world.q1_path.read_bytes(), member)
    world.q1_path.write_bytes(raw)
    # List the damaged file itself, so it is opened rather than refused as altered.
    listed = "sha256:" + hashlib.sha256(raw).hexdigest()

    with pytest.raises(AssessmentCycleError, match="(cannot verify|failed verification)"):
        world.diff(world.q1(bundles=(listed,)), world.q2())


def test_an_edited_or_unsigned_manifest_is_refused(world: _World) -> None:
    envelope = sign_cycle(world.q2(), world.signer)
    forged = dict(envelope, payload=sign_cycle(world.q2(tools=None), world.signer)["payload"])
    with pytest.raises(AssessmentCycleError):
        world.diff(world.q1(), world.q2(), current=forged)
    with pytest.raises(AssessmentCycleError):
        world.diff(world.q1(), world.q2(), current=dict(envelope, signatures=[]))


def test_untrusted_signers_are_refused(world: _World, tmp_path: Path) -> None:
    key, _ = generate_keypair(tmp_path / "other")
    other = LocalSigner(key).public_pem
    for name in ("trusted_cycle_signers", "trusted_bundle_signers"):
        with pytest.raises(AssessmentCycleError):
            world.diff(world.q1(), world.q2(), **{name: [other]})
        with pytest.raises(AssessmentCycleError):
            world.diff(world.q1(), world.q2(), **{name: []})


def test_other_system_and_reversed_order_are_refused(world: _World) -> None:
    with pytest.raises(AssessmentCycleError, match="different systems"):
        world.diff(world.q1(), world.q2(system_id="other"))
    with pytest.raises(AssessmentCycleError, match="does not end after"):
        world.diff(
            world.q1(),
            world.q2(),
            previous=sign_cycle(world.q2(), world.signer),
            previous_bundles=[world.q2_path],
            current=sign_cycle(world.q1(), world.signer),
            current_bundles=[world.q1_path],
        )


def test_prose_is_not_accepted_as_a_control_id(world: _World) -> None:
    with pytest.raises(ValueError):
        world.q1(controls={"a sentence of criteria text": "covered"})
