"""A pin that binds one run id to two roots is ambiguous, not verified (ADR-0147 D1).

``pin_baseline`` accepted two ``runs`` entries with the same ``run_id`` and
different roots, and ``verify_pin`` returned one result per entry; ``nova
assure-baseline verify`` reported only the first. A pin whose first entry
matched the capsule therefore exited 0 while another entry for the very same
run disagreed. A pin is meant to name *specific bytes* per run, so:

- building such a pin is refused (``BaselineError``);
- verifying a run that an existing pin names twice with different roots raises
  ``BaselineError`` (the CLI exits 2, "nothing verified"), without making the
  stored pin unreadable.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.assure.baseline import (
    BaselineError,
    BaselinePin,
    BaselineRun,
    baseline_run_from_capsule,
    facet_from_capsule,
    pin_baseline,
    supersede,
    verify_pin,
)
from novafabric.cli.main import app

_OTHER = "sha256:" + "b" * 64
_THIRD = "sha256:" + "c" * 64

runner = CliRunner()


@pytest.fixture()
def capsule_dir(tmp_path: Path) -> Path:
    d = tmp_path / "capsule"
    d.mkdir()
    (d / "capsule.yaml").write_text("run_id: run-8f2a\n", encoding="utf-8")
    (d / "outputs.txt").write_text("hello\n", encoding="utf-8")
    return d


def _ambiguous_doc(real_root: str) -> dict[str, object]:
    """A pin as a stored document: same run id, the real root first, a wrong one second."""
    return {
        "schema_version": "0.1.0",
        "baseline_id": "bl-dup",
        "runs": [
            {"run_id": "run-8f2a", "baseline_root": real_root},
            {"run_id": "run-8f2a", "baseline_root": _OTHER},
        ],
        "criterion": "goal",
        "pinned_at": "2026-07-01T00:00:00Z",
        "immutable": True,
    }


def test_pin_baseline_refuses_a_run_id_twice() -> None:
    with pytest.raises(BaselineError, match="more than once"):
        pin_baseline(
            "bl-dup",
            [
                BaselineRun(run_id="run-8f2a", baseline_root=_OTHER),
                BaselineRun(run_id="run-8f2a", baseline_root=_THIRD),
            ],
            "goal",
            pinned_at="2026-07-01T00:00:00Z",
        )


def test_pin_baseline_refuses_a_run_id_twice_from_dicts() -> None:
    with pytest.raises(BaselineError, match="run-8f2a"):
        pin_baseline(
            "bl-dup",
            [
                {"run_id": "run-8f2a", "baseline_root": _OTHER},
                {"run_id": "run-8f2a", "baseline_root": _OTHER},
            ],
            "goal",
            pinned_at="2026-07-01T00:00:00Z",
        )


def test_supersede_refuses_a_run_id_twice() -> None:
    previous = pin_baseline(
        "bl-1",
        [BaselineRun(run_id="r1", baseline_root=_OTHER)],
        "goal",
        pinned_at="2026-07-01T00:00:00Z",
    )
    with pytest.raises(BaselineError, match="more than once"):
        supersede(
            previous,
            [{"run_id": "r2", "baseline_root": _OTHER}, {"run_id": "r2", "baseline_root": _THIRD}],
            pinned_at="2026-08-01T00:00:00Z",
        )


def test_distinct_run_ids_are_still_accepted() -> None:
    pin = pin_baseline(
        "bl-two",
        [
            BaselineRun(run_id="r1", baseline_root=_OTHER),
            BaselineRun(run_id="r2", baseline_root=_OTHER),
        ],
        "goal",
        pinned_at="2026-07-01T00:00:00Z",
    )
    assert [r.run_id for r in pin.runs] == ["r1", "r2"]


def test_a_stored_ambiguous_pin_stays_readable(capsule_dir: Path) -> None:
    """A26: validation happens when building or verifying, never on reading."""
    real = baseline_run_from_capsule("run-8f2a", capsule_dir).baseline_root
    doc = _ambiguous_doc(real)
    pin = facet_from_capsule({"facets": {"baseline": doc}})
    assert pin is not None
    assert len(pin.runs) == 2
    assert len(BaselinePin.model_validate(doc).runs) == 2


def test_verify_pin_refuses_an_ambiguous_run(capsule_dir: Path) -> None:
    real = baseline_run_from_capsule("run-8f2a", capsule_dir).baseline_root
    pin = BaselinePin.model_validate(_ambiguous_doc(real))
    with pytest.raises(BaselineError, match="ambiguous"):
        verify_pin(pin, {"run-8f2a": capsule_dir})


def test_verify_pin_ignores_an_ambiguous_run_it_was_not_asked_about(capsule_dir: Path) -> None:
    real = baseline_run_from_capsule("run-8f2a", capsule_dir).baseline_root
    doc = _ambiguous_doc(real)
    doc["runs"] = [
        {"run_id": "run-8f2a", "baseline_root": real},
        {"run_id": "other", "baseline_root": _OTHER},
        {"run_id": "other", "baseline_root": _THIRD},
    ]
    results = verify_pin(BaselinePin.model_validate(doc), {"run-8f2a": capsule_dir})
    assert [(r.run_id, r.matches) for r in results] == [("run-8f2a", True)]


def test_an_identical_duplicate_entry_yields_one_result(capsule_dir: Path) -> None:
    real = baseline_run_from_capsule("run-8f2a", capsule_dir).baseline_root
    doc = _ambiguous_doc(real)
    doc["runs"] = [
        {"run_id": "run-8f2a", "baseline_root": real},
        {"run_id": "run-8f2a", "baseline_root": real},
    ]
    results = verify_pin(BaselinePin.model_validate(doc), {"run-8f2a": capsule_dir})
    assert len(results) == 1
    assert results[0].matches is True


def test_cli_verify_exits_two_on_an_ambiguous_pin(capsule_dir: Path, tmp_path: Path) -> None:
    real = baseline_run_from_capsule("run-8f2a", capsule_dir).baseline_root
    pin_file = tmp_path / "pin.json"
    pin_file.write_text(json.dumps(_ambiguous_doc(real)), encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "assure-baseline",
            "verify",
            "--pin",
            str(pin_file),
            "--capsule",
            str(capsule_dir),
            "--run",
            "run-8f2a",
        ],
    )
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert "ambiguous" in " ".join(result.output.split())


def test_cli_verify_still_exits_zero_on_a_single_matching_entry(
    capsule_dir: Path, tmp_path: Path
) -> None:
    """Control: the same capsule and real root, without the conflicting entry."""
    real = baseline_run_from_capsule("run-8f2a", capsule_dir).baseline_root
    doc = _ambiguous_doc(real)
    doc["runs"] = [{"run_id": "run-8f2a", "baseline_root": real}]
    pin_file = tmp_path / "pin.json"
    pin_file.write_text(json.dumps(doc), encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "assure-baseline",
            "verify",
            "--pin",
            str(pin_file),
            "--capsule",
            str(capsule_dir),
            "--run",
            "run-8f2a",
        ],
    )
    assert result.exit_code == 0, result.output
