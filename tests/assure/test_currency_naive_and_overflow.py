"""ADR-0166 D2 currency ledger: a naive timestamp or an out-of-range window is input, not a crash.

``nova assure-case`` and ``nova assure-coverage`` read a naive ``--as-of`` as UTC.
A naive ``last_refreshed`` in the ledger used to stay naive, so comparing the two
raised ``TypeError`` outside the commands' input handling: a traceback instead of a
report. A window so large the expiry left datetime's range raised ``OverflowError``
the same way. Both are now settled when the ledger is validated: naive reads as
UTC, and an unrepresentable window is a validation error (exit 2).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from novafabric.assure.currency import (
    CurrencyLedger,
    IntervalStatus,
    NodeCurrency,
    compute_interval_status,
    drift_records,
)
from novafabric.cli.main import app

runner = CliRunner()

UTC = timezone.utc


def _case() -> dict:
    return {
        "case_id": "C1",
        "nodes": [
            {"id": "G1", "type": "goal", "statement": "goal", "supported_by": ["S1"]},
            {"id": "S1", "type": "solution", "statement": "evidence",
             "evidence_refs": [{"ref": "capsule://run-1", "digest": "a" * 64}]},
        ],
    }


def _doc(tmp_path: Path, node: dict) -> Path:
    path = tmp_path / "case.json"
    path.write_text(json.dumps({
        "case": _case(),
        "resolvable_digests": ["a" * 64],
        "currency": {"nodes": [node]},
    }))
    return path


# ── model ────────────────────────────────────────────────────────────────


def test_a_naive_last_refreshed_is_read_as_utc() -> None:
    node = NodeCurrency(
        node_id="S1", last_refreshed="2026-01-01T00:00:00", evidence_window=86400
    )
    assert node.last_refreshed == datetime(2026, 1, 1, tzinfo=UTC)


def test_an_aware_last_refreshed_keeps_its_offset() -> None:
    node = NodeCurrency(
        node_id="S1", last_refreshed="2026-01-01T02:00:00+02:00", evidence_window=86400
    )
    assert node.last_refreshed.utcoffset() == timedelta(hours=2)
    assert node.last_refreshed == datetime(2026, 1, 1, tzinfo=UTC)


def test_naive_ledger_against_aware_as_of_gives_a_status() -> None:
    node = NodeCurrency(
        node_id="S1", last_refreshed="2026-01-01T00:00:00", evidence_window=86400
    )
    at = datetime(2026, 6, 1, tzinfo=UTC)
    assert compute_interval_status(node, as_of=at) is IntervalStatus.overdue


def test_a_naive_as_of_is_read_as_utc_too() -> None:
    node = NodeCurrency(
        node_id="S1", last_refreshed="2026-01-01T00:00:00Z", evidence_window=86400
    )
    # One second before expiry, given naive: still current, no TypeError.
    at = datetime(2026, 1, 1, 23, 59, 59)
    assert compute_interval_status(node, as_of=at) is IntervalStatus.current
    # Exactly at expiry is overdue, the boundary unchanged.
    assert (
        compute_interval_status(node, as_of=datetime(2026, 1, 2)) is IntervalStatus.overdue
    )


def test_an_expiry_past_the_date_range_is_a_validation_error() -> None:
    with pytest.raises(ValidationError, match="representable"):
        NodeCurrency(
            node_id="S1",
            last_refreshed="9999-12-01T00:00:00Z",
            evidence_window=timedelta(days=365),
        )


def test_a_due_lead_past_the_date_range_is_a_validation_error() -> None:
    with pytest.raises(ValidationError, match="representable"):
        NodeCurrency(
            node_id="S1",
            last_refreshed="0001-01-02T00:00:00Z",
            evidence_window=timedelta(0),
            due_lead=timedelta(days=30),
        )


def test_drift_records_work_on_a_naive_ledger() -> None:
    ledger = CurrencyLedger.model_validate(
        {"nodes": [{"node_id": "S1", "last_refreshed": "2026-01-01T00:00:00",
                    "evidence_window": 86400}]}
    )
    records = drift_records(ledger, as_of=datetime(2026, 6, 1, tzinfo=UTC))
    assert [r.node_id for r in records] == ["S1"]


# ── CLI ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("command", ["assure-case", "assure-coverage"])
def test_cli_naive_ledger_reports_instead_of_crashing(tmp_path: Path, command: str) -> None:
    doc = _doc(tmp_path, {"node_id": "S1", "last_refreshed": "2026-01-01T00:00:00",
                          "evidence_window": 86400})
    result = runner.invoke(
        app, [command, str(doc), "--as-of", "2026-06-01T00:00:00Z", "--json"]
    )
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    if command == "assure-case":
        assert payload["currency"] == {"S1": "overdue"}
    else:
        assert payload["overdue_nodes"] == ["S1"]


@pytest.mark.parametrize("command", ["assure-case", "assure-coverage"])
def test_cli_out_of_range_window_exits_two(tmp_path: Path, command: str) -> None:
    doc = _doc(tmp_path, {"node_id": "S1", "last_refreshed": "9999-12-01T00:00:00Z",
                          "evidence_window": 365 * 86400})
    result = runner.invoke(app, [command, str(doc), "--as-of", "2026-06-01T00:00:00Z"])
    assert isinstance(result.exception, SystemExit), result.output
    assert result.exit_code == 2, result.output
