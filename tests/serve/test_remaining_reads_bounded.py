"""ADR-0339 read limits on the last ``nova serve`` routes that loaded a capsule file whole.

Each route is asked at the limit, one byte over it, and on a server with no limit.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.compliance.tool_permission.index import PermissionEventIndex  # noqa: E402
from novafabric.compliance.tool_permission.models import ToolPermissionEvent  # noqa: E402
from novafabric.eval import score_store  # noqa: E402
from novafabric.lineage._store import LineageStore  # noqa: E402
from novafabric.lineage._types import LineageEdge  # noqa: E402
from novafabric.registry.store import get_connection, init_schema  # noqa: E402
from novafabric.serve import object_store_view, reports  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.server import rbac_store  # noqa: E402

TOKEN = "remaining-limit-" + "token-0123456789abcdefABCDEF"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
RUN = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
LIMIT = 20_000
BYTES = {"max_diff_bytes": LIMIT, "max_diff_manifest_bytes": LIMIT}
MANIFEST = f"run_id: {RUN}\nexit_code: 0\nstatus: success\ncreated_at: '2026-06-01T00:00:00Z'\n"

SUGGEST = ("GET", "/api/runs/suggest-register", None)
BAGIT = ("POST", "/api/compliance/examiner/bagit", {"run_id": RUN})
PCCP = ("POST", "/api/compliance/examiner/pccp", {"run_id": RUN})
HIPAA = ("POST", "/api/compliance/export/hipaa-proof", {"run_id": RUN})
BIND = ("POST", f"/api/evidence/{RUN}/bind", {})
REDACT = ("POST", f"/api/runs/{RUN}/redact", {"confirmed": True})
SCORE = (
    "POST",
    f"/api/runs/{RUN}/scores",
    {
        "name": "quality",
        "value": True,
        "value_type": "boolean",
        "source": "judge",
        "evaluator_id": "ci://example/judge@v1",
        "eval_card_digest": "sha256:" + "6" * 64,
    },
)
DISTRIBUTED = ("POST", f"/api/runs/{RUN}/validate-distributed", None)
CASES = [
    (SUGGEST, "capsule.yaml"),
    (SUGGEST, "model-calls.jsonl"),
    (SUGGEST, "tool-calls.jsonl"),
    (BAGIT, "capsule.yaml"),
    (BAGIT, "capsule-manifest.json"),
    (PCCP, "capsule.yaml"),
    (HIPAA, "capsule.yaml"),
    (HIPAA, "redaction_manifest.json"),
    (HIPAA, "redaction-manifest.json"),
    (HIPAA, "redaction-proof.json"),
    (HIPAA, f"legal_hold/{RUN}/redaction-manifest.json"),
    (BIND, "capsule.yaml"),
    (BIND, "redaction_manifest.json"),
    (REDACT, "capsule.yaml"),
    (REDACT, "redaction-proof.json"),
    (REDACT, "model-calls.jsonl"),
    (REDACT, "tool-calls.jsonl"),
    (DISTRIBUTED, "capsule.json"),
]


def _run(tmp_path: Path, name: str = RUN) -> Path:
    cdir = tmp_path / "runs" / name
    cdir.mkdir(parents=True)
    (cdir / "capsule.yaml").write_text(MANIFEST.replace(RUN, name), encoding="utf-8")
    return cdir


def _fill(cdir: Path, name: str, size: int) -> None:
    """Write *name* as a well-formed file of exactly *size* bytes."""
    path = cdir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if name == "capsule.yaml":
        head = MANIFEST.replace(RUN, cdir.name) + "# "
        text = head + "x" * (size - len(head) - 1) + "\n"
    else:
        document: dict[str, Any] = {"findings": [], "run_id": RUN, "pad": ""}
        document["pad"] = "x" * (size - len(json.dumps(document)) - 1)
        text = json.dumps(document) + "\n"
    path.write_text(text, encoding="utf-8")
    assert path.stat().st_size == size


def _client(tmp_path: Path, **options: Any) -> TestClient:
    app = create_app(
        token=TOKEN,
        capsule_dir=tmp_path / "runs",
        db_path=tmp_path / "registry.db",
        static_dir=None,
        loopback_bind=True,
        **options,
    )
    return TestClient(app, base_url="http://127.0.0.1")


def _ask(tmp_path: Path, route: tuple[str, str, Any], **options: Any) -> Any:
    method, url, body = route
    return _client(tmp_path, **options).request(method, url, json=body, headers=AUTH)


@pytest.mark.parametrize(("route", "name"), CASES)
def test_a_file_is_read_at_the_limit_and_refused_one_byte_over_it(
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
    assert Path(name).name in detail and option in detail and f"{LIMIT:,}" in detail

    assert _ask(tmp_path, route).status_code == 200  # a local server has no limit


def test_suggest_register_names_the_run_that_is_over_the_limit(tmp_path: Path) -> None:
    _run(tmp_path)
    _fill(_run(tmp_path, "01BX5ZZKBKACTAV9WEVGEMMVRZ"), "tool-calls.jsonl", LIMIT + 1)
    detail = _ask(tmp_path, SUGGEST, **BYTES).json()["detail"]
    assert "01BX5ZZKBKACTAV9WEVGEMMVRZ/tool-calls.jsonl" in detail


def test_pccp_holds_the_baseline_too(tmp_path: Path) -> None:
    _run(tmp_path)
    _fill(_run(tmp_path, "baseline"), "capsule.yaml", LIMIT + 1)
    body = {"run_id": RUN, "baseline_run_id": "baseline"}
    assert _ask(tmp_path, (*PCCP[:2], body), **BYTES).status_code == 413


def test_iso42001_names_a_run_it_leaves_out(tmp_path: Path) -> None:
    _run(tmp_path)
    big = _run(tmp_path, "big")
    body = {"run_id": RUN, "period": "2026-01-01/2026-12-31"}
    route = ("POST", "/api/compliance/examiner/iso42001", body)
    _fill(big, "capsule.yaml", LIMIT)
    assert "omitted_capsules" not in _ask(tmp_path, route, **BYTES).json()

    _fill(big, "capsule.yaml", LIMIT + 1)
    over = _ask(tmp_path, route, **BYTES)
    assert over.status_code == 200, over.text
    assert over.json()["omitted_capsules"] == [
        {"capsule_id": "big", "reason": f"capsule.yaml is over {LIMIT:,} bytes"}
    ]
    assert "omitted_capsules" not in _ask(tmp_path, route).json()


def test_a_generic_export_does_not_read_a_manifest_over_the_limit(tmp_path: Path) -> None:
    """A run found by the ``run_id`` in its manifest, which means reading manifests."""
    cdir = _run(tmp_path)
    renamed = cdir.with_name("renamed")
    cdir.rename(renamed)
    route = ("POST", "/api/compliance/export/foia", {"run_id": RUN})

    def found(size: int, **limits: int) -> bool:
        head = MANIFEST + "# "
        text = head + "x" * (size - len(head))
        (renamed / "capsule.yaml").write_text(text, encoding="utf-8")
        answer = _ask(tmp_path, route, **limits)
        assert answer.status_code in (404, 422), answer.text  # 422: its fields are missing
        return answer.status_code == 422

    assert found(LIMIT, **BYTES)
    # The run id index of a store is kept until the store changes.
    (tmp_path / "runs" / "other").mkdir()
    assert not found(LIMIT + 1, **BYTES)
    assert found(LIMIT + 1)


def test_topology_seed_says_whose_status_it_did_not_read(tmp_path: Path) -> None:
    cdir = _run(tmp_path)
    route = ("POST", "/api/topology/seed", None)
    _fill(cdir, "capsule.yaml", LIMIT)
    assert _ask(tmp_path, route, topology_enabled=True, **BYTES).json()["errors"] == []

    _fill(cdir, "capsule.yaml", LIMIT + 1)
    over = _ask(tmp_path, route, topology_enabled=True, **BYTES).json()
    assert over["agents_added"] == 1
    (error,) = over["errors"]
    assert RUN in error and "--max-diff-manifest-bytes" in error
    assert _ask(tmp_path, route, topology_enabled=True).json()["errors"] == []


def test_a_dry_run_report_over_the_limit_is_left_out_and_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.replay._engine import ReplayEngine

    _run(tmp_path)
    route = ("POST", f"/api/runs/{RUN}/replay/dry-run", {"confirmed": True})
    run = ReplayEngine.run
    size = LIMIT

    def padded(self: ReplayEngine) -> Any:
        result = run(self)
        report = tmp_path / "runs" / result.replay_id / "dry_run_report.txt"
        report.write_text("x" * size, encoding="utf-8")
        return result

    monkeypatch.setattr(ReplayEngine, "run", padded)
    at = _ask(tmp_path, route, **BYTES).json()["result"]
    assert len(at["dry_run_report"]) == LIMIT and "dry_run_report_omitted" not in at

    size = LIMIT + 1
    over = _ask(tmp_path, route, **BYTES).json()["result"]
    assert "dry_run_report" not in over
    assert "--max-diff-bytes" in over["dry_run_report_omitted"]
    assert len(_ask(tmp_path, route).json()["result"]["dry_run_report"]) == LIMIT + 1


def test_verify_reads_no_log_entry_over_the_verifiers_own_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.trust import novaseal

    monkeypatch.setattr(novaseal, "_SEAL_LOG_ENTRY_MAX_BYTES", 1_000)
    cdir = _run(tmp_path)
    (cdir / ".seal").mkdir()
    route = ("POST", f"/api/runs/{RUN}/verify", {})
    answers = []
    for size in (1_000, 1_001):
        entry = json.dumps({"entry": {"capsule_id": "named"}})
        (cdir / ".seal" / "log-entry.json").write_text(entry.ljust(size), encoding="utf-8")
        answers.append(_ask(tmp_path, route).json())
    assert [a["capsule_id"] for a in answers] == ["named", ""]
    assert answers[1]["valid"] is False


def test_the_manifest_chain_reads_the_end_of_a_file_and_counts_what_it_cannot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric import _paths

    store = tmp_path / "store"
    store.mkdir()
    monkeypatch.setattr(_paths, "object_store_dir", lambda: store)
    monkeypatch.setattr(object_store_view, "_TAIL_BYTES", 100)
    last = json.dumps({"hash": "abc", "run_id": "r1"})
    (store / "manifest_a.jsonl").write_text("{}\n" * 5_000 + last + "\n\n", encoding="utf-8")
    good = object_store_view.read_manifest_chain(10)
    assert [e["run_id"] for e in good["entries"]] == ["r1"]
    assert "unreadable_entries" not in good

    fits = json.dumps({"run_id": "r2"}).ljust(99) + "\n"
    (store / "manifest_b.jsonl").write_text(fits, encoding="utf-8")
    (store / "manifest_c.jsonl").write_text(json.dumps({"run_id": "x" * 200}), encoding="utf-8")
    (store / "manifest_d.jsonl").write_text("", encoding="utf-8")
    answer = object_store_view.read_manifest_chain(10)
    assert {e["run_id"] for e in answer["entries"]} == {"r1", "r2"}
    assert answer["unreadable_entries"] == 1


@pytest.mark.parametrize(("count", "cut"), [(3, False), (500, False), (501, True)])
def test_approvals_say_when_they_are_cut(tmp_path: Path, count: int, cut: bool) -> None:
    (tmp_path / "runs").mkdir()
    conn = get_connection(tmp_path / "registry.db")
    init_schema(conn)
    conn.execute(
        "INSERT INTO assets (id, name, asset_type, version, status, spec_json, created_at)"
        " VALUES ('a1', 'asset-one', 'model', '1.0.0', 'development', '{}', '2026-01-01')"
    )
    conn.executemany(
        "INSERT INTO approvals (approval_id, asset_name, asset_version, approver, approved_at)"
        " VALUES (?, 'asset-one', '1.0.0', 'someone', ?)",
        [(f"ap{i}", f"{i:04d}") for i in range(count)],
    )
    conn.commit()
    conn.close()
    body = _ask(tmp_path, ("GET", "/api/assets/a1/approvals", None)).json()
    shown = [a["approved_at"] for a in body["approvals"]]
    assert shown == [f"{i:04d}" for i in range(max(0, count - 500), count)]
    assert (body["approvals_total"], body["approvals_truncated"]) == (count, cut)


def test_tool_permission_events_say_when_they_are_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "runs").mkdir()
    home = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setattr(reports, "MAX_REPORT_ROWS", 3)
    route = ("GET", f"/api/runs/{RUN}/tool-permission-events", None)

    def record(tool: str) -> None:
        with PermissionEventIndex(home / "compliance" / "tool_permission_idx.db") as index:
            index.record(
                ToolPermissionEvent(
                    capsule_id=RUN,
                    event_id=tool,
                    tool_name=tool,
                    tool_id=tool,
                    policy_id="p",
                    permission_level="read",
                    decision="allowed",
                    authorising_identity="someone",
                    human_approval_required=False,
                    decision_latency_ms=1,
                    capsule_timestamp_utc="2026-01-01T00:00:00Z",
                )
            )

    for tool in ("t1", "t2", "t3"):
        record(tool)
    at = _ask(tmp_path, route).json()
    assert [e["tool_name"] for e in at["events"]] == ["t1", "t2", "t3"]
    assert (at["events_total"], at["events_truncated"]) == (3, False)

    record("t4")
    over = _ask(tmp_path, route).json()
    assert [e["tool_name"] for e in over["events"]] == ["t1", "t2", "t3"]
    assert (over["events_total"], over["events_truncated"]) == (4, True)


def test_a_score_is_refused_when_a_file_it_reads_is_over_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cdir = _run(tmp_path)
    digest = hashlib.sha256((cdir / "capsule.yaml").read_bytes()).hexdigest()
    method, url, body = SCORE
    route = (method, url, {**body, "subject": f"sha256:{digest}"})
    trace = cdir / "trace.jsonl"
    trace.write_text("\n" * (LIMIT + 1), encoding="utf-8")
    over = _ask(tmp_path, route, **BYTES)
    assert over.status_code == 413, over.text
    assert "trace.jsonl" in over.json()["detail"] and "--max-diff-bytes" in over.json()["detail"]
    assert not (cdir / "scores.jsonl").exists()

    trace.write_text("\n" * LIMIT, encoding="utf-8")
    assert _ask(tmp_path, route, **BYTES).status_code == 201
    trace.write_text("\n" * (LIMIT + 1), encoding="utf-8")
    assert _ask(tmp_path, route).status_code == 201  # a local server has no limit

    # The scores of a sealed capsule are kept outside it.
    trace.unlink()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    stored = tmp_path / "home" / "scores" / "kept.jsonl"
    stored.parent.mkdir(parents=True)
    stored.write_text("\n" * (LIMIT + 1), encoding="utf-8")
    monkeypatch.setattr(
        score_store, "stored_score_files", lambda _dir: (tmp_path / "home", ["scores/kept.jsonl"])
    )
    over = _ask(tmp_path, route, **BYTES)
    assert over.status_code == 413 and "kept.jsonl" in over.json()["detail"]


def test_iso42001_refuses_a_period_whose_runs_do_not_fit(tmp_path: Path) -> None:
    """The limit counts what the index keeps of each run, not its whole manifest."""
    for i in range(20):
        cdir = _run(tmp_path, f"run{i:02}")
        with (cdir / "capsule.yaml").open("a", encoding="utf-8") as manifest:
            manifest.write("# " + "x" * 2_000 + "\n")
    body = {"run_id": "run00", "period": "2026-01-01/2026-12-31"}
    route = ("POST", "/api/compliance/examiner/iso42001", body)
    assert _ask(tmp_path, route, max_diff_bytes=2_000).status_code == 200
    over = _ask(tmp_path, route, max_diff_bytes=200)
    assert over.status_code == 413, over.text
    assert "--max-diff-bytes" in over.json()["detail"] and "200" in over.json()["detail"]
    assert _ask(tmp_path, route).status_code == 200


def _edges(tmp_path: Path, edge_type: str, downstream: bool = False) -> None:
    get_connection(tmp_path / "registry.db").close()
    store = LineageStore(db_path=tmp_path / "registry.db")
    hub = {"kind": "run", "run_id": "hub"}
    for i in range(3):
        leaf = {"kind": "run", "run_id": f"leaf{i}"}
        source, target = (leaf, hub) if downstream else (hub, leaf)
        store.insert_edge(
            LineageEdge(edge_type, source, target, confidence="asserted", capsule_run_id="r")
        )


@pytest.mark.parametrize(
    ("url", "key", "edge_type"),
    [
        ("/api/lineage/provenance/hub?depth=1", "ancestors", "derived_from"),
        ("/api/lineage/blast-radius/hub?depth=1", "descendants", "derived_from"),
        ("/api/lineage/replay-chain/hub", "chain", "replayed_from"),
    ],
)
def test_a_lineage_answer_says_when_rows_are_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str, key: str, edge_type: str
) -> None:
    (tmp_path / "runs").mkdir()
    _edges(tmp_path, edge_type, downstream=key == "descendants")

    def ask(rows: int) -> tuple[int, bool, bool | None]:
        monkeypatch.setattr(reports, "MAX_REPORT_ROWS", rows)
        answer = _ask(tmp_path, ("GET", url, None)).json()
        return len(answer[key]), answer["truncated"], answer.get("nodes_truncated")

    chain = key == "chain"
    assert ask(3) == (3, False, None if chain else False)
    assert ask(2) == (2, True, None if chain else True)


def test_the_role_list_says_when_rows_are_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "runs").mkdir()
    monkeypatch.setattr(
        rbac_store,
        "list_assignments",
        lambda *, limit: [{"subject": f"s{i}", "role": "reader"} for i in range(3)][:limit],
    )
    route = ("GET", "/api/admin/roles", None)
    monkeypatch.setattr(reports, "MAX_REPORT_ROWS", 3)
    at = _ask(tmp_path, route).json()
    assert (len(at["roles"]), at["truncated"]) == (3, False)
    monkeypatch.setattr(reports, "MAX_REPORT_ROWS", 2)
    over = _ask(tmp_path, route).json()
    assert (len(over["roles"]), over["truncated"]) == (2, True)


def test_graph_ingest_does_not_read_a_run_over_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One run is refused; of many, the one over the limit fails and the others go in."""
    monkeypatch.setenv("NOVA_KG_PATH", str(tmp_path / "kg"))
    big, small = _run(tmp_path), _run(tmp_path, "small")
    for cdir, size in ((big, LIMIT + 1), (small, LIMIT)):
        (cdir / "model-calls.jsonl").write_text("\n" * size, encoding="utf-8")
    one = ("POST", "/api/kg/ingest", {"capsule_path": str(big)})
    over = _ask(tmp_path, one, **BYTES)
    assert over.status_code == 413, over.text
    assert "model-calls.jsonl" in over.json()["detail"]
    one[2]["capsule_path"] = str(small)
    assert _ask(tmp_path, one, **BYTES).status_code == 200

    every = ("POST", "/api/kg/ingest-all", {})
    held = _ask(tmp_path, every, **BYTES).json()
    assert (held["total"], held["failed"]) == (2, 1)
    assert _ask(tmp_path, every).json()["failed"] == 0  # a local server has no limit
