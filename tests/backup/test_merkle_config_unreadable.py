"""An unreadable novaseal.yaml is not evidence that there is no Merkle log.

When ``<home>/novaseal.yaml`` cannot be parsed, the seal-merkle coverage row was
``absent`` ("store not present"), yet that config may name a log outside the
home. The signed row now says ``skipped`` and why.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from novafabric.backup.coverage import _collect_merkle
from novafabric.backup.create import _member

SECRET_LINE = "tsa_password: hunter2-do-not-echo"


def _sqlite(path: Path) -> Path:
    conn = sqlite3.connect(path)
    conn.executescript("CREATE TABLE leaves (i INTEGER);")
    conn.close()
    return path


@pytest.fixture(autouse=True)
def _no_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVAFABRIC_SEAL_DB_PATH", raising=False)


@pytest.fixture()
def dirs(tmp_path: Path) -> tuple[Path, Path]:
    home = tmp_path / "home"
    stage = tmp_path / "stage"
    home.mkdir()
    stage.mkdir()
    return home, stage


@pytest.mark.parametrize(
    "text",
    [
        f"{SECRET_LINE}\nmerkle_db: [unclosed\n",
        "- a list\n- not a mapping\n",
    ],
    ids=["yaml-error", "not-a-mapping"],
)
def test_an_unreadable_config_is_skipped_with_a_reason(
    dirs: tuple[Path, Path], text: str
) -> None:
    home, stage = dirs
    (home / "novaseal.yaml").write_text(text, encoding="utf-8")

    row = _collect_merkle(home, stage, _member)

    assert row.members == []
    assert row.coverage.status == "skipped"
    assert row.coverage.detail is not None
    assert "novaseal.yaml" in row.coverage.detail
    assert "hunter2" not in row.coverage.detail


def test_a_non_utf8_config_is_skipped(dirs: tuple[Path, Path]) -> None:
    home, stage = dirs
    (home / "novaseal.yaml").write_bytes(b"merkle_db: /srv/caf\xe9.db\n")

    row = _collect_merkle(home, stage, _member)

    assert row.coverage.status == "skipped"


def test_no_config_is_still_absent(dirs: tuple[Path, Path]) -> None:
    home, stage = dirs

    assert _collect_merkle(home, stage, _member).coverage.status == "absent"


def test_a_config_without_merkle_db_is_still_absent(dirs: tuple[Path, Path]) -> None:
    home, stage = dirs
    (home / "novaseal.yaml").write_text("profile: local\n", encoding="utf-8")

    assert _collect_merkle(home, stage, _member).coverage.status == "absent"


def test_a_configured_log_outside_the_home_is_included(
    dirs: tuple[Path, Path], tmp_path: Path
) -> None:
    home, stage = dirs
    log = tmp_path / "elsewhere" / "merkle.db"
    log.parent.mkdir()
    _sqlite(log)
    (home / "novaseal.yaml").write_text(f"merkle_db: {log}\n", encoding="utf-8")

    row = _collect_merkle(home, stage, _member)

    assert row.coverage.status == "included"
    assert [m.path for m in row.members] == ["novaseal-merkle.db"]


def test_the_env_override_wins_over_an_unreadable_config(
    dirs: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, stage = dirs
    (home / "novaseal.yaml").write_text("merkle_db: [unclosed\n", encoding="utf-8")
    log = _sqlite(tmp_path / "env-merkle.db")
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(log))

    assert _collect_merkle(home, stage, _member).coverage.status == "included"
