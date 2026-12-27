"""Unit coverage for the serve report builders' populated and error paths.

The existing tests/serve/test_reports.py exercises the empty / no-db early
returns; this file covers the populated-DB query paths, the per-filter
branches, the score-JSON parsing (valid + malformed), the capsule-compare
manifest paths, and the broken-DB exception fallbacks — the bulk of the
previously-uncovered surface in ``novafabric.serve.reports`` (item #4 tranche).
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest

from novafabric.registry.store import init_schema
from novafabric.serve.reports import (
    EVAL_REGRESSION_COLS,
    POLICY_AUDIT_COLS,
    RELEASE_COMPARISON_COLS,
    SEAL_VERIFICATION_COLS,
    ReportNotFoundError,
    ReportSourceUnreadableError,
    report_capsule_compare,
    report_eval_regression,
    report_policy_audit,
    report_release_comparison,
    report_seal_verification,
)


def _db(tmp_path: Path, name: str = "reports.db") -> Path:
    return tmp_path / name


# --------------------------------------------------------------------------- #
# report_eval_regression
# --------------------------------------------------------------------------- #

def _make_eval_db(path: Path) -> None:
    con = sqlite3.connect(str(path))
    con.execute(
        "CREATE TABLE eval_results "
        "(suite_name TEXT, passed INTEGER, score_json TEXT, run_at TEXT, "
        " novafabric_version TEXT)"
    )
    con.executemany(
        "INSERT INTO eval_results VALUES (?,?,?,?,?)",
        [
            ("gaia", 1, '{"score": 0.9}', "2026-05-01T00:00:00Z", "0.50.0"),
            ("gaia", 0, "not-json", "2026-05-02T00:00:00Z", "0.51.0"),
            ("swe", 1, None, "2026-05-03T00:00:00Z", "0.51.0"),
        ],
    )
    con.commit()
    con.close()


def test_eval_regression_populated_and_score_parsing(tmp_path: Path) -> None:
    db = _db(tmp_path)
    _make_eval_db(db)
    cols, rows = report_eval_regression(db)
    assert cols == EVAL_REGRESSION_COLS
    assert len(rows) == 3
    by_suite = {(r["suite_name"], r["run_at"]): r for r in rows}
    # valid JSON score parsed
    assert by_suite[("gaia", "2026-05-01T00:00:00Z")]["score"] == 0.9
    assert by_suite[("gaia", "2026-05-01T00:00:00Z")]["passed"] is True
    # malformed JSON -> score None
    assert by_suite[("gaia", "2026-05-02T00:00:00Z")]["score"] is None
    # null score_json -> score None
    assert by_suite[("swe", "2026-05-03T00:00:00Z")]["score"] is None


@pytest.mark.parametrize(
    "stored", ["NaN", "Infinity", "1e999", "1" + "0" * 400, "true", '"0.9"']
)
def test_eval_regression_answers_no_score_for_what_is_not_a_finite_number(
    tmp_path: Path, stored: str
) -> None:
    db = _db(tmp_path)
    _make_eval_db(db)
    con = sqlite3.connect(str(db))
    con.execute(
        "INSERT INTO eval_results VALUES ('bad', 1, ?, '2026-05-04T00:00:00Z', '0.51.0')",
        (f'{{"score": {stored}}}',),
    )
    con.commit()
    con.close()
    _, rows = report_eval_regression(db, suite="bad")
    assert [r["score"] for r in rows] == [None]


def test_eval_regression_filters(tmp_path: Path) -> None:
    db = _db(tmp_path)
    _make_eval_db(db)
    _, rows = report_eval_regression(
        db, from_ts="2026-05-02T00:00:00Z", to_ts="2026-05-03T00:00:00Z", suite="swe"
    )
    assert [r["suite_name"] for r in rows] == ["swe"]


def test_eval_regression_broken_db_returns_empty(tmp_path: Path) -> None:
    db = _db(tmp_path, "empty.db")
    db.write_text("")  # exists but has no eval_results table -> sqlite error path
    cols, rows = report_eval_regression(db)
    assert cols == EVAL_REGRESSION_COLS
    assert rows == []


# --------------------------------------------------------------------------- #
# report_policy_audit
# --------------------------------------------------------------------------- #

def test_policy_audit_populated_and_filters(tmp_path: Path) -> None:
    db = _db(tmp_path)
    con = sqlite3.connect(str(db))
    con.execute(
        "CREATE TABLE policy_checks "
        "(policy_id TEXT, run_id TEXT, result TEXT, message TEXT, checked_at TEXT)"
    )
    con.executemany(
        "INSERT INTO policy_checks VALUES (?,?,?,?,?)",
        [
            ("p1", "r1", "allow", "ok", "2026-05-01T00:00:00Z"),
            ("p1", "r2", "deny", "blocked", "2026-05-02T00:00:00Z"),
            ("p2", "r3", "allow", "ok", "2026-05-03T00:00:00Z"),
        ],
    )
    con.commit()
    con.close()

    cols, rows = report_policy_audit(db)
    assert cols == POLICY_AUDIT_COLS
    assert len(rows) == 3
    _, denied = report_policy_audit(
        db, policy_id="p1", result="deny",
        from_ts="2026-05-01T00:00:00Z", to_ts="2026-05-09T00:00:00Z",
    )
    assert [r["run_id"] for r in denied] == ["r2"]


def test_policy_audit_broken_db_returns_empty(tmp_path: Path) -> None:
    db = _db(tmp_path, "bad.db")
    db.write_text("")
    cols, rows = report_policy_audit(db)
    assert cols == POLICY_AUDIT_COLS and rows == []


# --------------------------------------------------------------------------- #
# report_seal_verification
# --------------------------------------------------------------------------- #

def test_seal_verification_populated_and_filters(tmp_path: Path) -> None:
    db = _db(tmp_path)
    con = sqlite3.connect(str(db))
    con.execute(
        "CREATE TABLE seal_proposals "
        "(capsule_id TEXT, proposer TEXT, status TEXT, proposed_at TEXT)"
    )
    con.executemany(
        "INSERT INTO seal_proposals VALUES (?,?,?,?)",
        [
            ("c1", "alice", "approved", "2026-05-01T00:00:00Z"),
            ("c2", "bob", "pending", "2026-05-05T00:00:00Z"),
        ],
    )
    con.commit()
    con.close()

    cols, rows = report_seal_verification(db)
    assert cols == SEAL_VERIFICATION_COLS
    assert len(rows) == 2
    _, windowed = report_seal_verification(
        db, from_ts="2026-05-03T00:00:00Z", to_ts="2026-05-09T00:00:00Z"
    )
    assert [r["capsule_id"] for r in windowed] == ["c2"]


def test_seal_verification_broken_db_returns_empty(tmp_path: Path) -> None:
    db = _db(tmp_path, "bad.db")
    db.write_text("")
    cols, rows = report_seal_verification(db)
    assert cols == SEAL_VERIFICATION_COLS and rows == []


# --------------------------------------------------------------------------- #
# report_capsule_compare
# --------------------------------------------------------------------------- #

def _write_capsule(base: Path, run_id: str, **fields: object) -> None:
    d = base / run_id
    d.mkdir(parents=True)
    lines = [f"run_id: {run_id}"] + [f"{k}: {v}" for k, v in fields.items()]
    (d / "capsule.yaml").write_text("\n".join(lines) + "\n")


def test_capsule_compare_changed_and_unchanged_fields(tmp_path: Path) -> None:
    caps = tmp_path / "capsules"
    _write_capsule(caps, "runA", status="ok", exit_code=0, model_call_count=3)
    _write_capsule(caps, "runB", status="ok", exit_code=1, model_call_count=3)
    cols, rows = report_capsule_compare(caps, "runA", "runB")
    assert cols == ["field", "value_a", "value_b", "changed"]
    by_field = {r["field"]: r for r in rows}
    # exit_code differs -> changed True; status/model_call_count equal -> changed False
    assert by_field["exit_code"]["changed"] is True
    assert by_field["status"]["changed"] is False
    assert by_field["model_call_count"]["changed"] is False


def test_capsule_compare_unknown_run_is_not_found(tmp_path: Path) -> None:
    caps = tmp_path / "capsules"
    _write_capsule(caps, "runA", status="ok")
    for pair in (("nope1", "nope2"), ("runA", "nope"), ("", "runA")):
        with pytest.raises(ReportNotFoundError) as raised:
            report_capsule_compare(caps, *pair)
        assert raised.value.status_code == 404


def test_capsule_compare_malformed_manifest_is_not_unchanged(tmp_path: Path) -> None:
    caps = tmp_path / "capsules"
    d = caps / "runBad"
    d.mkdir(parents=True)
    # Invalid YAML -> load_capsule_manifest raises -> nothing to compare.
    (d / "capsule.yaml").write_text("run_id: runBad\n  : : bad: [unclosed\n")
    _, rows = report_capsule_compare(caps, "runBad", "runBad")
    assert all(r["value_a"] is None and r["value_b"] is None for r in rows)
    assert all(r["changed"] is None for r in rows)


# --------------------------------------------------------------------------- #
# report_release_comparison
# --------------------------------------------------------------------------- #

def _release_db(tmp_path: Path, *rows: tuple[str, str, object]) -> Path:
    """A registry as the product creates it; rows are (suite, version, score)."""
    db = _db(tmp_path, "release.db")
    con = sqlite3.connect(str(db))
    init_schema(con)
    con.executemany(
        "INSERT INTO eval_results (id, asset_id, suite_name, passed, score_json, run_at) "
        "VALUES (?, 'a', ?, 1, ?, ?)",
        [
            (str(i), suite, json.dumps({"score": score, "novafabric_version": version}),
             f"2026-05-{i + 1:02d}T00:00:00Z")
            for i, (suite, version, score) in enumerate(rows)
        ],
    )
    con.commit()
    con.close()
    return db


def test_release_comparison_delta_and_regression(tmp_path: Path) -> None:
    db = _release_db(tmp_path, ("gaia", "vA", 0.5), ("gaia", "vA", 0.95), ("gaia", "vB", 0.8))
    cols, rows = report_release_comparison(db, "vA", "vB")
    assert cols == RELEASE_COMPARISON_COLS
    assert rows == [{
        "suite_name": "gaia", "score_a": 0.95, "score_b": 0.8, "delta": -0.15,
        "regression": True, "evaluated": True, "reason": None,
    }]


def test_release_comparison_without_a_score_is_not_evaluated(tmp_path: Path) -> None:
    db = _release_db(tmp_path, ("gaia", "vA", 0.9), ("gaia", "vB", None), ("swe", "vA", 0.1))
    _, rows = report_release_comparison(db, "vA", "vB")
    by_suite = {r["suite_name"]: r for r in rows}
    assert by_suite["gaia"]["evaluated"] is False
    assert by_suite["gaia"]["reason"] == "no numeric score for vB"
    assert by_suite["swe"]["evaluated"] is False
    assert by_suite["swe"]["reason"] == "no result for vB"


@pytest.mark.parametrize(
    "score",
    [float("nan"), float("inf"), float("-inf"), True, 10**400],
    ids=["nan", "inf", "-inf", "bool", "too-large"],
)
@pytest.mark.parametrize("side", ["vA", "vB"])
def test_release_comparison_newest_score_that_is_no_finite_number_is_not_evaluated(
    tmp_path: Path, side: str, score: object
) -> None:
    # The newest result of *side* stands: an older score must not replace it.
    db = _release_db(
        tmp_path, ("gaia", "vA", 0.9), ("gaia", "vB", 0.9), ("gaia", side, score)
    )
    _, rows = report_release_comparison(db, "vA", "vB")
    other = "score_b" if side == "vA" else "score_a"
    mine = "score_a" if side == "vA" else "score_b"
    assert rows == [{
        "suite_name": "gaia", mine: None, other: 0.9, "delta": None,
        "regression": False, "evaluated": False, "reason": f"no numeric score for {side}",
    }]


def test_release_comparison_unknown_version_is_not_found(tmp_path: Path) -> None:
    db = _release_db(tmp_path, ("gaia", "vA", 0.9))
    for path in (db, tmp_path / "absent.db"):
        with pytest.raises(ReportNotFoundError) as raised:
            report_release_comparison(path, "vA", "does-not-exist")
        assert raised.value.status_code == 404


def test_release_comparison_reads_what_an_eval_run_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.capture.teardown import novafabric_version
    from novafabric.eval import runner

    monkeypatch.setattr(
        runner, "get_asset",
        lambda *a, **k: {"id": "a", "version": "1", "spec_json": '{"spec": {"evals": ["s"]}}'},
    )
    db = tmp_path / "registry.db"
    runner.run_evals("agent", "1", db_path=db)
    version = novafabric_version()
    _, rows = report_release_comparison(db, version, version)
    assert [r["suite_name"] for r in rows] == ["s"]


def test_release_comparison_without_the_table_is_not_found(tmp_path: Path) -> None:
    db = _db(tmp_path, "bad.db")
    db.write_text("")
    with pytest.raises(ReportNotFoundError):
        report_release_comparison(db, "a", "b")


@pytest.mark.parametrize(
    ("report", "args"),
    [
        (report_eval_regression, ()),
        (report_policy_audit, ()),
        (report_seal_verification, ()),
        (report_release_comparison, ("a", "b")),
    ],
)
def test_an_unreadable_database_is_not_an_empty_report(
    tmp_path: Path, report: Callable[..., object], args: tuple[str, ...]
) -> None:
    db = _db(tmp_path, "corrupt.db")
    db.write_bytes(b"not a database" * 100)
    with pytest.raises(ReportSourceUnreadableError) as raised:
        report(db, *args)
    assert raised.value.status_code == 503
