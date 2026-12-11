"""ADR-0147 D7 / NF-159: an out-of-range date is a named error, never a traceback.

``timedelta`` and datetime arithmetic raise ``OverflowError`` past year 9999 (and
before year 1). ``OverflowError`` is not a ``ValueError``, so it escaped both
``AttestationError`` handlers in ``nova assure-run`` as a traceback: a huge
``--cadence``, a ``ran_at`` near the end of the range, or a timestamp whose UTC
form falls before year 1.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.assure.attestation import (
    AssuranceAttestation,
    AttestationError,
    check_overdue,
    record_run,
)
from novafabric.cli.main import app

runner = CliRunner()
DAY = 86400


# ── library ──────────────────────────────────────────────────────────────


def test_a_normal_cadence_still_derives_next_due() -> None:
    att = record_run("nightly", ran_at="2026-07-12T00:00:00Z", cadence_seconds=DAY)
    assert att.next_due == "2026-07-13T00:00:00Z"


@pytest.mark.parametrize(
    ("ran_at", "cadence"),
    [
        ("2026-07-12T00:00:00Z", 10**20),  # timedelta itself overflows
        ("2026-07-12T00:00:00Z", 10**13),  # timedelta fits, the sum passes year 9999
        ("9999-12-31T23:59:59Z", 1),  # the last second plus one
    ],
)
def test_record_refuses_a_next_due_past_the_date_range(ran_at: str, cadence: int) -> None:
    with pytest.raises(AttestationError, match="representable"):
        record_run("nightly", ran_at=ran_at, cadence_seconds=cadence)


def test_the_last_representable_next_due_is_accepted() -> None:
    att = record_run("nightly", ran_at="9999-12-31T23:59:58Z", cadence_seconds=1)
    assert att.next_due == "9999-12-31T23:59:59Z"


def test_a_timestamp_before_year_one_in_utc_is_a_named_error() -> None:
    with pytest.raises(AttestationError, match="representable"):
        record_run("nightly", ran_at="0001-01-01T00:00:00+01:00", cadence_seconds=DAY)


def test_check_refuses_a_stored_cadence_past_the_date_range() -> None:
    stored = AssuranceAttestation.model_validate(
        {
            "schedule_id": "nightly",
            "ran_at": "2026-07-12T00:00:00Z",
            "next_due": "2026-07-13T00:00:00Z",
            "cadence_seconds": 10**20,
        }
    )
    with pytest.raises(AttestationError, match="representable"):
        check_overdue(stored, now="2026-07-14T00:00:00Z")


def test_check_refuses_a_now_before_year_one_in_utc() -> None:
    att = record_run("nightly", ran_at="2026-07-12T00:00:00Z", cadence_seconds=DAY)
    with pytest.raises(AttestationError, match="representable"):
        check_overdue(att, now="0001-01-01T00:00:00+05:00")


# ── CLI ──────────────────────────────────────────────────────────────────


def test_cli_record_with_a_huge_cadence_exits_two(tmp_path: Path) -> None:
    result = runner.invoke(app, [
        "assure-run", "record", "--schedule", "nightly",
        "--ran-at", "2026-07-12T00:00:00Z", "--cadence", str(10**15),
        "--out", str(tmp_path / "att.json"),
    ])
    assert isinstance(result.exception, SystemExit), result.output
    assert result.exit_code == 2, result.output
    assert not (tmp_path / "att.json").exists()


def test_cli_check_with_a_huge_stored_cadence_exits_two(tmp_path: Path) -> None:
    doc = tmp_path / "att.json"
    doc.write_text(json.dumps({
        "schedule_id": "nightly",
        "ran_at": "2026-07-12T00:00:00Z",
        "next_due": "2026-07-13T00:00:00Z",
        "cadence_seconds": 10**20,
    }))
    result = runner.invoke(app, [
        "assure-run", "check", "--attestation", str(doc), "--now", "2026-07-14T00:00:00Z",
    ])
    assert isinstance(result.exception, SystemExit), result.output
    assert result.exit_code == 2, result.output
