"""Wrong or aborted lineage results: bad capsules at import, `--asof` comparison."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.lineage._importer import import_capsule_dir, index_capsule_lineage
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge


def _edge(run_id: str = "r1", **overrides: object) -> dict[str, object]:
    return LineageEdge(
        edge_type="consumed",
        source={"kind": "run", "run_id": run_id},
        target={"kind": "asset", "asset_ref": "m@v1", "registry": "local"},
        confidence="observed",
        capsule_run_id=run_id,
        **overrides,  # type: ignore[arg-type]
    ).as_dict()


def _capsule(runs: Path, name: str, records: list[dict[str, object]]) -> Path:
    cap = runs / name
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(f"run_id: {name}\n")
    (cap / "lineage.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    return cap


def test_schema_invalid_capsule_is_skipped_and_the_batch_continues(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    _capsule(runs, "a-bad", [{"edge_id": "x"}])
    _capsule(runs, "r1", [_edge("r1")])

    results = import_capsule_dir(runs, db_path=tmp_path / "db")

    assert [(r.capsule_run_id, r.skipped) for r in results] == [("a-bad", True), ("r1", False)]
    assert results[0].warning


def test_copied_capsule_is_skipped_and_the_batch_continues(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    db = tmp_path / "db"
    original = _capsule(runs, "r1", [_edge("r1")])
    shutil.copytree(original, runs / "r1-copy")
    _capsule(runs, "r2", [_edge("r2")])

    results = import_capsule_dir(runs, db_path=db)

    assert [r.skipped for r in results] == [False, True, False]
    assert "edge_id" in (results[1].warning or "")
    with LineageStore(db) as store:
        assert not store.has_node("r1-copy")
        assert len(store.provenance("r1")) == 1


def test_reimport_of_one_capsule_stays_idempotent(tmp_path: Path) -> None:
    cap = _capsule(tmp_path / "runs", "r1", [_edge("r1")])
    for _ in range(2):
        assert not index_capsule_lineage(cap, db_path=tmp_path / "db").skipped


@pytest.mark.parametrize(
    ("asof", "visible"),
    [
        ("2026-05-01T12:00:00Z", False),  # edge is 0.5 s later
        ("2026-05-01T12:00:00.500000Z", True),
        ("2026-05-01T12:00:01Z", True),
        ("2026-05-01T14:00:01+02:00", True),  # same instant, other zone
        ("2026-05-01T11:00:00-02:00", True),  # 13:00 UTC
        ("2026-05-01T13:00:00+02:00", False),  # 11:00 UTC
        ("2026-05-02", True),
    ],
)
def test_time_travel_compares_instants_not_text(
    tmp_path: Path, asof: str, visible: bool
) -> None:
    with LineageStore(tmp_path / "db") as store:
        edge = _edge("r1", created_at="2026-05-01T12:00:00.500000Z")
        store.insert_edge(LineageEdge(**edge))  # type: ignore[arg-type]
        assert bool(store.time_travel("r1", asof)) is visible


def test_time_travel_rejects_a_value_that_is_not_a_timestamp(tmp_path: Path) -> None:
    with LineageStore(tmp_path / "db") as store:
        store.insert_edge(LineageEdge(**_edge("r1")))  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="ISO-8601"):
            store.time_travel("r1", "yesterday")


def test_time_travel_cli_reports_a_bad_asof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.cli.lineage import lineage_app

    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "db"))
    result = CliRunner().invoke(lineage_app, ["time-travel", "r1", "--asof", "yesterday"])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "ISO-8601" in result.output
