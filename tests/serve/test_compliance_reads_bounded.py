"""ADR-0339 read limits on the routes that load a manifest, a report or a stream whole.

Each file is tested at exactly the limit, one byte over it, and on a server with no limit.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.energy import ActionRef, unavailable_receipt  # noqa: E402
from novafabric.energy._attribution import RECEIPTS_FILE  # noqa: E402
from novafabric.kg.alias_resolver import AliasEntry, AliasTableResolver  # noqa: E402
from novafabric.registry.store import get_connection, init_schema  # noqa: E402
from novafabric.serve import reports  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.trust.ledger._checkpoint import checkpoint_path  # noqa: E402
from novafabric.trust.ledger._verify import LedgerExit, verify_ledger  # noqa: E402

TOKEN = "compliance-limit-" + "token-0123456789abcdefABCDEF"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
RUN = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
LIMIT = 20_000
MANIFEST = (
    f"run_id: {RUN}\nexit_code: 0\n"
    "asset:\n  domain: finance\n  description: scores loan applications\n"
)
RECEIPT_ROUTE = ("GET", f"/api/runs/{RUN}/energy", None)
LEDGER_ROUTE = ("GET", f"/api/runs/{RUN}/ledger", None)
SAFETY_ROUTE = ("GET", f"/api/runs/{RUN}/safety-case", None)
CLASSIFY_ROUTE = ("GET", f"/api/governance/classify?run_id={RUN}", None)
ANNEX_ROUTE = ("GET", f"/api/compliance/annex-iv?run_id={RUN}&deployment_id=d", None)
NIS2_ROUTE = ("GET", f"/api/compliance/nis2?run_id={RUN}&incident_id=i", None)
ROPA_ROUTE = ("POST", "/api/compliance/export/ropa", {"run_id": RUN})
NIST_ROUTE = ("POST", "/api/compliance/export/nist-rmf", {"run_id": RUN})

EVENTS = ("tool-permission-events.jsonl", "tool_permission_events.jsonl")
REDACTIONS = ("redaction-manifest.json", "redaction_manifest.json")
CASES = [
    *(
        (route, "capsule.yaml")
        for route in (
            SAFETY_ROUTE, CLASSIFY_ROUTE, ANNEX_ROUTE, NIS2_ROUTE, ROPA_ROUTE, NIST_ROUTE
        )
    ),
    (SAFETY_ROUTE, "completeness.json"),
    (SAFETY_ROUTE, "criterion-bindings.json"),
    (SAFETY_ROUTE, "attestations/reperformance.json"),
    (SAFETY_ROUTE, "eval-results/suite.json"),
    *((NIS2_ROUTE, name) for name in EVENTS),
    *((ANNEX_ROUTE, name) for name in ("scores.jsonl", "human_approvals.jsonl", *EVENTS)),
    *((ROPA_ROUTE, name) for name in REDACTIONS),
    *((NIST_ROUTE, name) for name in (*REDACTIONS, *EVENTS)),
    (NIST_ROUTE, "audit_coverage.json"),
    (NIST_ROUTE, "eval_result.json"),
    (NIST_ROUTE, "regression_report.json"),
    (LEDGER_ROUTE, "trace.jsonl"),
    (LEDGER_ROUTE, ".ledger/trace.chain.json"),
    (LEDGER_ROUTE, ".ledger/checkpoint.json"),
]


def _run(tmp_path: Path) -> Path:
    cdir = tmp_path / "runs" / RUN
    cdir.mkdir(parents=True)
    (cdir / "capsule.yaml").write_text(MANIFEST, encoding="utf-8")
    return cdir


def _fill(cdir: Path, name: str, size: int) -> None:
    """Write *name* as a well-formed file of exactly *size* bytes."""
    path = cdir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if name == "capsule.yaml":
        text = MANIFEST + "# "
        text += "x" * (size - len(text) - 1) + "\n"
    else:
        empty = json.dumps({"pad": ""}) + "\n"
        text = json.dumps({"pad": "x" * (size - len(empty))}) + "\n"
    path.write_text(text, encoding="utf-8")
    assert path.stat().st_size == size


def _client(tmp_path: Path, **limits: int) -> TestClient:
    app = create_app(
        token=TOKEN,
        capsule_dir=tmp_path / "runs",
        db_path=tmp_path / "registry.db",
        static_dir=None,
        loopback_bind=True,
        **limits,
    )
    return TestClient(app, base_url="http://127.0.0.1")


def _ask(tmp_path: Path, route: tuple[str, str, Any], **limits: int) -> Any:
    method, url, body = route
    return _client(tmp_path, **limits).request(method, url, json=body, headers=AUTH)


BYTES = {"max_diff_bytes": LIMIT, "max_diff_manifest_bytes": LIMIT}


@pytest.mark.parametrize(("route", "name"), CASES)
def test_a_file_is_answered_at_the_limit_and_refused_one_byte_over_it(
    tmp_path: Path, route: tuple[str, str, Any], name: str
) -> None:
    cdir = _run(tmp_path)
    _fill(cdir, name, LIMIT)
    at = _ask(tmp_path, route, **BYTES)
    assert at.status_code == 200, at.text

    _fill(cdir, name, LIMIT + 1)
    over = _ask(tmp_path, route, **BYTES)
    assert over.status_code == 413, over.text
    detail = over.json()["detail"]
    option = "--max-diff-manifest-bytes" if name == "capsule.yaml" else "--max-diff-bytes"
    assert name in detail and option in detail and f"{LIMIT:,}" in detail

    assert _ask(tmp_path, route).status_code == 200  # a local server has no limit


def _receipts(cdir: Path, count: int) -> int:
    receipt = unavailable_receipt(
        action_ref=ActionRef(kind="model_call", id=RUN),
        run_id=RUN,
        capsule_id="sha256:" + "a" * 64,
        node_id="n1",
        counters_available=(),
    )
    line = json.dumps(receipt.to_record()) + "\n"
    (cdir / RECEIPTS_FILE).write_text(line * count, encoding="utf-8")
    return len(line) * count


def test_energy_receipts_at_the_limit_are_all_returned_and_over_it_refused(
    tmp_path: Path,
) -> None:
    cdir = _run(tmp_path)
    size = _receipts(cdir, 3)
    at = _ask(tmp_path, RECEIPT_ROUTE, max_diff_bytes=size)
    assert at.status_code == 200, at.text
    assert len(at.json()["receipts"]) == 3
    assert at.json()["receipts"] == _ask(tmp_path, RECEIPT_ROUTE).json()["receipts"]

    over = _ask(tmp_path, RECEIPT_ROUTE, max_diff_bytes=size - 1)
    assert over.status_code == 413, over.text
    assert RECEIPTS_FILE in over.json()["detail"]


def test_the_record_limit_counts_the_lines_of_a_stream(tmp_path: Path) -> None:
    cdir = _run(tmp_path)
    (cdir / "trace.jsonl").write_text("{}\n" * 3, encoding="utf-8")
    assert _ask(tmp_path, LEDGER_ROUTE, max_diff_calls=3).status_code == 200
    over = _ask(tmp_path, LEDGER_ROUTE, max_diff_calls=2)
    assert over.status_code == 413
    assert "trace.jsonl" in over.json()["detail"]
    assert "--max-diff-calls" in over.json()["detail"]


def test_a_file_of_many_small_values_is_refused_by_the_value_limit(tmp_path: Path) -> None:
    cdir = _run(tmp_path)
    (cdir / "eval_result.json").write_text(json.dumps({"pad": [{}] * 1_000}), encoding="utf-8")
    over = _ask(tmp_path, NIST_ROUTE, max_diff_values=500)
    assert over.status_code == 413
    assert "eval_result.json" in over.json()["detail"]
    assert "--max-diff-values" in over.json()["detail"]


def test_a_linked_file_is_held_to_the_size_of_its_target(tmp_path: Path) -> None:
    """A link below the top level is not refused by the run lookup."""
    cdir = _run(tmp_path)
    _fill(tmp_path, "target.json", LIMIT + 1)
    (cdir / "eval-results").mkdir()
    (cdir / "eval-results" / "suite.json").symlink_to(tmp_path / "target.json")
    over = _ask(tmp_path, SAFETY_ROUTE, **BYTES)
    assert over.status_code == 413
    assert "eval-results/suite.json" in over.json()["detail"]


@pytest.mark.parametrize("stream", ["../other/trace", "/etc/x", "a/b"])
def test_a_ledger_stream_that_is_a_path_is_never_opened(tmp_path: Path, stream: str) -> None:
    cdir = _run(tmp_path)
    head = {"stream": stream, "head_link_hash": "sha256:" + "0" * 64, "record_count": 0}
    path = checkpoint_path(cdir)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"streams": [head]}), encoding="utf-8")
    verdict = verify_ledger(cdir)
    assert verdict.exit is LedgerExit.TAMPER
    assert verdict.reasons == ["checkpoint holds a malformed stream head"]


@pytest.fixture
def asset_with_evals(tmp_path: Path) -> Path:
    (tmp_path / "runs").mkdir()
    db = tmp_path / "registry.db"
    conn = get_connection(db)
    init_schema(conn)
    conn.execute(
        "INSERT INTO assets (id, name, asset_type, version, status, spec_json, created_at)"
        " VALUES ('a1', 'asset-one', 'model', '1.0.0', 'development', '{}', '2026-01-01')"
    )
    conn.executemany(
        "INSERT INTO eval_results (id, asset_id, suite_name, passed, score_json, run_at)"
        " VALUES (?, 'a1', 'smoke', 1, '{}', ?)",
        [(f"ev{i}", f"{i:04d}") for i in range(501)],
    )
    conn.commit()
    conn.close()
    return tmp_path


@pytest.mark.parametrize(("removed", "shown", "cut"), [(498, 3, False), (1, 500, False),
                                                       (0, 500, True)])
def test_eval_results_by_name_and_version_say_when_they_are_cut(
    asset_with_evals: Path, removed: int, shown: int, cut: bool
) -> None:
    conn = get_connection(asset_with_evals / "registry.db")
    conn.execute("DELETE FROM eval_results WHERE run_at < ?", (f"{removed:04d}",))
    conn.commit()
    conn.close()
    body = _ask(asset_with_evals, ("GET", "/api/assets/asset-one/1.0.0", None)).json()
    assert len(body["eval_results"]) == shown
    assert body["eval_results"][0]["run_at"] == "0500"  # the newest is always there
    assert body["eval_results_total"] == 501 - removed
    assert body["eval_results_truncated"] is cut


def test_eval_limit_over_the_cap_is_422(asset_with_evals: Path) -> None:
    route = ("GET", "/api/assets/asset-one/1.0.0?eval_limit=501", None)
    assert _ask(asset_with_evals, route).status_code == 422


def _alias(alias: str, canonical: str) -> AliasEntry:
    return AliasEntry(
        alias=alias, canonical=canonical, entity_type="model", created_at=datetime.now(UTC)
    )


def test_aliases_over_the_row_limit_are_refused_not_cut_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "runs").mkdir()
    db = tmp_path / "alias.db"
    monkeypatch.setenv("NOVA_KG_ALIAS_DB", str(db))
    monkeypatch.setattr(reports, "MAX_REPORT_ROWS", 3)
    table = AliasTableResolver(db)
    everything = ("GET", "/api/kg/aliases", None)
    large = ("GET", "/api/kg/aliases?canonical=large", None)
    small = ("GET", "/api/kg/aliases?canonical=small", None)

    table.bulk_register([_alias("only", "small"), _alias("a", "large"), _alias("b", "large")])
    at = _ask(tmp_path, everything)
    assert (at.status_code, at.json()["count"]) == (200, 3)

    table.register(_alias("c", "large"))
    over = _ask(tmp_path, everything)
    assert over.status_code == 413
    assert "nova kg alias list" in over.json()["detail"]
    for route, count in ((large, 3), (small, 1)):
        one = _ask(tmp_path, route)
        assert (one.status_code, one.json()["count"]) == (200, count)

    table.register(_alias("d", "large"))
    assert _ask(tmp_path, large).status_code == 413


def test_the_safety_case_holds_the_streams_it_reads_for_completeness(tmp_path: Path) -> None:
    cdir = _run(tmp_path)
    _fill(cdir, "model-calls.jsonl", LIMIT + 1)
    # Without an assertion the case does not read the streams, so they set no limit.
    assert _ask(tmp_path, SAFETY_ROUTE, **BYTES).status_code == 200

    (cdir / "completeness.json").write_text("{}", encoding="utf-8")
    over = _ask(tmp_path, SAFETY_ROUTE, **BYTES)
    assert over.status_code == 413, over.text
    assert "model-calls.jsonl" in over.json()["detail"]
    assert _ask(tmp_path, SAFETY_ROUTE).status_code == 200  # a local server has no limit
