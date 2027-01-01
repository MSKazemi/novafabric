"""A value from a local store in a CLI table is printed, not read as Rich markup."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.cli.main import app

#: Crashes when read as markup; short enough not to wrap.
TEXT = "[/]x[b]"


@pytest.fixture(autouse=True)
def _wide(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "250")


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
