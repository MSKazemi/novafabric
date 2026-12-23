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


def _apply(*extra: str) -> dict[str, Any]:
    result = CliRunner().invoke(
        app,
        ["retention", "apply", "-r", "prod", "--yes", "--json", *extra],
        catch_exceptions=False,
    )
    assert result.exit_code == 0, result.output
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
    from novafabric.registry.runs_cache import ensure_runs_cache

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

    out = _apply()

    assert capsule.is_dir()
    assert [r["outcome"] for r in out["held"]] == ["error"]


def _index_rows(conn: sqlite3.Connection) -> int:
    return sum(
        conn.execute(f"SELECT COUNT(*) FROM {table} WHERE run_id = 'cap-old'").fetchone()[0]  # noqa: S608
        for table in ("runs_cache", "capsule_docs")
    )
