"""Deletes and sweeps scrub the databases, however they ran.

The server delete routes removed the rows and never touched the databases again,
and a sweep that was interrupted skipped its scrub; a later pass with nothing to
purge never made up for it.

A scrub reduces what is left of deleted text and may not remove all of it, so
these tests look at what ran and at the live rows, not at the bytes of the files.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from novafabric.cli.main import app
from novafabric.query import content_index as ci
from novafabric.registry.store import get_connection, init_schema
from novafabric.retention import actions, deferred_scrub, derived

pytestmark = pytest.mark.skipif(not ci.fts5_available(), reason="sqlite build lacks FTS5")

#: Made of two pieces, so that this file does not hold the word the tests look for.
WORD = "zz" + "needleword"
TOKEN = "local-token-" + "a" * 32
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
RUNS = ("cap-a", "cap-b")


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Two indexed capsules, both due for purge under registry ``prod``."""
    home = tmp_path / "home"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    for var in ("NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_DB_PATH"):
        monkeypatch.delenv(var, raising=False)
    policy = home / "registries" / "prod" / "retention-policy.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text(
        "registry: prod\nretention_days: 30\nbindings:\n"
        "  - {id: p, match: {tag: trade}, window: P90D, action: purge}\n"
    )
    created = (datetime.now(tz=timezone.utc) - timedelta(days=400)).isoformat()
    for run_id in RUNS:
        capsule = home / "capsules" / run_id
        capsule.mkdir(parents=True)
        (capsule / "capsule.json").write_text(json.dumps(
            {"run_id": run_id, "created_at": created, "metadata": {"tags": "trade"}}
        ))
        # The delete guard measures the age from capsule.yaml; without it a capsule is kept.
        (capsule / "capsule.yaml").write_text(
            f"run_id: {run_id}\ncreated_at: '{created}'\ncommand: [{WORD}]\n"
        )
    conn = get_connection(home / "registry.db")
    try:
        init_schema(conn)
        ci.reindex(conn, home / "capsules")
    finally:
        conn.close()
    assert _in_a_row(home)
    return home


def _in_a_row(home: Path) -> bool:
    with closing(sqlite3.connect(home / "registry.db")) as conn:
        return WORD in "\n".join(conn.iterdump())


def _scrub_due(home: Path) -> bool:
    with closing(sqlite3.connect(home / "registry.db")) as conn:
        return ci.scrub_needed(conn)


