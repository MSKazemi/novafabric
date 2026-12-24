"""A stored record that cannot be read is refused by the ``nova serve`` GET routes, not a 500.

The answer is a fixed text with an error reference. It never repeats what is stored; the server
log names the record. A field that already had a fallback for text that is not JSON has the same
fallback for JSON of the wrong type.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-" + "token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
RUN_ID = "01TEST00000000000000000001"
WHEN = "2026-06-09T00:00:00+00:00"
MARKER = "stored-text-7731"
NOT_JSON = f"{{{MARKER}"
REFUSED = r"^{} cannot be read \(details in the server log, error ref [0-9a-f]{{12}}\)$"
MODEL_YAML = """
novafabric_spec_version: "0.1"
asset_type: model
name: stored-model
version: "{version}"
status: development
spec:
  framework: pytorch
  artifact_path: /tmp/model.pt
"""


class Stores:
    """The dashboard over empty stores under *root*, and the row a test damages."""

    def __init__(self, root: Path) -> None:
        self.runs = root / "runs"
        self.runs.mkdir()
        self.registry = root / "registry.db"
        self.app = create_app(
            token=TOKEN, capsule_dir=self.runs, db_path=self.registry, static_dir=None
        )
        self.client = TestClient(self.app, raise_server_exceptions=False)

    def get(self, path: str) -> Any:
        return self.client.get(path, headers=HEADERS)


@pytest.fixture
def stores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Stores:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "runs"))
    return Stores(tmp_path)


#: What a seed returns: the database, the table, its key column and the key of the row.
Seeded = tuple[Path, str, str, str]


def _run(stores: Stores) -> Seeded:
    from novafabric.registry.runs_cache import build_runs_index, ensure_runs_cache
    from novafabric.registry.store import get_connection, init_schema

    capsule = stores.runs / RUN_ID
    capsule.mkdir()
    manifest = {
        "schema_version": "0.1.0",
        "run_id": RUN_ID,
        "created_at": WHEN,
        "finished_at": WHEN,
        "duration_ms": 1000,
        "command": ["python", "-c", "print(1)"],
        "exit_code": 0,
        "status": "success",
        "capture_mode": "cli-wrapper",
    }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    connection = get_connection(stores.registry)
    init_schema(connection)
    ensure_runs_cache(connection)
    build_runs_index(stores.runs, connection)
    connection.close()
    return stores.registry, "runs_cache", "run_id", RUN_ID


def _asset(stores: Stores) -> Seeded:
    from novafabric.registry.service import register_asset
    from novafabric.spec.validator import validate_spec

    for version in ("1.0.0", "1.1.0"):
        spec = stores.runs.parent / f"model-{version}.yaml"
        spec.write_text(MODEL_YAML.format(version=version))
        register_asset(validate_spec(spec), spec, db_path=stores.registry)
    return stores.registry, "assets", "version", "1.1.0"


def _erasure(stores: Stores) -> Seeded:
    from novafabric.pii.erasure_queue import erasure_db_path, open_erasure_queue

    erasure_db_path().parent.mkdir(parents=True, exist_ok=True)
    queue = open_erasure_queue()
    request = queue.create_request(subject_id="subject", capsule_ids=[RUN_ID]).request_id
    queue.close()
    return erasure_db_path(), "erasure_requests", "request_id", request


def _review(stores: Stores) -> Seeded:
    from novafabric.kg.review_queue import HumanReviewQueueWriter, ReviewItem

    path = stores.runs / ".nova" / "kg" / "review_queue.db"
    path.parent.mkdir(parents=True)
    queue = HumanReviewQueueWriter(db_path=path)
    queue.enqueue(
        ReviewItem(
            item_id="item-1",
            alias="a",
            entity_type="agent",
            context={"seen": 1},
            suggested_canonical="b",
            confidence=0.5,
            created_at=datetime.now(UTC),
        )
    )
    queue.close()
    return path, "entity_review_queue", "item_id", "item-1"


def _policy(stores: Stores) -> Seeded:
    from novafabric.promote.policy_location import default_policy_db
    from novafabric.promote.policy_store import PolicyStore

    path = default_policy_db()
    path.parent.mkdir(parents=True, exist_ok=True)
    policies = PolicyStore(path)
    policies.put(json.dumps({"rules": []}))
    policies.close()
    return path, "promote_policy", "id", "1"


def _lineage(stores: Stores) -> Seeded:
    from novafabric.lineage._store import LineageStore

    LineageStore(db_path=stores.registry)  # creates the tables
    connection = sqlite3.connect(stores.registry)
    for node in ("a", "b"):
        connection.execute(
            "INSERT INTO lineage_nodes (node_id, kind, ref, payload) VALUES (?, 'run', ?, '{}')",
            (node, node),
        )
    connection.execute(
        "INSERT INTO lineage_edges VALUES ('edge-1', 'derived_from', 'a', 'b', ?, 'observed', ?, ?)",
        (RUN_ID, WHEN, json.dumps({"schema_version": "0.2.0"})),
    )
    connection.commit()
    connection.close()
    return stores.registry, "lineage_edges", "edge_id", "edge-1"


def _damage(seeded: Seeded, column: str, stored: str) -> None:
    path, table, key_column, key = seeded
    connection = sqlite3.connect(path)
    changed = connection.execute(
        f"UPDATE {table} SET {column} = ? WHERE {key_column} = ?", (stored, key)
    ).rowcount
    connection.commit()
    connection.close()
    assert changed == 1


ASSET_DIFF = "/api/assets/stored-model/diff?from_version=1.0.0&to_version=1.1.0"
LISTS_OF_RUNS = ("/api/runs", "/api/runs/search", "/api/reports/run-history")

CASES: list[tuple[Callable[[Stores], Seeded], str, str, tuple[str, ...], str]] = [
    (_run, "command_json", NOT_JSON, LISTS_OF_RUNS, "a run in the runs index"),
    (_run, "duration_ms", MARKER, ("/api/analytics/summary",), "a run in the runs index"),
    (_asset, "spec_json", NOT_JSON, (ASSET_DIFF,), "a stored asset spec"),
    (_asset, "spec_json", f'["{MARKER}"]', (ASSET_DIFF,), "a stored asset spec"),
    (
        _erasure,
        "capsule_ids",
        NOT_JSON,
        ("/api/compliance/erasure/status",),
        "a stored erasure request",
    ),
    (
        _erasure,
        "capsule_ids",
        f'{{"{MARKER}": 1}}',
        ("/api/compliance/erasure/status",),
        "a stored erasure request",
    ),
    (_review, "confidence", MARKER, ("/api/kg/entity-queue",), "a stored review item"),
    (_review, "created_at", MARKER, ("/api/kg/entity-queue",), "a stored review item"),
    (_policy, "version", MARKER, ("/api/seal/policy",), "the stored promotion policy"),
]


@pytest.mark.parametrize(
    ("seed", "column", "stored", "paths", "what"),
    CASES,
    ids=[f"{case[0].__name__[1:]}-{case[1]}-{i}" for i, case in enumerate(CASES)],
)
def test_a_malformed_record_is_refused_with_a_fixed_text(
    stores: Stores,
    caplog: pytest.LogCaptureFixture,
    seed: Callable[[Stores], Seeded],
    column: str,
    stored: str,
    paths: tuple[str, ...],
    what: str,
) -> None:
    seeded = seed(stores)
    for path in paths:
        answer = stores.get(path)
        assert answer.status_code == 200, f"{path}: {answer.text}"
    _damage(seeded, column, stored)

    documented = stores.app.openapi()["paths"]
    for path in paths:
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            answer = stores.get(path)
        assert answer.status_code == 422, f"{path}: {answer.text}"
        detail = answer.json()["detail"]
        assert re.match(REFUSED.format(what), detail), detail
        assert MARKER not in answer.text
        reference = detail.rpartition(" ")[2].rstrip(")")
        logged = [r.getMessage() for r in caplog.records if reference in r.getMessage()]
        assert len(logged) == 1
        if column not in ("duration_ms", "version"):
            assert seeded[3] in logged[0], "the log does not say which record"

        template = path.partition("?")[0].replace("stored-model", "{name}")
        entry = documented[template]["get"]["responses"]["422"]
        schemas = entry["content"]["application/json"]["schema"]["anyOf"]
        texts = [s for s in schemas if s.get("properties", {}).get("detail") == {"type": "string"}]
        assert texts, f"{template} does not document the 422 text"


def test_a_run_only_the_index_still_has_is_refused_too(stores: Stores) -> None:
    seeded = _run(stores)
    (stores.runs / RUN_ID / "capsule.yaml").unlink()
    (stores.runs / RUN_ID).rmdir()
    assert stores.get(f"/api/runs/{RUN_ID}").json()["capsule_available"] is False

    _damage(seeded, "command_json", NOT_JSON)
    answer = stores.get(f"/api/runs/{RUN_ID}")
    assert answer.status_code == 422
    assert re.match(REFUSED.format("a run in the runs index"), answer.json()["detail"])


@pytest.mark.parametrize("stored", ["[]", f'"{MARKER}"', "5", "null", "[" * 100_000])
def test_a_field_with_a_fallback_has_it_for_any_json(stores: Stores, stored: str) -> None:
    _damage(_lineage(stores), "payload", stored)
    _damage(_review(stores), "context", stored)
    _damage(_erasure(stores), "receipt_json", stored)

    edges = stores.get("/api/lineage/edges")
    items = stores.get("/api/kg/entity-queue")
    requests = stores.get("/api/compliance/erasure/status")

    assert [a.status_code for a in (edges, items, requests)] == [200, 200, 200]
    assert edges.json()["edges"][0]["emitter"]["version"] == "unknown"
    assert items.json()["items"][0]["context"] == {}
    receipt = requests.json()["requests"][0]["receipt"]
    assert receipt == {"kind": "unparseable_receipt"}


def test_an_eval_score_nested_too_deep_is_no_score(stores: Stores) -> None:
    _asset(stores)
    connection = sqlite3.connect(stores.registry)
    (asset,) = connection.execute("SELECT id FROM assets").fetchone()
    for name, score in (("deep", "[" * 100_000), ("good", '{"score": 0.5}')):
        connection.execute(
            "INSERT INTO eval_results VALUES (?, ?, ?, 1, ?, ?)", (name, asset, name, score, WHEN)
        )
    connection.commit()
    connection.close()

    answer = stores.get(f"/api/assets/{asset}/eval-history")
    assert answer.status_code == 200
    scores = {row["suite_name"]: row["score"] for row in answer.json()["history"]}
    assert scores == {"deep": None, "good": 0.5}


def test_a_field_with_a_fallback_keeps_what_is_well_formed(stores: Stores) -> None:
    _lineage(stores)
    _review(stores)
    _damage(_erasure(stores), "receipt_json", '{"kind": "kept"}')

    assert stores.get("/api/lineage/edges").json()["edges"][0]["schema_version"] == "0.2.0"
    assert stores.get("/api/kg/entity-queue").json()["items"][0]["context"] == {"seen": 1}
    requests = stores.get("/api/compliance/erasure/status").json()["requests"]
    assert requests[0]["receipt"] == {"kind": "kept"}
