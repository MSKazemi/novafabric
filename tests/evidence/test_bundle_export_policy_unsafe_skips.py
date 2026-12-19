"""What the ``evidence_export`` policy is told about ``unsafe_skips``.

``--allow-unsafe-skips`` passes the true count and says it was waived, so a
custom policy can still refuse; the built-in policy honours the waiver.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.evidence import bundle as bundle_module
from novafabric.evidence.bundle import CapsuleSetBundleBuilder
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.policy import (
    OpaEngine,
    PolicyDecision,
    PolicyInput,
    PolicyResource,
    PolicySubject,
)

runner = CliRunner()


class _Recorder:
    """Stands in for a configured engine; optionally refuses any unsafe skip."""

    def __init__(self, *, strict: bool) -> None:
        self.strict = strict
        self.seen: list[PolicyResource] = []

    def evaluate(self, input_: PolicyInput) -> PolicyDecision:
        self.seen.append(input_.resource)
        allow = not (self.strict and input_.resource.unsafe_skips > 0)
        reason = "" if allow else "unsafe skips are not permitted"
        return PolicyDecision(allow=allow, reason=reason, decision_id="d-1")


def _capsule(tmp_path: Path, name: str, *, skips: int) -> Path:
    cap = (
        CaptureOrchestrator(base_dir=tmp_path / f"runs-{name}")
        .run(command=[sys.executable, "-c", "pass"])
        .capsule_dir
    )
    proof_path = cap / "redaction-proof.json"
    proof = json.loads(proof_path.read_text())
    proof["unsafe_skips"] = [
        {
            "finding_id": f"01HXAY7M5JZ8R7K4P9DPBYK2W{i}",
            "rule_id": "synthetic",
            "rationale": "test",
            "decided_by": "cli",
            "decided_at": "2026-05-08T12:00:00Z",
        }
        for i in range(skips)
    ]
    proof_path.write_text(json.dumps(proof))
    return cap


def _export(tmp_path: Path, cap: Path, *flags: str) -> tuple[Result, Path]:
    key, _ = generate_keypair(tmp_path / "keys")
    out = tmp_path / "evidence.zip"
    result = runner.invoke(
        app,
        ["export-evidence", str(cap), "--key", str(key), "--output", str(out), *flags],
        env={"COLUMNS": "300"},
    )
    return result, out


def test_a_custom_policy_can_refuse_a_waived_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _Recorder(strict=True)
    monkeypatch.setattr(bundle_module, "get_policy_engine", lambda: engine)
    result, out = _export(
        tmp_path, _capsule(tmp_path, "a", skips=2), "--allow-unsafe-skips"
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "unsafe skips are not permitted" in result.output
    assert not out.exists()
    assert (engine.seen[0].unsafe_skips, engine.seen[0].unsafe_skips_waived) == (2, True)


def test_without_the_flag_nothing_is_reported_as_waived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _Recorder(strict=False)
    monkeypatch.setattr(bundle_module, "get_policy_engine", lambda: engine)
    result, _ = _export(tmp_path, _capsule(tmp_path, "a", skips=0))
    assert result.exit_code == 0, result.output
    assert (engine.seen[0].unsafe_skips, engine.seen[0].unsafe_skips_waived) == (0, False)


def test_the_built_in_engine_choice_still_exports_a_waived_capsule(tmp_path: Path) -> None:
    result, out = _export(
        tmp_path, _capsule(tmp_path, "a", skips=1), "--allow-unsafe-skips"
    )
    assert result.exit_code == 0, result.output
    assert out.exists()


def test_a_capsule_set_reports_the_total(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = _Recorder(strict=False)
    monkeypatch.setattr(bundle_module, "get_policy_engine", lambda: engine)
    capsules = [_capsule(tmp_path, "a", skips=1), _capsule(tmp_path, "b", skips=2)]
    key, _ = generate_keypair(tmp_path / "keys")
    CapsuleSetBundleBuilder(
        capsules, LocalSigner(key), tmp_path / "set.zip", allow_unsafe_skips=True
    ).build()
    assert (engine.seen[0].unsafe_skips, engine.seen[0].unsafe_skips_waived) == (3, True)


@pytest.mark.real_opa
@pytest.mark.skipif(shutil.which("opa") is None, reason="opa binary not on PATH")
@pytest.mark.parametrize(
    ("skips", "waived", "expected"),
    [(0, False, True), (2, True, True), (2, False, False)],
)
def test_built_in_rego_honours_the_waiver(skips: int, waived: bool, expected: bool) -> None:
    decision = OpaEngine().evaluate(
        PolicyInput(
            action="evidence_export",
            subject=PolicySubject(user="alice"),
            resource=PolicyResource(
                kind="capsule",
                ref="run-1",
                redaction_proof_present=True,
                unsafe_skips=skips,
                unsafe_skips_waived=waived,
            ),
        )
    )
    assert decision.allow is expected, decision.reason
