"""``nova retention apply`` keeps what a policy says to keep, and leaves no index copy.

Three defects in the sweep: a ``legal_hold: true`` binding was honoured only when it
happened to be the primary binding; a purge ignored the policy's ``retention_days``
window that ``nova capsule delete`` enforces; and a purged capsule's text stayed in
the registry's search index.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge, node_from_edge_dict
from novafabric.query.content_index import Doc, ensure_content_index, index_docs
from novafabric.registry.runs_cache import ensure_runs_cache
from novafabric.registry.store import get_connection, init_schema
from novafabric.retention.holds import place_hold
from novafabric.server import capsule_index

_PURGE = "  - {id: purge-old, match: {tag: trade}, window: P90D, action: purge}\n"
_HOLD = "  - {id: keep, match: {tag: trade}, window: P90D, action: %s, legal_hold: true}\n"


def _setup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bindings: str,
    *,
    retention_days: int = 30,
) -> Path:
    home = tmp_path / "home"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.delenv("NOVAFABRIC_DB_PATH", raising=False)
    policy = home / "registries" / "prod" / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text(f"registry: prod\nretention_days: {retention_days}\nbindings:\n{bindings}")
    capsule = home / "capsules" / "cap-old"
    capsule.mkdir(parents=True)
    created = datetime.now(tz=timezone.utc) - timedelta(days=400)
    (capsule / "capsule.json").write_text(
        json.dumps(
            {"run_id": "cap-old", "created_at": created.isoformat(), "metadata": {"tags": "trade"}}
        )
    )
    (capsule / "capsule.yaml").write_text("run_id: cap-old\ncommand: needle-text\n")
    return capsule


def _apply(*extra: str, code: int = 0) -> dict[str, Any]:
    result = CliRunner().invoke(
        app,
        ["retention", "apply", "-r", "prod", "--yes", "--json", *extra],
        catch_exceptions=False,
    )
    assert result.exit_code == code, result.output
    return dict(json.loads(result.stdout))


@pytest.mark.parametrize(
    ("bindings", "extra"),
    [
        (_PURGE + _HOLD % "purge", ()),
        (_HOLD % "purge" + _PURGE, ()),
        (_PURGE + _HOLD.replace("P90D", "P10000D") % "purge", ()),
        (_PURGE + _HOLD % "expire-metadata", ("--action", "purge")),
    ],
    ids=["hold-listed-second", "hold-listed-first", "hold-not-yet-due", "action-filter"],
)
def test_a_legal_hold_binding_holds_the_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bindings: str, extra: tuple[str, ...]
) -> None:
    capsule = _setup(tmp_path, monkeypatch, bindings)

    out = _apply(*extra)

    assert capsule.is_dir()
    assert not (capsule / "retention-expired.json").exists()
    assert [r["reason"] for r in out["held"]] == ["legal_hold_active"]


def test_a_hold_on_another_registry_placed_at_the_prompt_stops_the_purge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch, _PURGE)

    def confirm_while_a_hold_lands(*_: object, **__: object) -> bool:
        place_hold("another-registry", "subpoena arrived", actor="legal")
        return True

    monkeypatch.setattr("typer.confirm", confirm_while_a_hold_lands)
    result = CliRunner().invoke(app, ["retention", "apply", "-r", "prod", "--json"])

    assert capsule.is_dir(), result.output
    assert "legal_hold_active" in result.output


def test_a_purge_waits_for_the_policy_retention_days(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch, _PURGE, retention_days=3650)

    out = _apply()

    assert capsule.is_dir()
    assert [r["reason"] for r in out["held"]] == ["retention_window"]


def test_a_purge_removes_the_capsule_and_its_search_index_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch, _PURGE)
    conn = get_connection()
    init_schema(conn)
    ensure_runs_cache(conn)
    capsule_index.upsert_capsule(conn, capsule.parent, "cap-old", {"command": "needle-text"})
    assert _index_rows(conn) > 0
    conn.close()

    _apply()

    assert not capsule.exists()
    conn = get_connection()
    assert _index_rows(conn) == 0
    conn.close()


def test_a_purge_keeps_the_capsule_when_its_index_cannot_be_cleared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch, _PURGE)
    (tmp_path / "home" / "registry.db").write_text("not a database " * 100)

    out = _apply(code=1)

    assert capsule.is_dir()
    assert [r["outcome"] for r in out["held"]] == ["error"]


def test_a_purge_clears_lineage_and_metadata_rows_and_leaves_no_deleted_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVAFABRIC_METADATA_DB_PATH", raising=False)
    capsule = _setup(tmp_path, monkeypatch, _PURGE)
    home = tmp_path / "home"
    with LineageStore() as store:
        for run_id, asset in (("cap-old", "needle-asset"), ("cap-kept", "kept-asset")):
            _lineage(store, run_id, asset, "shared-asset")
    conn = get_connection()
    init_schema(conn)
    ensure_runs_cache(conn)
    ensure_content_index(conn)
    index_docs(conn, "cap-old", [Doc("cap-old", "trace", "x", 1, "zzneedleword")])
    conn.commit()
    conn.close()
    with sqlite3.connect(home / "metadata.db") as meta:
        meta.execute("CREATE TABLE runs (run_id TEXT, tenant_id TEXT)")
        meta.executemany("INSERT INTO runs VALUES (?, 't')", [("cap-old",), ("cap-kept",)])
    meta.close()

    _apply()

    assert not capsule.exists()
    with sqlite3.connect(home / "registry.db") as conn:
        edges = conn.execute("SELECT DISTINCT capsule_run_id FROM lineage_edges").fetchall()
        refs = {row[0] for row in conn.execute("SELECT ref FROM lineage_nodes")}
    conn.close()
    assert edges == [("cap-kept",)]
    assert refs == {"cap-kept", "local:kept-asset", "local:shared-asset"}
    with sqlite3.connect(home / "metadata.db") as meta:
        assert meta.execute("SELECT run_id FROM runs").fetchall() == [("cap-kept",)]
    meta.close()
    for db in home.glob("*.db*"):
        data = db.read_bytes()
        assert b"zzneedleword" not in data and b"needle-asset" not in data, db.name


def test_a_purge_reports_a_database_it_cannot_scrub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch, _PURGE)
    conn = get_connection()
    init_schema(conn)
    conn.close()

    def busy(path: Path, **_: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("novafabric.retention.derived._scrub_one", busy)
    result = CliRunner().invoke(app, ["retention", "apply", "-r", "prod", "--yes", "--json"])

    assert result.exit_code == 0, result.output
    assert not capsule.exists()
    assert "deleted text may remain" in result.stderr
    assert json.loads(result.stdout)["mode"] == "apply"


def _lineage(store: LineageStore, run_id: str, *assets: str) -> None:
    edges = [
        LineageEdge(
            edge_type="consumed",
            source={"kind": "run", "run_id": run_id},
            target={"kind": "asset", "registry": "local", "asset_ref": asset},
            confidence="observed",
            capsule_run_id=run_id,
        )
        for asset in assets
    ]
    nodes = [node_from_edge_dict(d) for e in edges for d in (e.source, e.target)]
    store.replace_capsule_lineage(nodes, edges, run_id)


def _index_rows(conn: sqlite3.Connection) -> int:
    return sum(
        conn.execute(f"SELECT COUNT(*) FROM {table} WHERE run_id = 'cap-old'").fetchone()[0]  # noqa: S608
        for table in ("runs_cache", "capsule_docs")
    )


@pytest.mark.parametrize(
    ("action", "method"),
    [("expire-metadata", "_apply_expire"), ("crypto-shred", "_apply_crypto_shred")],
)
def test_a_failed_action_fails_the_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str, method: str
) -> None:
    """Only a failed purge exited 1: a cron job read a failed erasure as done."""
    binding = f"  - {{id: b, match: {{tag: trade}}, window: P90D, action: {action}}}\n"
    _setup(tmp_path, monkeypatch, binding)

    def fails(*_args: object) -> None:
        raise OSError("disk is full")

    monkeypatch.setattr(f"novafabric.retention.actions.SweepExecutor.{method}", fails)

    out = _apply(code=1)

    assert [r["outcome"] for r in out["held"]] == ["error"]


def test_a_sweep_whose_actions_succeed_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binding = "  - {id: b, match: {tag: trade}, window: P90D, action: expire-metadata}\n"
    capsule = _setup(tmp_path, monkeypatch, binding)

    out = _apply()

    assert [r["outcome"] for r in out["due"]] == ["applied"]
    assert (capsule / "retention-expired.json").is_file()
