"""Dashboard lists with a row limit: a cut list says so, an answer about a whole is refused."""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.registry.store import get_connection, init_schema  # noqa: E402
from novafabric.serve import reports  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "list-limit-" + "token-0123456789abcdefABCDEF"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
LISTED = reports.MAX_LISTED_ROWS


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_SERVER_ALLOWED_HOSTS", "127.0.0.1")
    (tmp_path / "runs").mkdir()
    conn = get_connection(tmp_path / "registry.db")
    init_schema(conn)
    conn.close()
    app = create_app(
        token=TOKEN,
        capsule_dir=tmp_path / "runs",
        db_path=tmp_path / "registry.db",
        static_dir=None,
    )
    with TestClient(app, base_url="http://127.0.0.1") as c:
        c.headers.update(AUTH)
        yield c


def _sql(path: Path, *statements: str, rows: list[tuple[Any, ...]] | None = None) -> None:
    with sqlite3.connect(path) as conn:
        for statement in statements[:-1] if rows else statements:
            conn.execute(statement)
        if rows:
            conn.executemany(statements[-1], rows)
    conn.close()


_SEALS = "CREATE TABLE IF NOT EXISTS seal_proposals (capsule_id, proposer, status, proposed_at)"
_CHECKS = (
    "CREATE TABLE IF NOT EXISTS policy_checks (policy_id, run_id, result, message, checked_at)"
)


def _store(report: str, db: Path, first: int, count: int) -> None:
    ids = [f"{i:05}" for i in range(first, first + count)]
    if report == "seal-verification":
        rows: list[tuple[Any, ...]] = [(i, "p", "open", i) for i in ids]
        _sql(db, _SEALS, "INSERT INTO seal_proposals VALUES (?, ?, ?, ?)", rows=rows)
    elif report == "policy-audit":
        rows = [(i, "r", "pass", "", i) for i in ids]
        _sql(db, _CHECKS, "INSERT INTO policy_checks VALUES (?, ?, ?, ?, ?)", rows=rows)
    else:
        insert = "INSERT INTO eval_results VALUES (?, 'a', 's', 1, '{\"score\": 1}', ?)"
        _sql(db, insert, rows=[(i, i) for i in ids])


@pytest.mark.parametrize("report", ["seal-verification", "policy-audit", "eval-regression"])
def test_a_report_over_its_row_limit_says_it_is_cut(
    client: TestClient, tmp_path: Path, report: str
) -> None:
    db = tmp_path / "registry.db"
    url = f"/api/reports/{report}"
    _store(report, db, 0, LISTED)
    whole = client.get(url)
    assert whole.status_code == 200, whole.text
    assert set(whole.json()) == {"columns", "rows", "count"}
    assert whole.json()["count"] == LISTED
    file = client.get(url, params={"format": "csv"})
    assert "partial" not in file.headers["content-disposition"]
    assert "x-nova-report-truncated" not in file.headers
    assert "more match" not in client.get(f"{url}/export").text

    _store(report, db, LISTED, 1)
    cut = client.get(url).json()
    assert (cut["count"], len(cut["rows"]), cut["truncated"]) == (LISTED, LISTED, True)
    listed = [str(row) for row in cut["rows"]]
    assert f"{LISTED:05}" in listed[0] and "00001" in listed[-1]  # the oldest is left out
    assert "more match" in cut["notes"][0]
    file = client.get(url, params={"format": "csv"})
    assert f"{report}-partial.csv" in file.headers["content-disposition"]
    assert file.headers["x-nova-report-truncated"] == "true"
    assert file.headers["x-nova-report-rows"] == str(LISTED)
    # The file itself is plain CSV: a header line, then rows only.
    table = list(csv.reader(io.StringIO(file.text)))
    assert table[0] == cut["columns"] and len(table) == LISTED + 1
    assert {len(row) for row in table} == {len(cut["columns"])}
    assert "more match" in client.get(f"{url}/export").text


