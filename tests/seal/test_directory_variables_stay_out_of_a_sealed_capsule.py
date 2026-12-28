"""A directory NovaFabric takes from the environment may not add to a sealed capsule.

The directory options were already refused. The same directories can also come
from a variable, or from a library argument, so the writer behind each refuses.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from _sealed_capsule import seal_home, sealed_capsule, tree, verifies
from typer.testing import CliRunner

from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.cli.main import app

RUN = "01HXNEWRVN000000000000000A"


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_SEAL_DB_PATH", "XDG_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setenv("NOVAFABRIC_KEYRING_DIR", str(tmp_path / "keyring"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dashboard.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    seal_home(tmp_path / "home", monkeypatch)
    return sealed_capsule(tmp_path / RUN)


COMMANDS: dict[str, tuple[str, list[str]]] = {
    "session new": ("NOVAFABRIC_SESSION_DIR", ["session", "new"]),
    "session reindex": ("NOVAFABRIC_SESSION_DIR", ["session", "reindex"]),
    "ratchet init": ("NOVAFABRIC_RATCHET_DIR", ["seal", "ratchet", "init", "--node-id", "n1"]),
    "promote keygen": ("NOVAFABRIC_KEYRING_DIR", ["promote", "keygen", "--identity", "a@b"]),
    "init": ("NOVAFABRIC_HOME", ["init"]),
    "seal init": ("NOVAFABRIC_HOME", ["seal", "init"]),
    "session new (home)": ("NOVAFABRIC_HOME", ["session", "new"]),
    "ratchet init (home)": ("NOVAFABRIC_HOME", ["seal", "ratchet", "init", "--node-id", "n1"]),
    "view save": ("NOVAFABRIC_VIEWS_DIR", ["view", "save", "v", "--select", "count()"]),
}


@pytest.mark.parametrize("name", sorted(COMMANDS))
def test_a_command_is_refused_without_a_traceback(
    name: str, capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    variable, args = COMMANDS[name]
    monkeypatch.setenv(variable, str(capsule / "below"))
    before = tree(capsule)

    result = CliRunner().invoke(app, args)

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert "Nothing was written" in " ".join(result.output.split())
    assert tree(capsule) == before


def test_experiment_run_keeps_its_record_out_of_a_sealed_capsule(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dataset = tmp_path / "data.jsonl"
    dataset.write_text('{"item_id": "item-1", "input": "hello"}\n')
    monkeypatch.setenv("NOVAFABRIC_EXPERIMENTS_DIR", str(capsule / "below"))
    before = tree(capsule)

    result = CliRunner().invoke(
        app,
        [
            "experiment", "run", "--dataset", str(dataset), "--target", "stub-agent@1.0.0",
            "--runs-dir", str(tmp_path / "items"), sys.executable, "-c", "pass",
        ],
    )  # fmt: skip

    assert result.exit_code == 2, result.output
    assert "Nothing was written" in " ".join(result.output.split())
    assert tree(capsule) == before and verifies(capsule)


def _session() -> None:
    from novafabric.session.manifest import new_session, save_session

    save_session(new_session())


def _ratchet() -> None:
    from novafabric.trust.novaseal.ratchet import init_ratchet

    init_ratchet("n1")


def _keyring() -> None:
    from novafabric.trust.keyring import ensure_keypair

    ensure_keypair("a@b")


def _spool() -> None:
    from novafabric._paths import spool_dir
    from novafabric.capture.spool_sink import SpoolSink

    SpoolSink(spool_dir())


def _snapshots() -> None:
    from novafabric.serve.topology.snapshot_store_3d import SnapshotStore3D

    SnapshotStore3D()


def _dashboard() -> None:
    from novafabric.dashboards import Widget
    from novafabric.dashboards._store import default_store

    default_store().save_widget(Widget(id="w", title="t", raw={"id": "w", "title": "t"}))


def _issued_token() -> None:
    from novafabric.serve.token_store import issue

    issue("label", "token")


def _serve_token() -> None:
    from novafabric.serve.auth import write_token_file

    write_token_file("token")


def _server_token() -> None:
    from novafabric.server.local_token import ensure_local_token

    ensure_local_token()


def _link() -> None:
    from novafabric.serve.link_files import create_link, link_dir

    create_link(link_dir())


def _end_sessions() -> None:
    from novafabric.serve.link_files import end_all_sessions, link_dir

    end_all_sessions(link_dir())


def _daemon() -> None:
    from novafabric._paths import daemon_socket_path
    from novafabric.daemon.server import CaptureDaemon

    # A unix socket path is limited to about 107 bytes, which a temporary folder can
    # pass before the seal is looked at: bind it from the folder that holds the capsule.
    socket_path = daemon_socket_path()
    holder = Path(os.environ["NOVAFABRIC_HOME"]).parents[1]
    back = os.getcwd()
    os.chdir(holder)
    try:
        daemon = CaptureDaemon(socket_path.relative_to(holder))
        daemon.bind()
        daemon.close()
    finally:
        os.chdir(back)


def _signing_key() -> None:
    from novafabric._paths import local_key_path
    from novafabric.evidence.signing import ensure_signing_key

    ensure_signing_key(local_key_path())


def _hold() -> None:
    from novafabric.retention.holds import place_hold

    place_hold("registry", "reason", actor="someone")


def _private_database() -> None:
    from novafabric._paths import nova_home
    from novafabric.pii._private_sqlite import prepare_private_database

    prepare_private_database(nova_home() / "dek.db")


def _import() -> None:
    from novafabric.import_blob.service import import_batch

    import_batch(Path("no-such-batch"), allow_unsigned=True)


def _retention() -> None:
    from novafabric._paths import nova_home
    from novafabric.retention.actions import SweepExecutor

    executor = SweepExecutor(
        registry="r",
        principal="someone",
        audit_log=None,
        receipt_dir=nova_home() / "evidence" / "erasure",
    )
    executor.execute([], dry_run=False)


#: The variable a writer's directory comes from, and a call that writes there.
WRITERS: dict[str, tuple[str, Callable[[], None]]] = {
    "session": ("NOVAFABRIC_SESSION_DIR", _session),
    "ratchet": ("NOVAFABRIC_RATCHET_DIR", _ratchet),
    "keyring": ("NOVAFABRIC_KEYRING_DIR", _keyring),
    "spool": ("NOVAFABRIC_SPOOL_DIR", _spool),
    "snapshots": ("TV5_SNAPSHOT_DIR", _snapshots),
    "dashboard": ("NOVAFABRIC_HOME", _dashboard),
    "issued token": ("NOVAFABRIC_HOME", _issued_token),
    "serve token": ("NOVAFABRIC_HOME", _serve_token),
    "server token": ("NOVAFABRIC_HOME", _server_token),
    "link ticket": ("NOVAFABRIC_HOME", _link),
    "end sessions": ("NOVAFABRIC_HOME", _end_sessions),
    "daemon socket": ("NOVAFABRIC_HOME", _daemon),
    "signing key": ("NOVAFABRIC_HOME", _signing_key),
    "legal hold": ("NOVAFABRIC_HOME", _hold),
    "private database": ("NOVAFABRIC_HOME", _private_database),
    "import receipt": ("NOVAFABRIC_HOME", _import),
    "erasure receipts": ("NOVAFABRIC_HOME", _retention),
}


@pytest.mark.parametrize("name", sorted(WRITERS))
def test_a_writer_is_refused(name: str, capsule: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    variable, write = WRITERS[name]
    monkeypatch.setenv(variable, str(capsule / "below"))
    before = tree(capsule)

    with pytest.raises(SealedCapsuleError, match="Nothing was written"):
        write()

    assert tree(capsule) == before and verifies(capsule)


def test_a_rebuild_into_a_sealed_capsule_is_refused(capsule: Path) -> None:
    from novafabric.evidence_fabric.rebuild import rebuild_from_events

    before = tree(capsule)

    with pytest.raises(SealedCapsuleError, match="Nothing was written"):
        rebuild_from_events([b'{"run_id": "r"}'], capsule / "below")

    assert tree(capsule) == before and verifies(capsule)


def test_an_orphan_spool_entry_is_never_a_sealed_capsule(capsule: Path) -> None:
    # The spool layout, <spool>/<run id>/capsule.json, is that of a capsule store.
    from novafabric.capsule.orphan import OrphanManager

    before = tree(capsule)

    with pytest.raises(SealedCapsuleError, match="Nothing was written"):
        OrphanManager(capsule.parent).replace_with_real_parent({"run_id": RUN})

    assert tree(capsule) == before and verifies(capsule)


def test_capture_goes_on_without_its_spool(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SPOOL_DIR", str(capsule / "below"))
    before = tree(capsule)

    with caplog.at_level(logging.WARNING):
        result = CliRunner().invoke(
            app, ["capture", "--emit-spool", "--", sys.executable, "-c", "pass"]
        )

    assert result.exit_code == 0, result.output
    assert "Nothing was written" in caplog.text
    assert tree(capsule) == before


def test_log_ingest_stores_nothing_and_says_so(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from novafabric.otel.logs_ingest import default_log_store_dir, ingest_otlp_logs

    monkeypatch.setenv("NOVAFABRIC_OTLP_LOG_DIR", str(capsule / "below"))
    record = {
        "attributes": {"novafabric.run_id": "r"},
        "resource": {},
        "body": "x",
        "time_unix_nano": 1,
        "observed_time_unix_nano": 1,
        "severity_number": 9,
        "severity_text": "INFO",
        "trace_id": None,
        "span_id": None,
        "event_name": None,
    }
    before = tree(capsule)

    with caplog.at_level(logging.WARNING):
        result = ingest_otlp_logs([record], default_log_store_dir())

    assert (result.records_stored, result.rejected) == (0, 1)
    assert "Nothing was written" in caplog.text
    assert tree(capsule) == before


def test_the_dashboard_cart_export_answers_409(
    capsule: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.capture.orchestrator import CaptureOrchestrator
    from novafabric.serve.app import create_app

    runs = capsule.parent / "runs"
    run = CaptureOrchestrator(base_dir=runs).run(command=[sys.executable, "-c", "pass"])
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(capsule / "below"))
    token = "t" * 32
    headers = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {token}"}
    item = {"kind": "run", "ref": run.capsule_dir.name, "added_at": "2026-12-11T04:00:00Z"}
    before = tree(capsule)

    with TestClient(create_app(token=token, capsule_dir=runs)) as client:
        response = client.post(
            "/api/evidence/cart/export",
            json={"cart_id": "c", "items": [item], "confirmed": True},
            headers=headers,
        )

    assert response.status_code == 409, response.text
    assert "sealed capsule" in response.text and str(capsule) not in response.text
    assert tree(capsule) == before


def test_the_server_export_answers_409(capsule: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("fastapi")
    from novafabric.server.routes import evidence

    runs = capsule.parent / "runs"
    (runs / "r").mkdir(parents=True)
    (runs / "r" / "capsule.yaml").write_text("run_id: r\n")
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(capsule / "below"))
    before = tree(capsule)

    with pytest.raises(SealedCapsuleError):
        asyncio.run(evidence.export_evidence({"run_id": "r"}, capsule_dir=runs))

    assert tree(capsule) == before


def test_the_server_answers_409_for_a_sealed_directory() -> None:
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from novafabric.server.errors import register_handlers

    api = FastAPI()
    register_handlers(api)

    @api.get("/write")
    def write() -> None:
        raise SealedCapsuleError("/srv/capsule is sealed")

    response = TestClient(api).get("/write")

    assert response.status_code == 409
    assert "sealed capsule" in response.text and "/srv/capsule" not in response.text
