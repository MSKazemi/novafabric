"""The remaining seal readers do not read a removed seal as "never sealed".

Two ways a seal goes missing: ``.seal/`` deleted while the NovaSeal log holds the run, and
``.seal`` renamed away with no record naming it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.capsule.tree_assembler import CapsuleTreeAssembler
from novafabric.cli.main import app
from novafabric.compliance.audit.engine import AuditEngine
from novafabric.compliance.audit.loader import load_profile
from novafabric.eval.score_store import ScoreSealBrokenError, score_target, seal_findings
from novafabric.forensics.source_check import check_sources
from novafabric.safetycase.compiler import SafetyCaseCompiler
from novafabric.safetycase.models import BackingState
from novafabric.safetycase.templates import ClaimSpec
from novafabric.serve.seal_listing import SealListing
from novafabric.server.s3_capsule_store import _seal_problem
from novafabric.trust.capsule_flags import flags_from_capsule

from .test_removed_seal_assure_export import _renamed_away
from .test_removed_seal_tampering import (  # noqa: F401 — home is a fixture
    OTHER,
    RUN,
    _capsule,
    _seal_into_log,
    home,
)


@pytest.fixture(params=["deleted", "renamed"])
def removed(
    request: pytest.FixtureRequest,
    home: Path,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """A capsule whose seal was removed, alone in its parent directory's capsules."""
    if request.param == "renamed":
        return _renamed_away(tmp_path, monkeypatch)
    _seal_into_log(home, RUN)
    return _capsule(home, RUN)


@pytest.fixture()
def never_sealed(home: Path) -> Path:  # noqa: F811
    """An unsealed capsule on a host whose log holds only another run."""
    _seal_into_log(home, OTHER)
    return _capsule(home, RUN)


RUN_ULID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"


def _member(capsule: Path) -> str:
    """Give *capsule* a ``capsule.json`` so a run tree lists it; return its run id."""
    run_id = RUN_ULID
    (capsule / "capsule.json").write_text(
        json.dumps({"run_id": run_id, "status": "success", "capsule_role": "root"})
    )
    return run_id


def test_a_score_is_refused(removed: Path) -> None:
    with pytest.raises(ScoreSealBrokenError, match="seal_removed"):
        score_target(removed)
    assert [f["code"] for f in seal_findings(removed)] == ["seal_invalid"]
    assert not (removed / "scores.jsonl").exists()


def test_the_s3_store_refuses_it(removed: Path) -> None:
    assert _seal_problem(removed) is not None


def test_the_audit_reports_it(removed: Path, tmp_path: Path) -> None:
    engine = AuditEngine(
        tmp_path, load_profile("iso42001"), capsule_paths=[removed]
    )

    report = engine.scan()

    findings = [(f.code, f.reason) for f in report.findings]
    assert ("seal_invalid", "seal_removed") in findings
    message = next(f.message for f in report.findings if f.reason == "seal_removed")
    assert "removed" in message


def test_a_run_list_flags_it(removed: Path) -> None:
    listing = SealListing()
    row = {"capsule_path": str(removed), "unsealed": True}

    assert listing.flag([row]) == [{"capsule_path": str(removed), "seal_invalid": True}]
    assert listing.invalid_among([str(removed)]) == ([str(removed)], 0)
    assert listing.membership([str(removed)]) == {str(removed): False}


def test_a_run_list_leaves_a_never_sealed_run_alone(never_sealed: Path) -> None:
    listing = SealListing()
    row = {"capsule_path": str(never_sealed)}

    assert listing.flag([row]) == [{"capsule_path": str(never_sealed)}]
    assert listing.membership([str(never_sealed)]) == {}


def test_a_run_tree_does_not_trust_it(removed: Path) -> None:
    run_id = _member(removed)

    root = CapsuleTreeAssembler(removed.parent).assemble_tree(
        run_id, verify_membership=True
    ).root

    assert root.membership_verified is False
    assert root.status == "unknown"


def test_a_run_tree_reads_a_never_sealed_run_as_before(never_sealed: Path) -> None:
    run_id = _member(never_sealed)

    root = CapsuleTreeAssembler(never_sealed.parent).assemble_tree(
        run_id, verify_membership=True
    ).root

    assert (root.membership_verified, root.status) == (None, "success")


def _show_with_unsealed_child(parent: Path) -> str:
    """``nova run show`` of *parent*, which has one child that was never sealed."""
    run_id = _member(parent)
    child = parent.parent / "child"
    child.mkdir()
    (child / "capsule.json").write_text(
        json.dumps({"run_id": "run-child", "parent_run_id": run_id, "capsule_role": "CHILD"})
    )
    done = CliRunner().invoke(app, ["run", "show", str(parent)])
    assert done.exit_code == 0, done.output
    return done.output


def test_a_child_listing_under_it_marks_unsealed_children(removed: Path) -> None:
    assert "(unsealed)" in _show_with_unsealed_child(removed)


def test_a_child_listing_under_a_never_sealed_run_marks_none(never_sealed: Path) -> None:
    assert "(unsealed)" not in _show_with_unsealed_child(never_sealed)


def test_a_safety_case_contests_its_seal_claim(
    removed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # These capsules' run ids are no ULID, which build() requires and this claim does not use.
    monkeypatch.setattr(SafetyCaseCompiler, "_run_id", lambda _self, _dir: RUN_ULID)
    compiler = SafetyCaseCompiler()
    # build() is what reads the verdict; the shipped templates have no seal leaf.
    compiler.build(removed, "clymer-generic-v0")
    spec = ClaimSpec(
        id="c-seal",
        statement="The capsule is sealed.",
        claim_kind="process",
        binding_spec={"accepts": ["seal"]},
    )

    assert compiler._compile_claim(spec, removed, []) is BackingState.CONTESTED


def test_the_trust_radar_fails_its_signature_axis(removed: Path) -> None:
    assert flags_from_capsule(removed)["signature_ok"] is False


def test_the_trust_radar_leaves_a_never_sealed_run_alone(never_sealed: Path) -> None:
    assert "signature_ok" not in flags_from_capsule(never_sealed)


def test_a_timeline_lists_it_as_failed(removed: Path) -> None:
    (check,) = check_sources([removed.name], removed.parent)
    assert check.status == "failed"


def test_a_timeline_lists_a_never_sealed_run_as_unsealed(never_sealed: Path) -> None:
    (check,) = check_sources([never_sealed.name], never_sealed.parent)
    assert check.status == "unsealed"