def test_an_evidence_inventory_names_the_bundles_it_did_not_open(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric import _paths

    folder = _paths.evidence_dir()
    folder.mkdir(parents=True)
    for name in ("a", "b"):
        (folder / f"{name}.zip").write_bytes(b"not a zip")
    monkeypatch.setattr(reports, "MAX_REPORT_ROWS", 2)
    url = "/api/reports/evidence-inventory"
    whole = client.get(url).json()
    assert (whole["count"], "truncated" in whole) == (2, False)

    monkeypatch.setattr(reports, "MAX_REPORT_ROWS", 1)
    # The dates leave no row, which must not read as "no bundle in that period".
    for params in ({}, {"to": "2001-01-01"}):
        cut = client.get(url, params=params).json()
        assert cut["truncated"] is True and "1 of 2 stored bundles" in cut["notes"][0]
    assert "1 of 2 stored bundles" in client.get(f"{url}/export").text


def test_a_release_comparison_over_the_row_limit_is_refused(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    score = '{"score": 1, "novafabric_version": "%s"}'
    rows = [(f"{s}{v}", s, score % v) for s in ("s1", "s2") for v in ("1", "2")]
    insert = "INSERT INTO eval_results VALUES (?, 'a', ?, 1, ?, '2026-01-01')"
    _sql(tmp_path / "registry.db", insert, rows=rows)
    ask = {"version_a": "1", "version_b": "2"}
    monkeypatch.setattr(reports, "MAX_REPORT_ROWS", 2)
    assert client.get("/api/reports/release-comparison", params=ask).json()["count"] == 2
    monkeypatch.setattr(reports, "MAX_REPORT_ROWS", 1)
    for path in ("release-comparison", "release-comparison/export"):
        over = client.get(f"/api/reports/{path}", params=ask)
        assert over.status_code == 413 and "more than 1 suites" in over.json()["detail"]


def test_a_capsule_compare_does_not_read_an_oversize_manifest(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("run-a", "run-b"):
        cdir = tmp_path / "runs" / name
        cdir.mkdir()
        head = f"run_id: {name}\nstatus: success\n#"
        (cdir / "capsule.yaml").write_text(head.ljust(1024, "x"), encoding="utf-8")
    monkeypatch.setenv("NOVA_INDEX_MAX_MANIFEST_KB", "1")
    ask = {"run_a": "run-a", "run_b": "run-b"}
    at_limit = client.get("/api/reports/capsule-compare", params=ask)
    assert at_limit.status_code == 200, at_limit.text
    assert at_limit.json()["rows"][0]["value_a"] == "success"
    with (tmp_path / "runs" / "run-b" / "capsule.yaml").open("a") as handle:
        handle.write("x")
    over = client.get("/api/reports/capsule-compare", params=ask)
    assert over.status_code == 413 and "run-b" in over.json()["detail"]


def test_a_subject_proof_over_the_row_limit_says_it_is_cut(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.compliance.pii.index import RedactionSubjectIndex

    pepper = "pepper-" + "for-tests"
    monkeypatch.setenv("NOVA_PII_PEPPER", pepper)
    mac = "sha256:" + hmac.new(pepper.encode(), b"someone", hashlib.sha256).hexdigest()
    db = tmp_path / "home" / "compliance" / "redaction_subject_idx.db"
    db.parent.mkdir(parents=True)
    with RedactionSubjectIndex(db_path=db) as index:
        for i in range(3):
            index.record(mac, f"cap-{i}", "$.x", "art17", f"2026-01-0{i + 1}T00:00:00Z")
    ask = {"subject_id": "someone"}
    monkeypatch.setattr(reports, "MAX_REPORT_ROWS", 3)
    whole = client.get("/api/compliance/subject-proof", params=ask).json()
    assert (len(whole["records"]), "truncated" in whole) == (3, False)
    monkeypatch.setattr(reports, "MAX_REPORT_ROWS", 2)
    cut = client.get("/api/compliance/subject-proof", params=ask).json()
    assert [r["capsule_id"] for r in cut["records"]] == ["cap-0", "cap-1"]
    assert cut["truncated"] is True


def test_a_policy_list_over_the_row_limit_says_it_is_cut(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.promote.policy_store import PolicyStore

    db = Path(client.get("/api/policy/list").json()["policy_db"])
    assert tmp_path in db.parents
    db.parent.mkdir(parents=True, exist_ok=True)
    store = PolicyStore(db)
    columns = "INSERT INTO promote_policy (namespace, version, bundle_json, created_at) "
    store.close()
    rows = [("default", i, "{}", "2026-01-01") for i in range(3)]
    _sql(db, columns + "VALUES (?, ?, ?, ?)", rows=rows)
    monkeypatch.setattr(reports, "MAX_REPORT_ROWS", 3)
    whole = client.get("/api/policy/list").json()
    assert (len(whole["signed_policies"]), "truncated" in whole) == (3, False)
    monkeypatch.setattr(reports, "MAX_REPORT_ROWS", 2)
    for params in ({}, {"namespace": "default"}):
        cut = client.get("/api/policy/list", params=params).json()
        assert [p["version"] for p in cut["signed_policies"]] == [2, 1]
        assert cut["truncated"] is True


def test_seal_proposals_over_the_row_limit_are_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.promote.bundle_store import PromoteBundleStore
    from novafabric.promote.service_data_dir import service_seal_data_dir

    store = PromoteBundleStore(service_seal_data_dir())
    for _ in range(2):
        store.put_proposal("cap-1", b"{}")
    monkeypatch.setattr(reports, "MAX_REPORT_ROWS", 2)
    assert len(client.get("/api/seal/cap-1/proposals").json()) == 2
    monkeypatch.setattr(reports, "MAX_REPORT_ROWS", 1)
    over = client.get("/api/seal/cap-1/proposals")
    assert over.status_code == 413 and "more than 1 proposals" in over.json()["detail"]


def test_an_agents_edges_over_the_row_limit_say_they_are_cut(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("kuzu")
    from novafabric.kg.store import KGStore

    path = tmp_path / "kg" / "store.kuzu"
    store = KGStore(path)
    store.init_schema()
    store.merge_agent("agent-a", "Agent A")
    for i, model in enumerate(("m1", "m2")):
        store.merge_model(model, provider="p", canonical_name=model)
        store.upsert_calls_edge(
            agent_id="agent-a", model_id=model, call_count=i + 1, verified_count=0,
            confidence=0.5, capsule_id="cap",
        )
    del store
    monkeypatch.setenv("NOVA_KG_PATH", str(path))
    url = "/api/kg/agents/agent-a/edges"
    monkeypatch.setattr(reports, "MAX_REPORT_ROWS", 2)
    whole = client.get(url).json()
    assert (len(whole["models"]), "truncated" in whole) == (2, False)
    monkeypatch.setattr(reports, "MAX_REPORT_ROWS", 1)
    cut = client.get(url).json()
    assert [m["model_id"] for m in cut["models"]] == ["m2"]  # the most called
    assert cut["truncated"] is True
    assert client.get("/v1/kg/query", params={"agent_id": "agent-a"}).json()["truncated"] is True


def test_topology_lists_over_the_row_limit_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("duckdb")
    pytest.importorskip("pyarrow")
    from novafabric.serve.topology.cluster_store import ClusterStore

    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_SERVER_ALLOWED_HOSTS", "127.0.0.1")
    monkeypatch.setenv("NOVA_DASHBOARD_DUCKDB_PATH", str(tmp_path / "topology.duckdb"))
    monkeypatch.setattr(ClusterStore, "cluster_count", lambda self: 3)
    pairs = [{"source_cluster": 0, "target_cluster": i, "count": 1} for i in range(1, 4)]
    monkeypatch.setattr(
        ClusterStore, "fetch_inter_cluster_edges", lambda self, limit=None: pairs[:limit]
    )
    (tmp_path / "runs").mkdir()
    app = create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db",
        static_dir=None, topology_enabled=True,
    )
    with TestClient(app, base_url="http://127.0.0.1") as c:
        for most, status in ((3, 200), (2, 413)):
            monkeypatch.setattr(reports, "MAX_REPORT_ROWS", most)
            for name in ("clusters", "cluster-edges", "cluster-list"):
                answer = c.get(f"/topology/{name}", headers=AUTH)
                assert answer.status_code == status, (name, answer.text)
