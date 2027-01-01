"""``nova lineage-store migrate`` gives a divergence count only when it compared."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

pa = pytest.importorskip("pyarrow")
pq = pytest.importorskip("pyarrow.parquet")

runner = CliRunner()


def _edges(tmp_path: Path) -> Path:
    path = tmp_path / "edges.parquet"
    row = {"edge_id": "e1", "edge_type": "spawned_by", "source_run_id": "a", "target_run_id": "b"}
    pq.write_table(pa.Table.from_pylist([row]), path)
    return path


@pytest.mark.parametrize(
    ("args", "said"),
    [
        ([], "diverged=not checked"),
        (["--commit", "--no-validate"], "diverged=not checked"),
        (["--commit"], "diverged=0"),
    ],
    ids=["dry-run", "no-validate", "compared"],
)
def test_the_count_is_given_only_after_a_comparison(
    tmp_path: Path, args: list[str], said: str
) -> None:
    result = runner.invoke(
        app,
        [
            "lineage-store", "migrate", str(_edges(tmp_path)),
            "--db", str(tmp_path / "lineage.db"), *args,
        ],
    )

    assert result.exit_code == 0, result.output
    assert said in " ".join(result.output.split())
