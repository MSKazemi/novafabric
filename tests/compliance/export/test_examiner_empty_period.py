"""The ISO 42001 audit-period export claims no evidence when it holds none.

A wrong ``--data-dir`` or a period with no capsule used to write a package that marked
every clause ``documented`` with empty ``evidence_refs``, print success and exit 0.
"""
from __future__ import annotations

import json
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.compliance.export.examiner import (
    ISO42001Exporter,
    NoCapsulesInPeriodError,
)

runner = CliRunner()

IN_2026 = "2026-01-01/2026-12-31"


def _capsule(store: Path, name: str, **fields: str) -> Path:
    directory = store / name
    directory.mkdir(parents=True)
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": name, **fields}), encoding="utf-8"
    )
    return directory


@pytest.fixture()
def store(tmp_path: Path) -> Path:
    root = tmp_path / "data" / "capsules"
    _capsule(root, "run-in", created_at="2026-03-01T10:00:00Z")
    return root


def _exporter(data_dir: Path, year: int = 2026) -> ISO42001Exporter:
    return ISO42001Exporter(
        data_dir=data_dir,
        period_start=datetime(year, 1, 1, tzinfo=timezone.utc),
        period_end=datetime(year, 12, 31, tzinfo=timezone.utc),
    )


def _cli(data_dir: Path, period: str, out: Path) -> tuple[int, str]:
    result = runner.invoke(
        app,
        ["export-examiner", "iso42001", "-d", str(data_dir), "--period", period,
         "-o", str(out)],
    )
    return result.exit_code, " ".join(result.output.split())


def test_a_period_with_a_capsule_is_documented_with_its_evidence(
    store: Path, tmp_path: Path
) -> None:
    out = _exporter(store).export(tmp_path / "iso.zip")

    with zipfile.ZipFile(out) as zf:
        package = json.loads(zf.read("iso42001-evidence.json"))
    assert package["capsule_count"] == 1
    for clause, entry in package["controls"].items():
        assert entry["status"] == "documented", clause
        assert entry["evidence_refs"] == ["capsule:run-in"], clause


@pytest.mark.parametrize("where", ["the parent of the store", "one capsule", "nowhere"])
def test_a_wrong_data_directory_is_refused(store: Path, tmp_path: Path, where: str) -> None:
    data_dir = {
        "the parent of the store": store.parent,
        "one capsule": store / "run-in",
        "nowhere": tmp_path / "no-such-directory",
    }[where]
    out = tmp_path / "out" / "iso.zip"

    with pytest.raises(NoCapsulesInPeriodError, match="2026-01-01 to 2026-12-31"):
        _exporter(data_dir).export(out)

    assert not out.parent.exists()


def test_a_refusal_keeps_the_package_already_at_the_path(store: Path, tmp_path: Path) -> None:
    out = _exporter(store).export(tmp_path / "iso.zip")
    earlier = out.read_bytes()

    with pytest.raises(NoCapsulesInPeriodError):
        _exporter(store, year=2001).export(out)

    assert out.read_bytes() == earlier


def test_a_store_of_unplaceable_capsules_is_refused_and_names_them(tmp_path: Path) -> None:
    root = tmp_path / "runs"
    _capsule(root, "run-undated")

    exporter = _exporter(root)
    with pytest.raises(NoCapsulesInPeriodError, match="run-undated"):
        exporter.export(tmp_path / "iso.zip")

    assert exporter.omitted == [{"capsule_id": "run-undated", "reason": "no created_at"}]


def test_the_cli_writes_the_package_of_a_period_with_a_capsule(
    store: Path, tmp_path: Path
) -> None:
    out = tmp_path / "iso.zip"

    code, said = _cli(store, IN_2026, out)

    assert code == 0, said
    assert out.is_file()


@pytest.mark.parametrize("wrong", ["data directory", "period"])
def test_the_cli_exits_1_and_writes_nothing(store: Path, tmp_path: Path, wrong: str) -> None:
    out = tmp_path / "iso.zip"
    data_dir = store.parent if wrong == "data directory" else store
    period = "2001-01-01/2001-12-31" if wrong == "period" else IN_2026

    code, said = _cli(data_dir, period, out)

    assert code == 1, said
    assert "no capsule in the audit period" in said
    assert "Nothing was written" in said
    assert "✓" not in said
    assert not out.exists()
