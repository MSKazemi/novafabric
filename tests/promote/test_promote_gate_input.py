"""The ``unsafe_skips`` value the ``promote`` policy gate is given.

It is the count recorded by the redaction proofs of the capsules that consumed
the asset version, and ``null`` when that cannot be read.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.lineage._importer import index_capsule_lineage
from novafabric.lineage._writer import LineageWriter
from novafabric.policy import PolicyDecision, PolicyInput
from novafabric.registry import service
from novafabric.spec.models import AssetStatus
from novafabric.spec.validator import validate_spec

_RUNS = ("01J0000000000000000000000A", "01J0000000000000000000000B")


class _Engine:
    """Records the gate input; allows only a recorded count of zero."""

    def __init__(self) -> None:
        self.seen: list[int | None] = []

    def evaluate(self, input_: PolicyInput) -> PolicyDecision:
        self.seen.append(input_.resource.unsafe_skips)
        return PolicyDecision(allow=input_.resource.unsafe_skips == 0, reason="rule")


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Engine:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.log"))
    monkeypatch.delenv("NOVAFABRIC_DB_PATH", raising=False)
    fake = _Engine()
    monkeypatch.setattr(service, "get_policy_engine", lambda: fake)
    spec_path = tmp_path / "t.yaml"
    spec_path.write_text(
        'novafabric_spec_version: "1"\nasset_type: tool\nname: t\nversion: 1.0.0\n'
    )
    service.register_asset(validate_spec(spec_path), spec_path)
    return fake


def _consume(tmp_path: Path, run_id: str, proof: str | None) -> Path:
    """A capsule that consumed ``t@1.0.0``, indexed the way capture indexes it."""
    capsule = tmp_path / "capsules" / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    if proof is not None:
        (capsule / "redaction-proof.json").write_text(proof)
    service.record_asset_consumption("t@1.0.0", "development", capsule)
    writer = LineageWriter(capsule_dir=capsule, run_id=run_id)
    writer.write(writer.infer())
    index_capsule_lineage(capsule, run_id=run_id)
    return capsule


def _promote() -> None:
    service.promote_asset("t", "1.0.0", AssetStatus.staging, "ci")


def _proof(skips: int) -> str:
    return json.dumps({"unsafe_skips": [{"finding_id": str(i)} for i in range(skips)]})


def test_count_is_summed_over_the_consuming_capsules(tmp_path: Path, engine: _Engine) -> None:
    for run_id, skips in zip(_RUNS, (1, 2), strict=True):
        _consume(tmp_path, run_id, _proof(skips))

    with pytest.raises(service.PromotionBlockedError):
        _promote()

    assert engine.seen == [3]


def test_recorded_zero_is_zero(tmp_path: Path, engine: _Engine) -> None:
    _consume(tmp_path, _RUNS[0], _proof(0))

    _promote()

    assert engine.seen == [0]


@pytest.mark.parametrize("proof", [None, "{", "[]", '{"unsafe_skips": "none"}'])
def test_unreadable_proof_gives_null(
    tmp_path: Path, engine: _Engine, proof: str | None
) -> None:
    _consume(tmp_path, _RUNS[0], _proof(0))
    _consume(tmp_path, _RUNS[1], proof)

    with pytest.raises(service.PromotionBlockedError, match=f"unsafe_skips unknown.*{_RUNS[1]}"):
        _promote()

    assert engine.seen == [None]


def test_missing_capsule_gives_null(tmp_path: Path, engine: _Engine) -> None:
    capsule = _consume(tmp_path, _RUNS[0], _proof(0))
    capsule.rename(tmp_path / "moved")

    with pytest.raises(service.PromotionBlockedError, match="unsafe_skips unknown"):
        _promote()

    assert engine.seen == [None]


def test_no_consuming_capsule_gives_null(engine: _Engine) -> None:
    with pytest.raises(service.PromotionBlockedError, match="no capsule is recorded"):
        _promote()

    assert engine.seen == [None]
