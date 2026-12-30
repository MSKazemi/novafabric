"""The run reports stay bounded when there is no runs index.

A report over more capsules than one request reads states no total, and run
history, which lists rows, says what it left out.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import capsule_loader  # noqa: E402

from .test_list_fallback_bound import (  # noqa: E402
    AUTH,
    LIMIT,
    _local_mode,  # noqa: F401
    _store,
    large,  # noqa: F401
    reads,  # noqa: F401
    small,  # noqa: F401
)

AGGREGATES = ["cost-burn", "throughput", "executive-summary"]


@pytest.mark.parametrize("report", AGGREGATES)
def test_a_total_over_part_of_the_store_is_refused(
    large: TestClient,  # noqa: F811
    reads: list[str],  # noqa: F811
    report: str,
) -> None:
    body = large.get(f"/api/reports/{report}", headers=AUTH).json()

    assert body["rows"] == [] and body["count"] == 0
    verdict = body["aggregate"]
    assert verdict["computable"] is False
    assert verdict["condition"] == "truncated_source"
    assert str(LIMIT + 2) in verdict["reason"] and "reindex" in verdict["remedy"]
    assert reads == []


@pytest.mark.parametrize("report", AGGREGATES)
@pytest.mark.parametrize("path", ["?format=csv", "/export?format=html"])
def test_no_file_carries_a_refused_total(
    large: TestClient,  # noqa: F811
    report: str,
    path: str,
) -> None:
    response = large.get(f"/api/reports/{report}{path}", headers=AUTH)

    assert response.status_code == 409, response.text
    assert response.json()["aggregate"]["condition"] == "truncated_source"


@pytest.mark.parametrize("report", AGGREGATES)
def test_a_store_at_the_limit_is_summed(small: TestClient, report: str) -> None:  # noqa: F811
    body = small.get(f"/api/reports/{report}", headers=AUTH).json()

    assert body["aggregate"]["computable"] is True and body["rows"]


def test_run_history_reads_a_bounded_number_and_says_so(
    large: TestClient,  # noqa: F811
    reads: list[str],  # noqa: F811
) -> None:
    body = large.get("/api/reports/run-history", headers=AUTH).json()

    assert len(reads) == LIMIT and body["count"] == LIMIT
    assert body["total"] is None
    assert body["truncation"]["on_disk"] == LIMIT + 2
    assert body["notes"] == [body["truncation"]["reason"]]


def test_run_history_csv_and_export_say_so(large: TestClient) -> None:  # noqa: F811
    csv_file = large.get("/api/reports/run-history?format=csv", headers=AUTH)
    export = large.get("/api/reports/run-history/export?format=html", headers=AUTH)

    assert "run-history-partial.csv" in csv_file.headers["content-disposition"]
    assert csv_file.headers["x-nova-report-truncated"] == "true"
    assert csv_file.headers["x-nova-report-rows"] == str(LIMIT)
    assert len(csv_file.text.strip().splitlines()) == LIMIT + 1
    assert f"only {LIMIT} of the {LIMIT + 2}" in export.text


def test_run_history_of_a_whole_store_carries_no_notice(small: TestClient) -> None:  # noqa: F811
    body = small.get("/api/reports/run-history", headers=AUTH).json()
    csv_file = small.get("/api/reports/run-history?format=csv", headers=AUTH)

    assert "truncation" not in body and "notes" not in body
    assert 'filename="run-history.csv"' in csv_file.headers["content-disposition"]
    assert "x-nova-report-truncated" not in csv_file.headers
    assert csv_file.text.splitlines()[0].endswith(",seal_invalid,capture_gaps")


def test_run_history_csv_holds_every_run_read(tmp_path: Path) -> None:
    """The index-less CSV is one read, not the first page of it."""
    from novafabric.serve import reports

    root = _store(tmp_path, LIMIT)

    text = "".join(reports.iter_run_history_csv(root, page_size=1))

    assert len(text.strip().splitlines()) == LIMIT + 1


@pytest.mark.parametrize(
    "report", ["report_cost_burn", "report_throughput", "report_executive_summary"]
)
def test_a_report_reads_nothing_it_cannot_total(
    tmp_path: Path,
    reads: list[str],  # noqa: F811
    report: str,
) -> None:
    """Also when an index exists and its query fails: the scan is bounded too."""
    from novafabric.serve import reports

    root = _store(tmp_path, LIMIT + 1)

    with pytest.raises(capsule_loader.TooManyCapsulesError):
        getattr(reports, report)(root)
    assert reads == []
