"""A value from a local store in a CLI table is printed, not read as Rich markup."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner, Result

from novafabric.cli.main import app

#: Crashes when read as markup; short enough not to wrap.
TEXT = "[/]x[b]"


@pytest.fixture(autouse=True)
def _wide(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "250")
    # A console keeps the width it was created with, so a module that an earlier test imported
    # at 80 columns would still cut these tables.
    for name, module in list(sys.modules.items()):
        console = getattr(module, "console", None) if name.startswith("novafabric.cli") else None
        if isinstance(console, Console):
            monkeypatch.setattr(console, "_width", 250)


def _run(*args: str) -> Result:
    result = CliRunner().invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return result


def test_kg_alias_list(tmp_path: Path) -> None:
    db = str(tmp_path / "alias.db")
    _run("kg", "alias", "register", TEXT, "canon[/]", "--alias-db", db)

    said = _run("kg", "alias", "list", "canon[/]", "--alias-db", db).output

    assert TEXT in said and "canon[/]" in said


def test_kg_entity_queue_list(tmp_path: Path) -> None:
    from novafabric.kg.review_queue import HumanReviewQueueWriter, ReviewItem

    db = tmp_path / "queue.db"
    HumanReviewQueueWriter(db_path=db).enqueue(
        ReviewItem(alias=TEXT, entity_type="model", suggested_canonical="[/]c")
    )

    said = _run("kg", "entity-queue", "list", "--output", "text", "--queue-db", str(db)).output

    assert TEXT in said and "[/]c" in said


def test_server_api_key_list(tmp_path: Path) -> None:
    db = str(tmp_path / "registry.db")
    _run("server", "api-key", "create", "--owner", TEXT, "--db-path", db)

    said = _run("server", "api-key", "list", "--db-path", db).output

    assert TEXT in said


def test_kg_detect_title(tmp_path: Path) -> None:
    capsule = tmp_path / "c[b]"
    capsule.mkdir()
    edge = {
        "edge_type": "consumed",
        "source": {"kind": "run", "run_id": "r1"},
        "target": {"kind": "asset", "asset_ref": "a@1", "registry": "local"},
        "confidence": "observed",
        "capsule_run_id": "r1",
    }
    (capsule / "lineage.jsonl").write_text(json.dumps(edge) + "\n")

    said = _run("kg", "detect", str(capsule)).output

    assert "c[b]" in said


def test_server_scim_audit_trail(tmp_path: Path) -> None:
    from novafabric.server.scim_store import append_audit_event

    db = tmp_path / "registry.db"
    append_audit_event(
        actor="idp",
        operation="user.create",
        resource_type="User",
        subject=TEXT,
        roles_before=[],
        roles_after=["[/]r"],
        db_path=db,
    )

    said = _run("server", "list-scim-events", "--db-path", str(db)).output

    assert TEXT in said and "[/]r" in said


@pytest.mark.parametrize("command", ["status", "plan"])
def test_retention_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    registry = "r[b]"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    policy = tmp_path / "home" / "registries" / registry / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text(
        "version: 1\nregistry: 'r[b]'\nretention_days: 30\ndeletion_mode: defensible\n"
        "bindings:\n  - id: '[/]x'\n    match: {tag: trade}\n    window: P90D\n"
        "    action: purge\n"
    )
    capsule = tmp_path / "capsules" / "cap-old"
    capsule.mkdir(parents=True)
    record = {"run_id": "cap-old", "created_at": "2020-01-01T00:00:00Z"}
    (capsule / "capsule.json").write_text(json.dumps(record | {"metadata": {"tags": "trade"}}))

    said = _run(
        "retention", command, "--registry", registry, "--capsule-dir", str(tmp_path / "capsules")
    ).output

    assert registry in said and "[/]x" in said