@pytest.fixture()
def compacted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The names of the databases a delete or a sweep ran ``VACUUM`` on."""
    names: list[str] = []
    real = derived._vacuum_database

    def spy(conn: sqlite3.Connection) -> None:
        names.append(Path(conn.execute("PRAGMA database_list").fetchone()[2]).name)
        real(conn)

    monkeypatch.setattr(derived, "_vacuum_database", spy)
    return names


def _apply() -> Result:
    return CliRunner().invoke(app, ["retention", "apply", "-r", "prod", "--yes", "--json"])


@pytest.mark.parametrize("route", ["dashboard", "v0", "bulk"])
def test_a_delete_route_scrubs_without_compacting(
    home: Path, compacted: list[str], route: str
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app as create_dashboard
    from novafabric.server import deps
    from novafabric.server.app import create_app as create_server
    from novafabric.server.config import ServerConfig

    capsules, db = home / "capsules", home / "registry.db"
    if route == "dashboard":
        api = create_dashboard(capsule_dir=capsules, token=TOKEN, db_path=db, static_dir=None)
    else:
        config = ServerConfig.model_validate({"db_path": str(db)})
        config.local_token = TOKEN
        api = create_server(config)
        api.dependency_overrides[deps.get_capsule_dir] = lambda: capsules

    with TestClient(api, base_url="http://127.0.0.1:4321") as client:
        if route == "bulk":
            answers = [client.post(
                "/v0/capsules/bulk-delete", json={"run_ids": list(RUNS)}, headers=HEADERS
            )]
        else:
            url = "/api/runs/{}?force=true" if route == "dashboard" else "/v0/capsules/{}"
            answers = [client.delete(url.format(run_id), headers=HEADERS) for run_id in RUNS]

        assert [a.status_code for a in answers] == [200] * len(answers)
        assert api.state.deferred_scrub.drain(60)
        # While the server still has the databases open.
        assert not _scrub_due(home)
        assert not _in_a_row(home)
        assert compacted == []  # VACUUM would make writes to a live server wait
        assert derived.scrub_pending()  # so it is still owed

    # A sweep finds nothing to purge, and runs it.
    assert _apply().exit_code == 0
    assert "registry.db" in compacted
    assert not derived.scrub_pending()


def test_a_capsule_delete_compacts_the_databases(home: Path, compacted: list[str]) -> None:
    result = CliRunner().invoke(app, ["capsule", "delete", "cap-a", "-r", "prod", "--force"])

    assert result.exit_code == 0, result.output
    assert "registry.db" in compacted
    assert not derived.scrub_pending()


def test_a_delete_succeeds_when_there_is_no_room_to_compact(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_room(conn: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(derived, "_vacuum_database", no_room)

    result = CliRunner().invoke(app, ["capsule", "delete", "cap-a", "-r", "prod", "--force"])

    assert result.exit_code == 0, result.output
    assert not (home / "capsules" / "cap-a").exists()
    assert "deleted text may remain" in result.stderr
    # The step named is the one that also rebuilds the search index.
    assert "nova search --reindex --all" in result.stderr
    assert derived.scrub_pending()


def test_a_note_made_while_a_scrub_runs_is_kept(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    derived._note_scrub_pending()
    real = derived._scrub_one

    def meanwhile(path: Path, **kwargs: Any) -> None:
        real(path, **kwargs)
        derived._note_scrub_pending()

    monkeypatch.setattr(derived, "_scrub_one", meanwhile)

    assert derived.scrub() == []
    assert derived.scrub_pending()


class _Job:
    def __init__(self, failures: list[str]) -> None:
        self.failures = failures
        self.runs = 0

    def run(self) -> list[str]:
        self.runs += 1
        return self.failures


def test_deletes_close_together_share_one_scrub(monkeypatch: pytest.MonkeyPatch) -> None:
    job = _Job([])
    monkeypatch.setattr(deferred_scrub, "scrub_job", lambda registry_path=None: job)
    scrubber = deferred_scrub.DeferredScrub(delay=30, interval=30)

    for _ in range(20):
        scrubber.request()

    assert job.runs == 0
    assert scrubber.drain(10)
    assert job.runs == 1


def test_a_scrub_that_keeps_failing_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    job = _Job(["registry.db: database is locked"])
    monkeypatch.setattr(deferred_scrub, "scrub_job", lambda registry_path=None: job)
    scrubber = deferred_scrub.DeferredScrub(delay=30, interval=30)

    scrubber.request()

    assert scrubber.drain(10)
    assert job.runs == 1 + deferred_scrub.RETRIES


def test_a_server_start_finishes_a_scrub_left_undone(home: Path) -> None:
    conn = sqlite3.connect(home / "registry.db")
    ci.delete_run(conn, "cap-a")
    ci.delete_run(conn, "cap-b")
    conn.execute("DELETE FROM runs_cache")
    conn.commit()
    conn.close()
    assert _scrub_due(home)
    scrubber = deferred_scrub.DeferredScrub(delay=0)

    scrubber.request_if_pending(home / "registry.db")

    assert scrubber.drain(60)
    assert not _scrub_due(home)


def test_an_interrupted_sweep_still_compacts_the_databases(
    home: Path, monkeypatch: pytest.MonkeyPatch, compacted: list[str]
) -> None:
    real = derived.drop_derived_rows
    purged: list[str] = []

    def interrupted(*args: Any, **kwargs: Any) -> None:
        if purged:
            raise KeyboardInterrupt
        purged.append(args[0])
        real(*args, **kwargs)

    monkeypatch.setattr(actions, "drop_derived_rows", interrupted)

    assert _apply().exit_code != 0
    assert "registry.db" in compacted
    assert not derived.scrub_pending()


def test_a_scrub_that_failed_is_done_by_a_pass_with_nothing_to_purge(
    home: Path, monkeypatch: pytest.MonkeyPatch, compacted: list[str]
) -> None:
    def busy(path: Path, **_: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as broken:
        broken.setattr(derived, "_scrub_one", busy)
        first = _apply()
    assert first.exit_code == 0, first.output
    assert "deleted text may remain" in first.stderr
    assert derived.scrub_pending()
    assert compacted == []

    second = _apply()

    assert second.exit_code == 0, second.output
    assert "registry.db" in compacted
    assert not derived.scrub_pending()


def test_a_pass_that_purges_nothing_and_owes_nothing_does_not_rewrite(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _apply().exit_code == 0
    scrubbed: list[bool] = []

    def scrub() -> list[str]:
        scrubbed.append(True)
        return []

    monkeypatch.setattr(actions, "scrub", scrub)

    assert _apply().exit_code == 0
    assert scrubbed == []


def _leave_a_scrub_due(home: Path) -> None:
    """A note, as a server's delete leaves it, and a second database to compact."""
    derived._note_scrub_pending()
    with closing(sqlite3.connect(derived.metadata_db_path())) as conn:
        conn.execute("CREATE TABLE t (x)")


def test_only_a_full_reindex_settles_a_scrub_left_due(home: Path) -> None:
    _leave_a_scrub_due(home)

    assert CliRunner().invoke(app, ["search", "--reindex"]).exit_code == 0
    assert derived.scrub_pending()

    result = CliRunner().invoke(app, ["search", "--reindex", "--all"])
    assert result.exit_code == 0, result.output
    assert not derived.scrub_pending()


@pytest.mark.parametrize(
    "broken",
    [(ci, "scrub_database"), (derived, "_scrub_one")],
    ids=["the-registry", "another-database"],
)
def test_a_full_reindex_that_could_not_compact_keeps_the_note(
    home: Path, monkeypatch: pytest.MonkeyPatch, broken: tuple[Any, str]
) -> None:
    _leave_a_scrub_due(home)

    def busy(*_: Any, **__: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(*broken, busy)

    result = CliRunner().invoke(app, ["search", "--reindex", "--all"])

    assert result.exit_code == 0, result.output
    assert "text may remain" in result.stderr
    assert derived.scrub_pending()


def test_the_advice_fits_the_database(home: Path) -> None:
    named = derived.scrub_advice(f"{derived.registry_db_path()}: locked")
    assert named == "run `nova search --reindex --all`"
    other = derived.scrub_advice(f"{home / 'server registry.db'}: locked")
    assert other == f"run `nova search --reindex --all --db-path '{home / 'server registry.db'}'`"
    assert derived.scrub_advice(f"{derived.metadata_db_path()}: locked") == named
