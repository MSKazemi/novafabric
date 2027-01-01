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
from types import SimpleNamespace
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
    # A store that is gone is asked twice by a step that reads runs, not once for each run.
    assert len(calls) == 5


def test_a_store_lost_between_two_chains_says_how_many_were_not_checked(
    archive: Path, store: InMemoryWormAdapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = store.list_objects

    def listing(prefix: str) -> list[str]:
        return real(prefix) if "run-1" in prefix else _lost([])()

    monkeypatch.setattr(store, "list_objects", listing)
    step = _steps(_restore(archive, store, tmp_path))["verify-chains"]
    assert step.ok is False
    assert "2 chain(s) not checked" in step.detail


@pytest.mark.parametrize("error", [ConnectionError("cut short"), RuntimeError("access denied")])
def test_one_chain_that_cannot_be_read_does_not_stop_the_later_ones(
    archive: Path, store: InMemoryWormAdapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    """A damaged or refused object is no lost store: the next chain is read as usual."""
    real, read = store.get_object, []

    def get_object(key: str) -> bytes:
        read.append(key)
        if key.startswith("_capsule_log/acme/run-1/"):
            raise error
        return real(key)

    monkeypatch.setattr(store, "get_object", get_object)
    steps = _steps(_restore(archive, store, tmp_path))
    chains, sample = steps["verify-chains"], steps["verify-capsule-sample"]
    assert not chains.ok and "acme/run-1" in chains.detail and "not checked" not in chains.detail
    assert not sample.ok and "acme/run-1" in sample.detail
    assert "2 capsule(s) rebuilt" in steps["rebuild-metadata"].detail
    # Each of the three steps reads both later chains, and the sample both payloads.
    assert sum(key.startswith(("_capsule_log/acme/run-2/", "_capsule_log/acme/run-3/")) for key in read) == 6
    assert sum(key.startswith("capsules/") for key in read) == 2


@pytest.mark.parametrize("one_run", [True, False])
def test_the_spot_check_stops_asking_a_lost_store(
    archive: Path, store: InMemoryWormAdapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    one_run: bool,
) -> None:
    real, asked = store.get_object, []
    if one_run:  # its payloads are read one after the other, with no chain between them
        writer = ManifestChainWriter(store)
        for n in range(3):
            writer.append("acme", "run-1", capsule_uri=f"capsules/acme/{n}", capsule_sha256="0" * 64)

    def get_object(key: str) -> bytes:  # lost for good at the first payload
        return _lost(asked)(key) if asked or key.startswith("capsules/") else real(key)

    monkeypatch.setattr(store, "get_object", get_object)
    step = _steps(_restore(archive, store, tmp_path))["verify-capsule-sample"]
    assert not step.ok and len(asked) == 2
    assert "the object store failed" in step.detail and SECRET not in step.detail


@pytest.mark.parametrize("listing_too", [True, False])
def test_a_store_lost_in_one_tenant_is_not_asked_for_the_next(
    store: InMemoryWormAdapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listing_too: bool
) -> None:
    """The number of runs that were not rebuilt stays in the result."""
    from novafabric.backup.object_store_manifest import ObjectStoreListing
    from novafabric.backup.restore_manifest import _rebuild_metadata

    writer = ManifestChainWriter(store)
    writer.append("zeta", "run-9", capsule_uri="capsules/zeta/x", capsule_sha256="0" * 64)
    listing = ObjectStoreListing.model_construct(
        tenants=[
            SimpleNamespace(tenant="acme", runs=["run-1", "run-2", "run-3"]),
            SimpleNamespace(tenant="zeta", runs=["run-9"]),
        ]
    )
    asked: list[str] = []
    monkeypatch.setattr(store, "get_object", _lost(asked))
    if listing_too:
        real = store.iter_objects
        monkeypatch.setattr(
            store, "iter_objects", lambda p: _lost(asked)(p) if "zeta" in p else real(p)
        )
    step = _rebuild_metadata(store, listing, tmp_path)
    assert not step.ok
    assert "3 run(s) not rebuilt, nor 1 run(s) of 1 later tenant(s)" in step.detail
    assert len(asked) == 2 and not any("zeta" in key for key in asked)


def _answers(code: str, status: int) -> Exception:
    errors = pytest.importorskip("botocore.exceptions")
    return errors.ClientError(
        {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}, "GetObject"
    )


@pytest.mark.parametrize(("code", "status"), [("SlowDown", 503), ("ExpiredToken", 400)])
def test_the_checks_stop_asking_a_store_that_only_answers_with_errors(
    archive: Path, store: InMemoryWormAdapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    code: str, status: int,
) -> None:
    monkeypatch.setattr(
        store, "get_object", lambda _key: (_ for _ in ()).throw(_answers(code, status))
    )
    steps = _steps(_restore(archive, store, tmp_path))
    assert "3 chain(s) not checked" in steps["verify-chains"].detail
    assert "the object store failed" in steps["verify-capsule-sample"].detail


@pytest.mark.parametrize("payloads_per_run", [1, 3])
@pytest.mark.parametrize("fault", ["server-error", "no-answer"])
def test_the_spot_check_stops_when_only_the_payloads_fail(
    monkeypatch: pytest.MonkeyPatch, fault: str, payloads_per_run: int
) -> None:
    """The chain of each run can be read, which says nothing about its payloads."""
    from novafabric.backup.object_store_manifest import ObjectStoreListing
    from novafabric.backup.restore_manifest import _sample_capsules

    store = InMemoryWormAdapter()
    writer = ManifestChainWriter(store)
    for run in ("run-1", "run-2", "run-3"):
        for n in range(payloads_per_run):
            writer.append("acme", run, capsule_uri=f"capsules/{run}/{n}", capsule_sha256="0" * 64)
    runs = [SimpleNamespace(run_id=f"run-{n}") for n in (1, 2, 3)]
    listing = ObjectStoreListing.model_construct(tenants=[SimpleNamespace(tenant="acme", runs=runs)])
    error = _answers("SlowDown", 503) if fault == "server-error" else ConnectionError("gone")
    real, asked = store.get_object, []

    def get_object(key: str) -> bytes:
        if not key.startswith("capsules/"):
            return real(key)
        asked.append(key)
        raise error

    monkeypatch.setattr(store, "get_object", get_object)
    step = _sample_capsules(store, listing, 9)
    assert not step.ok and step.detail.startswith("the object store failed")
    assert len(asked) == 2


def test_a_good_read_between_two_unanswered_ones_keeps_the_checks_going(
    archive: Path, store: InMemoryWormAdapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = store.get_object

    def get_object(key: str) -> bytes:
        return real(key) if "/run-2/" in key or "capsules/" in key else _lost([])(key)

    monkeypatch.setattr(store, "get_object", get_object)
    steps = _steps(_restore(archive, store, tmp_path))
    for name in ("verify-chains", "verify-capsule-sample"):
        assert "acme/run-1" in steps[name].detail and "acme/run-3" in steps[name].detail
        assert "the object store failed" not in steps[name].detail


def test_the_spot_check_keeps_a_wrong_hash_when_the_store_is_lost_after_it(
    archive: Path, store: InMemoryWormAdapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, payloads = store.get_object, []

    def get_object(key: str) -> bytes:
        if payloads:
            return _lost([])(key)
        if key.startswith("capsules/"):
            payloads.append(key)
            return b"other content"
        return real(key)

    monkeypatch.setattr(store, "get_object", get_object)
    step = _steps(_restore(archive, store, tmp_path))["verify-capsule-sample"]
    assert not step.ok and step.detail.startswith("the object store failed")
    assert f"{payloads[0]}: SHA-256 mismatch" in step.detail


def test_the_spot_check_tries_no_more_runs_than_were_asked_for(
    store: InMemoryWormAdapter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that the store refuses counts, or a sample of one would go through all runs."""
    from novafabric.backup.object_store_manifest import ObjectStoreListing
    from novafabric.backup.restore_manifest import _sample_capsules

    runs = [SimpleNamespace(run_id=f"run-{n}") for n in (1, 2, 3)]
    listing = ObjectStoreListing.model_construct(tenants=[SimpleNamespace(tenant="acme", runs=runs)])
    asked: list[str] = []

    def get_object(key: str) -> bytes:
        asked.append(key)
        raise _answers("AccessDenied", 403)

    monkeypatch.setattr(store, "get_object", get_object)
    assert not _sample_capsules(store, listing, 1).ok
    assert len(asked) == 1


def test_a_listing_that_fails_keeps_the_warnings_of_the_tenant_before(
    store: InMemoryWormAdapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.backup.object_store_manifest import ObjectStoreListing
    from novafabric.backup.restore_manifest import _rebuild_metadata

    listing = ObjectStoreListing.model_construct(
        tenants=[SimpleNamespace(tenant="acme"), SimpleNamespace(tenant="zeta")]
    )
    real_get, real_iter = store.get_object, store.iter_objects
    monkeypatch.setattr(
        store, "get_object", lambda k: _lost([])(k) if "run-3" in k else real_get(k)
    )
    monkeypatch.setattr(
        store, "iter_objects", lambda p: _lost([])(p) if "zeta" in p else real_iter(p)
    )
    step = _rebuild_metadata(store, listing, tmp_path)
    assert not step.ok and SECRET not in step.detail
    assert "cannot list the chain log" in step.detail and "2 capsule(s) rebuilt" in step.detail
    assert "acme/run-3" in step.detail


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


def test_a_full_disk_during_a_manifest_restore_is_a_report(
    archive: Path, store: InMemoryWormAdapter, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_: object, **__: object) -> int:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("novafabric.backup.restore_manifest._extract_members", full)

    result = restore_backup(archive, home=tmp_path / "restored", adapter=store)

    assert not result.ok
    said = " ".join(s.detail for s in result.steps if not s.ok)
    assert "No space left on device" in said and "Do not use" in said, said


def test_a_manifest_restore_with_a_log_that_cannot_be_read_fails_after_the_files(
    archive: Path, store: InMemoryWormAdapter, tmp_path: Path
) -> None:
    """Not refused up front, as the documentation says of a manifest-only set."""
    log = tmp_path / "not-a-file"
    log.mkdir()
    target = tmp_path / "restored"

    result = restore_backup(archive, home=target, adapter=store, decision_log_path=log)

    assert not result.ok
    assert (target / "registry.db").exists()
    assert not next(s for s in result.steps if s.name == "crypto-shred-replay").ok
    assert not next(s for s in result.steps if s.name == "capsule-erasure-replay").ok
