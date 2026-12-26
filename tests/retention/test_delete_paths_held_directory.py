"""``nova serve`` delete, ``nova capsule delete`` and the retention purge keep to what they checked.

Each checks a capsule and then moves it aside to erase it. A name can be made to mean
something else in between: each case swaps it there, and the delete must refuse and leave
both directories as they were. ``nova server`` is covered by
``tests/server/test_run_routes_held_directory.py``.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app as cli
from novafabric.retention.actions import SweepExecutor
from novafabric.retention.models import (
    Decision,
    PlannedDecision,
    RetentionAction,
    RetentionActionRecord,
    SweepItem,
    SweepOutcome,
)
from novafabric.server import capsule_delete

RUN = "01M5JDD2Y0VKD0XK5YZ4CZNND8"
TOKEN = "local-token-" + "a" * 32
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
OLD = datetime.now(tz=timezone.utc) - timedelta(days=400)

runner = CliRunner()


class Layout:
    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path
        self.store = tmp_path / "home" / "capsules"
        self.run = self.store / RUN
        self.outside = tmp_path / "outside" / RUN
        self.moved = tmp_path / "moved"
        for directory, mark in ((self.run, "checked"), (self.outside, "never-checked")):
            directory.mkdir(parents=True)
            (directory / "capsule.yaml").write_text(
                f"run_id: {RUN}\ncreated_at: '{OLD.isoformat()}'\nmark: {mark}\n"
            )
        self.inside = _tree(self.run)
        self.other = _tree(self.outside)

    def link(self) -> None:
        self.run.rename(self.moved)
        self.run.symlink_to(self.outside, target_is_directory=True)

    def replace(self) -> None:
        """Not a link: a directory the checks were never run on."""
        self.run.rename(self.moved)
        shutil.copytree(self.outside, self.run)

    def assert_nothing_deleted(self) -> None:
        assert _tree(self.moved) == self.inside
        assert _tree(self.run) == self.other, "what is at the name was taken away"
        assert _tree(self.outside) == self.other
        aside = self.store.parent / ".deleting"
        assert not aside.exists() or not [p for p in aside.iterdir() if p.is_dir()]


def _tree(directory: Path) -> dict[str, bytes]:
    return {
        p.relative_to(directory).as_posix(): p.read_bytes()
        for p in sorted(directory.rglob("*"))
        if p.is_file()
    }


@pytest.fixture
def layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Layout:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dashboard.jsonl"))
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return Layout(tmp_path)


def _swapping(
    monkeypatch: pytest.MonkeyPatch, name: str, swap: Callable[[], None]
) -> list[bool]:
    """Run *swap* once, just before ``capsule_delete.name``; say whether it ran."""
    real = getattr(capsule_delete, name)
    reached: list[bool] = []

    def swapped(*args: Any, **kwargs: Any) -> Any:
        if not reached:
            reached.append(True)
            swap()
        return real(*args, **kwargs)

    monkeypatch.setattr(capsule_delete, name, swapped)
    return reached


_SWAP_AT = pytest.mark.parametrize("at", ["check_deletable", "execute_delete"])
_SWAP = pytest.mark.parametrize("how", ["link", "replace"])


# ---------- nova serve: DELETE /api/runs/{run_id} ----------


def _serve_delete(layout: Layout) -> Any:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    app = create_app(
        capsule_dir=layout.store, token=TOKEN, db_path=layout.root / "serve.db", static_dir=None
    )
    with TestClient(app, base_url="http://127.0.0.1:4321") as client:
        return client.delete(f"/api/runs/{RUN}", headers=HEADERS)


@_SWAP
@_SWAP_AT
def test_serve_delete_refuses_a_run_swapped_under_it(
    layout: Layout, monkeypatch: pytest.MonkeyPatch, how: str, at: str
) -> None:
    reached = _swapping(monkeypatch, at, getattr(layout, how))
    response = _serve_delete(layout)
    assert reached
    assert response.status_code == 409, f"{response.status_code} {response.text}"
    assert response.json()["detail"].startswith("run_changed: "), response.text
    layout.assert_nothing_deleted()


def test_serve_delete_refuses_a_linked_entry(layout: Layout) -> None:
    layout.link()
    response = _serve_delete(layout)
    assert response.status_code == 400, f"{response.status_code} {response.text}"
    assert response.json()["detail"].startswith("run_id refused:"), response.text
    layout.assert_nothing_deleted()


def test_serve_delete_of_an_unchanged_run_is_answered(layout: Layout) -> None:
    response = _serve_delete(layout)
    assert response.status_code == 200, response.text
    assert not layout.run.exists()


# ---------- nova capsule delete ----------


def _cli_delete() -> tuple[int, str]:
    result = runner.invoke(cli, ["capsule", "delete", RUN, "--registry", "default"])
    assert isinstance(result.exception, SystemExit) or result.exception is None, result.exception
    return result.exit_code, " ".join(result.output.split())


@_SWAP
@pytest.mark.parametrize(
    "at", ["check_deletable", "check_retention_window", "execute_delete"]
)
def test_cli_delete_refuses_a_run_swapped_under_it(
    layout: Layout, monkeypatch: pytest.MonkeyPatch, how: str, at: str
) -> None:
    reached = _swapping(monkeypatch, at, getattr(layout, how))
    code, shown = _cli_delete()
    assert reached
    assert code == 1, shown
    assert "changed" in shown and "Deleted capsule" not in shown, shown
    layout.assert_nothing_deleted()


def test_cli_delete_refuses_a_linked_entry(layout: Layout) -> None:
    layout.link()
    code, shown = _cli_delete()
    assert code == 1, shown
    assert "is a symbolic link" in shown, shown
    layout.assert_nothing_deleted()


def test_cli_delete_of_an_unchanged_run_is_done(layout: Layout) -> None:
    code, shown = _cli_delete()
    assert code == 0, shown
    assert not layout.run.exists()


# ---------- retention purge ----------


def _purge(layout: Layout, *, dry_run: bool = False) -> RetentionActionRecord:
    plan = PlannedDecision(
        item=SweepItem(item_id=RUN, created_at=OLD, path=layout.run),
        binding_id="b",
        matched_binding_ids=["b"],
        action=RetentionAction.PURGE,
        due_at=OLD,
        decision=Decision.DUE,
    )
    executor = SweepExecutor(registry="prod", principal="t", audit_log=None)
    (record,) = executor.execute([plan], dry_run=dry_run)
    return record


@_SWAP
@_SWAP_AT
def test_a_purge_skips_a_run_swapped_under_it(
    layout: Layout, monkeypatch: pytest.MonkeyPatch, how: str, at: str
) -> None:
    reached = _swapping(monkeypatch, at, getattr(layout, how))
    record = _purge(layout)
    assert reached
    assert record.outcome in (SweepOutcome.SKIPPED, SweepOutcome.ERROR), record
    assert "changed" in str(record.reason), record
    layout.assert_nothing_deleted()


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_purge_skips_a_linked_entry(layout: Layout, dry_run: bool) -> None:
    layout.link()
    record = _purge(layout, dry_run=dry_run)
    assert record.outcome is SweepOutcome.SKIPPED, record
    layout.assert_nothing_deleted()


def test_a_purge_of_an_unchanged_run_is_applied(layout: Layout) -> None:
    record = _purge(layout)
    assert record.outcome is SweepOutcome.APPLIED, record
    assert not layout.run.exists()
