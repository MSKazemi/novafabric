"""``nova embodied … --json`` with YAML-typed extra fields (ADR-0162).

Every embodied model is ``extra="allow"`` and ``capsule.yaml`` is YAML, so an
operator's unquoted ``recorded_on: 2024-05-01`` reaches the model as a
``datetime.date`` and passes every boundary check. ``--json`` handed that to
``json.dumps`` and ended in a ``TypeError`` traceback instead of the exit-code
contract. These tests pin that ``--json`` prints valid JSON for such records
and that the exit code still follows the evidence.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "embodied"

runner = CliRunner()


def _fixture(name: str) -> dict[str, Any]:
    raw: dict[str, Any] = json.loads((FIXTURES / name).read_text())
    raw.pop("_comment", None)
    return raw


def _capsule(tmp_path: Path, embodied: dict[str, Any]) -> Path:
    capsule_dir = tmp_path / "run-1"
    capsule_dir.mkdir()
    manifest = {"run_id": "run-1", "status": "success", "facets": {"embodied": embodied}}
    # sort_keys=False: the mixed-key test below cannot be sorted by the dumper either.
    text = yaml.safe_dump(manifest, sort_keys=False)
    (capsule_dir / "capsule.yaml").write_text(text, encoding="utf-8")
    return capsule_dir


def _run(*args: str) -> Any:
    return runner.invoke(app, ["embodied", *args])


def test_yaml_date_extra_really_loads_as_a_date(tmp_path: Path) -> None:
    """Guard the premise: the dumped manifest carries an unquoted YAML date."""
    embodied = _fixture("valid-odd-trajectory-facet.json")
    embodied["odd"]["recorded_on"] = dt.date(2024, 5, 1)
    capsule = _capsule(tmp_path, embodied)
    loaded = yaml.safe_load((capsule / "capsule.yaml").read_text(encoding="utf-8"))
    assert isinstance(loaded["facets"]["embodied"]["odd"]["recorded_on"], dt.date)


def test_odd_show_json_with_a_date_extra_prints_json(tmp_path: Path) -> None:
    embodied = _fixture("valid-odd-trajectory-facet.json")
    embodied["odd"]["recorded_on"] = dt.date(2024, 5, 1)
    capsule = _capsule(tmp_path, embodied)

    result = _run("odd", "show", "--capsule", str(capsule), "--json")

    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["recorded"] is True
    assert payload["odd"]["recorded_on"] == "2024-05-01"
    assert payload["odd"]["verdict"] is None


def test_sim2real_show_json_with_a_datetime_extra_prints_json(tmp_path: Path) -> None:
    embodied = _fixture("valid-p3-sim2real-teleop-timing-facet.json")
    embodied["sim2real"]["deployed_at"] = dt.datetime(2026, 7, 13, 10, 0, tzinfo=dt.timezone.utc)
    capsule = _capsule(tmp_path, embodied)

    result = _run("sim2real", "show", "--capsule", str(capsule), "--json")

    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["recorded"] is True
    assert payload["sim2real"]["deployed_at"].startswith("2026-07-13")


def test_defective_odd_with_a_date_extra_still_exits_1_with_json(tmp_path: Path) -> None:
    """The failure path: the evidence decides the exit code, not the extra's type."""
    embodied = _fixture("valid-odd-trajectory-facet.json")
    embodied["odd"]["recorded_on"] = dt.date(2024, 5, 1)
    embodied["odd"]["verdict"] = "safe"
    capsule = _capsule(tmp_path, embodied)

    result = _run("odd", "show", "--capsule", str(capsule), "--json")

    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1, result.output
    payload = json.loads(result.output)
    assert payload["ok"] is False
    assert payload["error"] == "AdjudicationRefusedError"


def test_odd_show_json_with_mixed_key_types_in_an_extra(tmp_path: Path) -> None:
    """Edge: a nested extra mapping with int and str keys cannot be sorted."""
    embodied = _fixture("valid-odd-trajectory-facet.json")
    embodied["odd"]["labels"] = {1: "one", "two": 2}
    capsule = _capsule(tmp_path, embodied)

    result = _run("odd", "show", "--capsule", str(capsule), "--json")

    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["odd"]["labels"] == {"1": "one", "two": 2}
    assert payload["excursion_count"] == 2


def test_plain_json_output_is_still_key_sorted(tmp_path: Path) -> None:
    """Records without odd extras keep the byte-stable sorted layout."""
    capsule = _capsule(tmp_path, _fixture("valid-odd-trajectory-facet.json"))

    result = _run("odd", "show", "--capsule", str(capsule), "--json")

    assert result.exit_code == 0, result.output
    top_keys = list(json.loads(result.output))
    assert top_keys == sorted(top_keys)
