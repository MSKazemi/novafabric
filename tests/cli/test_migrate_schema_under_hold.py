"""``nova migrate-schema`` leaves a capsule under a legal hold or WORM lock as it is."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    monkeypatch.chdir(tmp_path)
    capsules = tmp_path / "caps"
    _capsule(capsules, "run-1", {})
    return capsules


def _capsule(capsules: Path, run_id: str, extra: dict[str, str]) -> None:
    cap = capsules / run_id
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    (cap / "manifest.json").write_text(json.dumps({"run_id": run_id, **extra}))
    if not extra:
        (cap / "event_log.jsonl").write_text("{}\n")


def _snapshot(store: Path) -> dict[str, bytes]:
    return {str(p.relative_to(store)): p.read_bytes() for p in store.rglob("*") if p.is_file()}


def _run(store: Path, *args: str) -> tuple[int, str]:
    result = runner.invoke(
        app, ["migrate-schema", "--capsule-dir", str(store), *args], env={"COLUMNS": "400"}
    )
    return result.exit_code, " ".join(result.output.split())


@pytest.mark.parametrize("args", [[], ["--backup"]], ids=["in-place", "backup"])
@pytest.mark.parametrize("ledger", ["active", "damaged"])
def test_a_held_capsule_is_not_migrated(store: Path, args: list[str], ledger: str) -> None:
    from novafabric.retention.holds import place_hold

    if ledger == "active":
        place_hold("other", "case 1", actor="t")
    else:
        damaged = store.parent / "nf" / "registries" / "r" / "holds.jsonl"
        damaged.parent.mkdir(parents=True)
        damaged.write_text("{broken\n")
    before = _snapshot(store)
    code, output = _run(store, *args)
    assert code == 1, output
    assert _snapshot(store) == before
    assert "Failed: 1" in output


def test_the_dry_run_says_that_the_capsule_is_held(store: Path) -> None:
    from novafabric.retention.holds import place_hold

    place_hold("other", "case 1", actor="t")
    code, output = _run(store, "--dry-run")
    assert code == 0, output
    assert "0 capsule(s) would be migrated" in output


def test_a_worm_lock_stops_only_the_run_it_names(store: Path) -> None:
    from novafabric.storage._local_worm import LocalWormAdapter

    _capsule(store, "run-2", {})
    registry = store.parent / "nf" / "registries" / "r"
    registry.mkdir(parents=True)
    LocalWormAdapter(registry / "worm.db").put("run-1", b"x", retention_days=30)
    code, output = _run(store)
    assert code == 1, output
    assert "schema_version" not in (store / "run-1" / "manifest.json").read_text()
    assert "schema_version" in (store / "run-2" / "manifest.json").read_text()


def test_a_capsule_that_needs_no_change_is_no_failure_under_a_hold(store: Path) -> None:
    from novafabric.cli.migrate_schema import migrate_capsule
    from novafabric.retention.holds import place_hold

    place_hold("other", "case 1", actor="t")
    _capsule(store, "run-2", {"schema_version": "1.0.0"})
    result = migrate_capsule(store / "run-2", dry_run=False, backup=False)
    assert (result.action, result.failed) == ("skip", False)
