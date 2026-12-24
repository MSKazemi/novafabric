"""``nova redact`` changes nothing while a legal hold or WORM lock covers the capsule.

A redaction rewrites evidence files in place, so it follows the limits of a delete:
an active hold in any registry, a hold ledger that cannot be read, a WORM lock on the
run, and a WORM database that cannot be read.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()
RUN = "run-1"


@pytest.fixture
def cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "nf"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    capsule = home / "capsules" / RUN
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {RUN}\n")
    (capsule / "redaction-proof.json").write_text(
        json.dumps({"findings": [{"finding_id": "f1", "rule_id": "r"}], "unsafe_skips": []})
    )
    (capsule / "trace.jsonl").write_text(json.dumps({"k": "AKIA" + "ABCDEFGHIJKLMNOP"}) + "\n")
    return capsule


def _registry(cap: Path, name: str = "other") -> Path:
    registry = cap.parents[1] / "registries" / name
    registry.mkdir(parents=True, exist_ok=True)
    return registry


def _hold(cap: Path) -> None:
    from novafabric.retention.holds import place_hold

    place_hold("other", "case 1", actor="t")


def _damaged_ledger(cap: Path) -> None:
    (_registry(cap) / "holds.jsonl").write_text("{broken\n")


def _worm(cap: Path, run_id: str) -> None:
    from novafabric.storage._local_worm import LocalWormAdapter

    LocalWormAdapter(_registry(cap) / "worm.db").put(run_id, b"x", retention_days=30)


def _worm_lock(cap: Path) -> None:
    _worm(cap, RUN)


def _damaged_worm(cap: Path) -> None:
    (_registry(cap) / "worm.db").write_bytes(b"not a database, whatever its name says")


def _snapshot(capsule: Path) -> dict[str, bytes]:
    return {str(p.relative_to(capsule)): p.read_bytes() for p in capsule.rglob("*") if p.is_file()}


LIMITS = [
    pytest.param(_hold, "legal hold", id="hold"),
    pytest.param(_damaged_ledger, "legal hold", id="damaged-ledger"),
    pytest.param(_worm_lock, "WORM lock", id="worm-lock"),
    pytest.param(_damaged_worm, "cannot be read", id="damaged-worm"),
]


@pytest.mark.parametrize(("limit", "said"), LIMITS)
def test_a_covered_capsule_is_not_rescanned(
    cap: Path, limit: Callable[[Path], None], said: str
) -> None:
    limit(cap)
    before = _snapshot(cap)
    result = runner.invoke(app, ["redact", str(cap)])
    assert result.exit_code == 2, result.output
    assert said in result.output
    assert "Nothing was changed" in result.output
    assert _snapshot(cap) == before


def test_the_proof_is_not_edited_under_a_hold(cap: Path) -> None:
    _hold(cap)
    before = _snapshot(cap)
    for args in (["--clear-unsafe-skips"], ["--mark-unsafe-skip", "f1", "--rationale", "r"]):
        result = runner.invoke(app, ["redact", str(cap), *args])
        assert result.exit_code == 2, result.output
    assert _snapshot(cap) == before


def test_force_unseal_does_not_override_a_hold(cap: Path) -> None:
    (cap / ".seal").mkdir()
    (cap / ".seal" / "manifest.dsse").write_text("{}")
    _hold(cap)
    before = _snapshot(cap)
    result = runner.invoke(app, ["redact", str(cap), "--force-unseal", "--rationale", "r"])
    assert result.exit_code == 2, result.output
    assert "legal hold" in result.output
    assert _snapshot(cap) == before


def test_a_released_hold_and_a_lock_on_another_run_do_not_stop_it(cap: Path) -> None:
    from novafabric.retention.holds import place_hold, release_hold

    placed = place_hold("other", "case 1", actor="t")
    release_hold(placed.hold_id, actor="t")
    _worm(cap, "another-run")
    result = runner.invoke(app, ["redact", str(cap)])
    assert result.exit_code == 0, result.output
    assert "AKIA" not in (cap / "trace.jsonl").read_text()
