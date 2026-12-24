"""``nova restore`` of a manifest-only set when the object store fails after the first check.

The home is already changed by then. The restore ended in the client's own error, which can
quote a password in the endpoint URL, and skipped the steps after it: the replay of the crypto
shreds and the check of the state databases. Now each step that needs the store fails, the
others run, and the result names both.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.backup.create import create_backup
from novafabric.backup.models import RestoreResult
from novafabric.backup.restore import restore_backup
from novafabric.cli.main import app
from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.object_capsule_store.cas import compute_sha256
from novafabric.object_capsule_store.manifest_chain import ManifestChainWriter

SECRET = "hidden-" + "word"
ENDPOINT = f"http://nova:{SECRET}@127.0.0.1:1"


@pytest.fixture(autouse=True)
def _environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.setenv("NOVA_S3_ENDPOINT_URL", ENDPOINT)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova-home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))


@pytest.fixture
def store() -> InMemoryWormAdapter:
    adapter = InMemoryWormAdapter()
    writer = ManifestChainWriter(adapter)
    for run in ("run-1", "run-2", "run-3"):
        sha = compute_sha256(run.encode())
        key = f"capsules/acme/{sha[:4]}/{sha}/data.zst"
        adapter.put_object(key, run.encode(), sha256_hex=sha, retention_days=1)
        writer.append("acme", run, capsule_uri=key, capsule_sha256=sha)
    return adapter


@pytest.fixture
def archive(tmp_path: Path, store: InMemoryWormAdapter) -> Path:
    from novafabric.registry.store import get_connection, init_schema

    home = tmp_path / "home"
    home.mkdir()
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    out = tmp_path / "m.tar.gz"
    return create_backup(out, home=home, profile="manifest", adapter=store).archive_path


def _lost(calls: list[str]) -> Callable[..., Any]:
    def call(key: str = "", *_args: Any, **_kwargs: Any) -> Any:
        calls.append(key)
        raise ConnectionError(f'Could not connect to the endpoint URL: "{ENDPOINT}/b"')

    return call


def _steps(result: RestoreResult) -> dict[str, Any]:
    return {step.name: step for step in result.steps}


def _restore(archive: Path, store: InMemoryWormAdapter, tmp_path: Path) -> RestoreResult:
    return restore_backup(
        archive, home=tmp_path / "restored", adapter=store, sample=3,
        audit_log_path=tmp_path / "audit.jsonl",
    )


def test_a_store_lost_after_the_probe_fails_its_steps_and_the_others_run(
    archive: Path, store: InMemoryWormAdapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy = _restore(archive, store, tmp_path / "first")
    assert healthy.ok, [step for step in healthy.steps if not step.ok]

    calls: list[str] = []
    for method in ("list_objects", "iter_objects", "get_object"):
        monkeypatch.setattr(store, method, _lost(calls))
    result = _restore(archive, store, tmp_path / "second")

    assert result.ok is False
    assert [step.name for step in result.steps] == [step.name for step in healthy.steps]
    failed = {step.name for step in result.steps if not step.ok}
    assert failed == {"verify-chains", "rebuild-metadata", "verify-capsule-sample"}
    text = " ".join(step.detail for step in result.steps)
    assert SECRET not in text
    assert "ConnectionError" in _steps(result)["verify-chains"].detail
    assert "3 chain(s) not checked" in _steps(result)["verify-chains"].detail
    # A store that is gone is asked once for each step, not once for each run.
    assert len(calls) == 3


def test_a_store_lost_between_two_chains_says_how_many_were_not_checked(
    archive: Path, store: InMemoryWormAdapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = store.list_objects

    def listing(prefix: str) -> list[str]:
        return _lost([])() if "run-2" in prefix else real(prefix)

    monkeypatch.setattr(store, "list_objects", listing)
    step = _steps(_restore(archive, store, tmp_path))["verify-chains"]
    assert step.ok is False
    assert "2 chain(s) not checked" in step.detail


def test_one_commit_that_cannot_be_parsed_does_not_stop_the_other_checks(
    archive: Path, store: InMemoryWormAdapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVA_S3_ENDPOINT_URL")  # its password hides the text of every error
    key = next(k for k in store.all_keys() if k.startswith("_capsule_log/acme/run-1/"))
    store._store[key] = b'{"stored-text-7731": 1}'
    result = _restore(archive, store, tmp_path)
    detail = _steps(result)["verify-chains"].detail
    assert result.ok is False
    assert "acme/run-1" in detail and "not checked" not in detail
    assert "acme/run-1" in _steps(result)["rebuild-metadata"].detail
    assert "stored-text-7731" not in " ".join(step.detail for step in result.steps)
    assert _steps(result)["verify-state-dbs"].ok


def test_the_command_reports_the_failed_steps(
    archive: Path, store: InMemoryWormAdapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for method in ("list_objects", "iter_objects", "get_object"):
        monkeypatch.setattr(store, method, _lost([]))
    monkeypatch.setattr(
        "novafabric.object_capsule_store.backend_router.make_adapter", lambda **_kwargs: store
    )
    result = CliRunner().invoke(
        app, ["restore", str(archive), "--home", str(tmp_path / "cli"), "--backend", "s3"]
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert "verify-chains" in result.output and "verify-state-dbs" in result.output
    assert SECRET not in result.output


@pytest.mark.parametrize(
    "error", [sqlite3.OperationalError("database or disk is full"), PermissionError(13, "denied")]
)
def test_a_metadata_database_that_cannot_be_written_is_a_failed_step(
    archive: Path,
    store: InMemoryWormAdapter,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    def rebuild(*_args: Any, **_kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr("novafabric.object_capsule_store.rebuild.rebuild_metadata_db", rebuild)
    result = _restore(archive, store, tmp_path)
    assert [step.name for step in result.steps if not step.ok] == ["rebuild-metadata"]
    assert str(error) in _steps(result)["rebuild-metadata"].detail
    assert {"crypto-shred-replay", "verify-state-dbs"} <= set(_steps(result))


@pytest.mark.parametrize("lost", [False, True])
def test_an_older_rebuilt_database_is_moved_aside(
    archive: Path, store: InMemoryWormAdapter, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, lost: bool,
) -> None:
    """The rebuild adds to the file it finds, so runs of another store stayed in it."""
    home = tmp_path / "used"
    home.mkdir()
    old = home / "nova-metadata-rebuild.db"
    old.write_bytes(b"an older file")
    if lost:
        monkeypatch.setattr(store, "iter_objects", _lost([]))
    result = restore_backup(
        archive, home=home, adapter=store, force=True, audit_log_path=tmp_path / "audit.jsonl"
    )
    assert result.moved_aside is not None
    assert (Path(result.moved_aside) / old.name).read_bytes() == b"an older file"
    assert result.ok is not lost
    assert old.exists() is not lost
