"""A stored record that cannot be read is refused by the ``nova serve`` routes, not a 500.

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
NOT_TEXT = MARKER.encode() + b"\xff"  # sqlite3 itself raises for text that is not UTF-8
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

    def send(self, method: str, path: str, body: Any = None, token: str = TOKEN) -> Any:
        headers = {**HEADERS, "Authorization": f"Bearer {token}"}
        return self.client.request(method, path, headers=headers, json=body)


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


def _asset_id(stores: Stores, version: str) -> str:
    connection = sqlite3.connect(stores.registry)
    (found,) = connection.execute("SELECT id FROM assets WHERE version = ?", (version,)).fetchone()
    connection.close()
    return str(found)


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


def _damage(seeded: Seeded, column: str, stored: str | bytes) -> None:
    path, table, key_column, key = seeded
    connection = sqlite3.connect(path)
    changed = connection.execute(
        f"UPDATE {table} SET {column} = CAST(? AS TEXT) WHERE {key_column} = ?", (stored, key)
    ).rowcount
    connection.commit()
    connection.close()
    assert changed == 1


ASSET_DIFF = "/api/assets/stored-model/diff?from_version=1.0.0&to_version=1.1.0"
ASSET_READS = (
    "/api/assets/{asset_id}",
    "/api/assets/stored-model/1.1.0",
    "/api/assets/stored-model/latest",
    ASSET_DIFF,
)
LISTS_OF_RUNS = ("/api/runs", "/api/runs/search", "/api/reports/run-history")

CASES: list[tuple[Callable[[Stores], Seeded], str, str | bytes, tuple[str, ...], str]] = [
    (_run, "command_json", NOT_JSON, LISTS_OF_RUNS, "a run in the runs index"),
    (_run, "duration_ms", MARKER, ("/api/analytics/summary",), "a run in the runs index"),
    (_asset, "spec_json", NOT_JSON, (ASSET_DIFF,), "a stored asset spec"),
    (_asset, "spec_json", f'["{MARKER}"]', (ASSET_DIFF,), "a stored asset spec"),
    (_asset, "spec_json", NOT_TEXT, ASSET_READS, "a stored asset"),
    (_asset, "status", NOT_TEXT, (*ASSET_READS, "/api/assets"), "a stored asset"),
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
    stored: str | bytes,
    paths: tuple[str, ...],
    what: str,
) -> None:
    seeded = seed(stores)
    templates = {
        path: re.sub("/(1.1.0|latest)$", "/{version}", path.partition("?")[0]).replace(
            "stored-model", "{name}"
        )
        for path in paths
    }
    if seed is _asset:
        asset_id = _asset_id(stores, "1.1.0")
        templates = {path.format(asset_id=asset_id): t for path, t in templates.items()}
    for path in templates:
        answer = stores.get(path)
        assert answer.status_code == 200, f"{path}: {answer.text}"
    _damage(seeded, column, stored)

    documented = stores.app.openapi()["paths"]
    for path, template in templates.items():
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
        if column not in ("duration_ms", "version") and path != "/api/assets":
            named = (seeded[3], "@latest", path.rpartition("/")[2])
            assert any(name in logged[0] for name in named), "the log does not say which record"

        entry = documented[template]["get"]["responses"]["422"]
        schemas = entry["content"]["application/json"]["schema"]["anyOf"]
        texts = [s for s in schemas if s.get("properties", {}).get("detail") == {"type": "string"}]
        assert texts, f"{template} does not document the 422 text"


CONFIRMED = {"confirmed": True}
STAGING = {**CONFIRMED, "to_status": "staging"}
WRITES: list[tuple[str, str, Any, str, str | bytes, str]] = [
    ("POST", "/api/assets/{asset_id}/promote", STAGING, "status", MARKER, "a stored asset"),
    ("POST", "/api/assets/{name}/{version}/promote", STAGING, "status", MARKER, "a stored asset"),
    ("DELETE", "/api/assets/{name}/{version}", None, "status", MARKER, "a stored asset"),
    ("POST", "/api/assets/{asset_id}/promote", STAGING, "status", NOT_TEXT, "a stored asset"),
    ("POST", "/api/assets/{name}/{version}/promote", STAGING, "status", NOT_TEXT, "a stored asset"),
    ("DELETE", "/api/assets/{name}/{version}", None, "status", NOT_TEXT, "a stored asset"),
    ("POST", "/api/assets/{asset_id}/promote", STAGING, "spec_json", NOT_JSON, "a stored asset spec"),
    ("POST", "/api/assets/{name}/{version}/eval", CONFIRMED, "spec_json", NOT_TEXT, "a stored asset"),
    ("POST", "/api/assets/{asset_id}/eval", CONFIRMED, "spec_json", NOT_JSON, "a stored asset spec"),
    ("POST", "/api/assets/{name}/{version}/eval", CONFIRMED, "spec_json", "[]", "a stored asset spec"),
]


def _refused_with_a_text(stores: Stores, answer: Any, method: str, template: str, what: str) -> None:
    assert answer.status_code == 422, answer.text
    assert re.match(REFUSED.format(what), answer.json()["detail"]), answer.text
    assert MARKER not in answer.text
    entry = stores.app.openapi()["paths"][template][method.lower()]["responses"]["422"]
    schemas = entry["content"]["application/json"]["schema"]["anyOf"]
    texts = [s for s in schemas if s.get("properties", {}).get("detail") == {"type": "string"}]
    assert texts, f"{method} {template} does not document the 422 text"


@pytest.mark.parametrize(("method", "template", "body", "column", "stored", "what"), WRITES)
def test_a_write_on_a_malformed_asset_is_refused_and_changes_nothing(
    stores: Stores,
    method: str,
    template: str,
    body: Any,
    column: str,
    stored: str | bytes,
    what: str,
) -> None:
    seeded = _asset(stores)
    _damage(seeded, column, stored)

    def rows() -> list[Any]:
        connection = sqlite3.connect(stores.registry)
        connection.text_factory = bytes
        try:
            return connection.execute("SELECT * FROM assets ORDER BY version").fetchall()
        finally:
            connection.close()

    before = rows()
    path = template.format(asset_id=_asset_id(stores, "1.1.0"), name="stored-model", version="1.1.0")
    _refused_with_a_text(stores, stores.send(method, path, body), method, template, what)
    assert rows() == before
    failed = [e for e in stores.get("/api/audit").json()["entries"] if e.get("result") == "error"]
    assert failed, "the refusal is not in the audit log"


@pytest.mark.parametrize("stored", [MARKER.encode(), NOT_TEXT])
def test_a_rollback_to_a_malformed_version_is_refused_and_changes_nothing(
    stores: Stores, monkeypatch: pytest.MonkeyPatch, stored: bytes
) -> None:
    from novafabric.registry import service

    # The policy answers first, and allows no rollback to a version that was never in production.
    monkeypatch.setattr(service, "_require_direct_allow", lambda *_, **__: None)
    seeded = _asset(stores)
    _damage((*seeded[:3], "1.0.0"), "status", "production")
    _damage(seeded, "status", stored)
    template = "/api/assets/{name}/rollback"
    body = {**CONFIRMED, "to_version": "1.1.0"}
    answer = stores.send("POST", template.format(name="stored-model"), body)
    _refused_with_a_text(stores, answer, "POST", template, "a stored asset")
    connection = sqlite3.connect(stores.registry)
    connection.text_factory = bytes
    found = connection.execute("SELECT status FROM assets ORDER BY version").fetchall()
    connection.close()
    assert found == [(b"production",), (stored,)]


@pytest.mark.parametrize("stored", [NOT_JSON, NOT_TEXT])
@pytest.mark.parametrize(
    "template", ["/api/assets/{asset_id}/promote", "/api/assets/{name}/{version}/promote"]
)
def test_an_asset_with_a_damaged_spec_is_archived(
    stores: Stores, template: str, stored: str | bytes
) -> None:
    seeded = _asset(stores)
    _damage(seeded, "status", "production")
    _damage(seeded, "spec_json", stored)
    path = template.format(
        asset_id=_asset_id(stores, "1.1.0"), name="stored-model", version="1.1.0"
    )

    answer = stores.send("POST", path, {**CONFIRMED, "to_status": "archived"})

    assert answer.status_code == 200, answer.text
    assert answer.json()["asset"]["status"] == "archived"
    assert MARKER not in answer.text


def test_a_damaged_older_version_does_not_refuse_latest(stores: Stores) -> None:
    seeded = _asset(stores)
    _damage((*seeded[:3], "1.0.0"), "spec_json", NOT_TEXT)

    answer = stores.get("/api/assets/stored-model/latest")

    assert answer.status_code == 200, answer.text
    assert answer.json()["version"] == "1.1.0"
    # The latest version is found without reading the older specs, so it is known: no note.
    assert "latest_note" not in answer.json()
    assert MARKER not in answer.text


@pytest.mark.parametrize("stored", [NOT_JSON, f'"{MARKER}'])
def test_a_run_history_csv_is_refused_before_it_starts(stores: Stores, stored: str) -> None:
    """It is sent page by page, so an error on a later page could only cut the download off."""
    csv = "/api/reports/run-history?format=csv"
    seeded = _run(stores)
    good = stores.get(csv)
    assert good.status_code == 200 and RUN_ID in good.text
    _damage(seeded, "command_json", stored)

    template = "/api/reports/run-history"
    for query in ("", "&status=success", "&from=2026-06-01"):
        answer = stores.get(csv + query)
        _refused_with_a_text(stores, answer, "GET", template, "a run in the runs index")
    left_out = stores.get(f"{csv}&status=failed")
    assert left_out.status_code == 200 and RUN_ID not in left_out.text


@pytest.mark.parametrize(
    ("column", "stored"),
    [
        ("command_json", "[" + "9" * 5000 + "]"),  # SQLite takes this and the next one for JSON
        ("command_json", '["a"]\0' + MARKER),
        ("command_json", b"\xff"),
        ("status", b"\xff"),
        ("created_at", b"2026\xff"),
        ("capsule_path", b"\xff"),
    ],
)
def test_a_run_history_csv_is_not_cut_off_by_a_run_on_its_second_page(
    stores: Stores, column: str, stored: str | bytes
) -> None:
    _run(stores)
    connection = sqlite3.connect(stores.registry)
    names = [row[1] for row in connection.execute("PRAGMA table_info(runs_cache)")]
    row = dict(zip(names, connection.execute("SELECT * FROM runs_cache").fetchone(), strict=True))
    marks = ",".join("?" * len(names))
    for number in range(1000):
        copy = {**row, "run_id": f"02TEST{number:020d}", "created_at": "2026-06-10T00:00:00+00:00"}
        connection.execute(f"INSERT INTO runs_cache VALUES ({marks})", [copy[n] for n in names])
    connection.commit()
    whole = stores.get("/api/reports/run-history?format=csv")
    assert whole.status_code == 200 and whole.text.count("\r\n") == 1002

    connection.execute(
        f"UPDATE runs_cache SET {column} = CAST(? AS TEXT) WHERE run_id = ?", (stored, RUN_ID)
    )
    connection.commit()
    connection.close()
    for query in ("?format=csv", "?limit=2000"):
        answer = stores.get(f"/api/reports/run-history{query}")
        _refused_with_a_text(
            stores, answer, "GET", "/api/reports/run-history", "a run in the runs index"
        )


@pytest.mark.parametrize(
    ("column", "stored"), [
        ("created_at", MARKER),
        ("created_at", NOT_TEXT),
        ("dek_hex", NOT_TEXT),
        ("subject_id", NOT_TEXT),  # the answer is not that the subject has no key
    ],
)
def test_a_subject_key_that_cannot_be_read_is_kept(
    stores: Stores, tmp_path: Path, column: str, stored: str | bytes
) -> None:
    from novafabric.pii.dek import DEKStore

    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    keys = DEKStore(home / "dek.db")
    keys.get_or_create_dek("subject")
    keys.close()
    _damage((home / "dek.db", "data_subject_deks", "subject_id", "subject"), column, stored)

    body = {"subject_id": "subject", "capsule_ids": [RUN_ID], "confirmed": True}
    template = "/api/compliance/pii/erase"
    answer = stores.send("POST", template, body)
    if column == "subject_id":
        assert answer.status_code == 422 and MARKER not in answer.text
        assert "it may be the key of this subject" in answer.json()["detail"]
    else:
        _refused_with_a_text(stores, answer, "POST", template, "a stored subject key")

    recorded = stores.send("POST", "/api/compliance/erasure/request", body)
    assert recorded.status_code == 422 and recorded.json()["erased"] is False
    assert MARKER not in recorded.text
    connection = sqlite3.connect(home / "dek.db")
    assert connection.execute("SELECT count(*) FROM data_subject_deks").fetchone() == (1,)
    connection.close()


@pytest.mark.parametrize(
    "damaged",
    [
        b'{"fingerprint": "0123456789abcdef", "label": "\xff"}\n',
        b'{"fingerprint": "0123456789abcdef", "token_digest": "\\ud800"}\n',
        b'{"fingerprint": "0123456789abcdef", "token": "\\uDFFF"}\n',
        b'{"fingerprint": "0123456789abcdef", "token_digest": "a", "label": "\\ud800"}\n',
    ],
)
def test_one_damaged_line_does_not_refuse_the_other_issued_tokens(
    stores: Stores, tmp_path: Path, damaged: bytes
) -> None:
    def issue(label: str) -> dict[str, Any]:
        answer = stores.send("POST", "/api/admin/tokens", {**CONFIRMED, "label": label})
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    first, second = issue("first"), issue("second")
    path = tmp_path / "home" / "tokens.jsonl"
    path.write_bytes(damaged + path.read_bytes())

    assert stores.send("GET", "/api/runs", token=first["token"]).status_code == 200
    listed = stores.get("/api/admin/tokens")
    assert listed.status_code == 200, listed.text
    assert [entry["label"] for entry in listed.json()["tokens"]] == ["second", "first"]
    gone = stores.send("DELETE", f"/api/admin/tokens/{first['fingerprint']}")
    assert gone.status_code == 200, gone.text
    assert stores.send("GET", "/api/runs", token=first["token"]).status_code == 401
    assert stores.send("GET", "/api/runs", token=second["token"]).status_code == 200
    third = issue("third")
    assert stores.send("GET", "/api/runs", token=third["token"]).status_code == 200
    assert path.read_bytes().startswith(damaged), "the damaged line was changed"


def test_a_token_label_that_no_answer_can_hold_is_refused(stores: Stores, tmp_path: Path) -> None:
    """It was stored, and then the list of tokens was a 500 for everybody."""
    refused = stores.client.post(
        "/api/admin/tokens",
        headers={**HEADERS, "Content-Type": "application/json"},
        content=b'{"confirmed": true, "label": "\\ud800"}',
    )
    assert refused.status_code == 422, refused.text
    assert not (tmp_path / "home" / "tokens.jsonl").exists()
    emoji = stores.send("POST", "/api/admin/tokens", {**CONFIRMED, "label": "\U0001f511"})
    assert emoji.status_code == 200, emoji.text
    listed = stores.get("/api/admin/tokens").json()["tokens"]
    assert [entry["label"] for entry in listed] == ["\U0001f511"]
    token = emoji.json()["token"]
    assert stores.send("GET", "/api/runs", token=token).status_code == 200


def test_a_hold_reason_that_no_answer_can_hold(stores: Stores, tmp_path: Path) -> None:
    """The hold was stored and answered with a 500, and then the list was a 500 for everybody."""
    content = b'{"registry": "alpha", "reason": "\\ud800"}'
    refused = stores.client.post(
        "/api/holds", headers={**HEADERS, "Content-Type": "application/json"}, content=content
    )
    assert refused.status_code == 422, refused.text
    assert stores.get("/api/holds").json()["total_active"] == 0, "the hold was stored"

    good = stores.send("POST", "/api/holds", {"registry": "alpha", "reason": "\U0001f511"})
    (ledger,) = (tmp_path / "home").rglob("alpha/holds.jsonl")
    old = {**good.json(), "hold_id": "hold-old", "reason": "case \ud800", "released_at": None}
    ledger.write_bytes(ledger.read_bytes() + json.dumps(old).encode() + b"\n")
    listed = stores.get("/api/holds")
    assert listed.status_code == 200, listed.text
    (registry,) = listed.json()["registries"]
    assert [hold["reason"] for hold in registry["holds"]] == ["\U0001f511", "case \\ud800"]
    released = stores.send("POST", "/api/holds/hold-old/release")
    assert released.status_code == 200, released.text
    assert stores.get("/api/holds").json()["total_active"] == 1


def test_a_run_path_with_a_nul_is_refused_before_the_csv_starts(stores: Stores) -> None:
    _damage(_run(stores), "capsule_path", f"/{MARKER}\0")
    template = "/api/reports/run-history"
    for query in ("?format=csv", ""):
        answer = stores.get(template + query)
        _refused_with_a_text(stores, answer, "GET", template, "a run in the runs index")


def test_a_token_field_of_another_type_does_not_break_the_list(
    stores: Stores, tmp_path: Path
) -> None:
    issued = stores.send("POST", "/api/admin/tokens", {**CONFIRMED, "label": "good"})
    path = tmp_path / "home" / "tokens.jsonl"
    record = json.loads(path.read_text())
    lines = [path.read_text().rstrip("\n")]
    for field in ("label", "fingerprint", "created_at", "expires_at", "revoked"):
        nested = "[" * 900 + "]" * 900
        lines.append(json.dumps({**record, field: "NESTED"}).replace('"NESTED"', nested))
    path.write_text("\n".join(lines) + "\n")
    listed = stores.get("/api/admin/tokens")
    assert listed.status_code == 200, listed.text
    assert len(listed.json()["tokens"]) == 6
    assert stores.send("GET", "/api/runs", token=issued.json()["token"]).status_code == 200


def test_a_hold_ledger_line_nested_too_deep_blocks_no_release_and_no_list(
    stores: Stores, tmp_path: Path
) -> None:
    placed = [
        stores.send("POST", "/api/holds", {"registry": name, "reason": "r"}).json()["hold_id"]
        for name in ("alpha", "beta")
    ]
    (ledger,) = (tmp_path / "home").rglob("alpha/holds.jsonl")
    deep = b"[" * 100_000 + b"\n"
    ledger.write_bytes(ledger.read_bytes() + deep)
    assert stores.get("/api/holds").json()["total_active"] == 3, "the damaged line is not a hold"
    for hold_id in placed:
        released = stores.send("POST", f"/api/holds/{hold_id}/release")
        assert released.status_code == 200, released.text
    assert ledger.read_bytes().endswith(deep), "the damaged line was changed"
    assert stores.get("/api/holds").json()["total_active"] == 1


def test_one_damaged_hold_ledger_does_not_block_a_release_in_another(
    stores: Stores, tmp_path: Path
) -> None:
    def place(registry: str) -> str:
        answer = stores.send("POST", "/api/holds", {"registry": registry, "reason": "r"})
        assert answer.status_code == 200, answer.text
        return str(answer.json()["hold_id"])

    lost, kept = place("alpha"), place("beta")
    (ledger,) = (tmp_path / "home").rglob("alpha/holds.jsonl")
    ledger.write_bytes(ledger.read_bytes() + b"\xff\n")
    before = ledger.read_bytes()

    template = "/api/holds/{hold_id}/release"
    released = stores.send("POST", template.format(hold_id=kept))
    assert released.status_code == 200, released.text
    assert released.json()["registry"] == "beta"
    answer = stores.send("POST", template.format(hold_id=lost))
    _refused_with_a_text(stores, answer, "POST", template, "a hold ledger")
    assert ledger.read_bytes() == before
    assert stores.get("/api/holds").json()["total_active"] >= 1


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
