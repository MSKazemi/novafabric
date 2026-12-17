"""No Evidence Bundle is built from a capsule whose seal fails verification.

``nova verify`` on a bundle checks the bundle's own signatures, not the ``.seal``
inside each capsule copy, so a bundle built from a capsule edited after sealing
read as PASSED. Every export path now refuses it, as the compliance exporters
already do. An unsealed capsule, and a validly sealed one, export as before.
"""

from __future__ import annotations

import os
import shutil
import sys
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app as cli
from novafabric.compliance.export._seal_guard import CapsuleSealInvalidError
from novafabric.evidence.bundle import (
    CapsuleSetBundleBuilder,
    CapsuleValidationError,
    EvidenceBundleBuilder,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.trust.novaseal.capsule_verify import capsule_seal_status

runner = CliRunner()
TOKEN = "server-token-broken-seal-0123456789"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "home"
    nova = root / ".novafabric"
    nova.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: root))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(nova))
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(root / "evidence"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(root / "dash-audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(root / "chained-audit.jsonl"))
    for name in ("NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH"):
        monkeypatch.delenv(name, raising=False)
    yield nova


@pytest.fixture
def runs(tmp_path: Path) -> Path:
    base = tmp_path / "runs"
    base.mkdir()
    return base


def _capture(runs: Path) -> Path:
    return CaptureOrchestrator(base_dir=runs).run(command=[sys.executable, "-c", "pass"]).capsule_dir


def _seal_init(home: Path) -> None:
    result = runner.invoke(cli, ["seal", "init", "--home", str(home)])
    assert result.exit_code == 0, result.output


def _sealed(home: Path, runs: Path) -> Path:
    if not (home / "novaseal.yaml").exists():
        _seal_init(home)
    capsule = _capture(runs)
    assert capsule_seal_status(capsule) == "valid"
    return capsule


def _edit_record(capsule: Path) -> None:
    record = capsule / "replay.yaml"
    assert record.is_file()  # a file the seal digests, not a new one
    with record.open("a") as fh:
        fh.write("# edited after sealing\n")


def _corrupt_envelope(capsule: Path) -> None:
    (capsule / ".seal" / "manifest.dsse").write_bytes(b"{ not a dsse envelope")


def _seal_is_a_file(capsule: Path) -> None:
    for child in (capsule / ".seal").iterdir():
        child.unlink()
    (capsule / ".seal").rmdir()
    (capsule / ".seal").write_text("not a directory")


BREAK: list[Callable[[Path], None]] = [_edit_record, _corrupt_envelope, _seal_is_a_file]


def _signer(tmp_path: Path) -> LocalSigner:
    priv, _ = generate_keypair(tmp_path / "bundle-keys")
    return LocalSigner(priv)


def _bundles(home: Path) -> list[Path]:
    """Every bundle any route could have written: both evidence directories."""
    return [p for d in (home / "evidence", home.parent / "evidence") for p in d.rglob("*.zip*")]


# -- the builders -------------------------------------------------------------


@pytest.mark.parametrize("damage", BREAK)
def test_a_broken_seal_is_refused_and_nothing_is_written(
    home: Path, runs: Path, tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    capsule = _sealed(home, runs)
    damage(capsule)
    out = tmp_path / "bundle.zip"
    with pytest.raises(CapsuleSealInvalidError):
        EvidenceBundleBuilder(capsule, _signer(tmp_path), out).build()
    assert not out.exists()


def test_one_broken_seal_refuses_the_whole_set(home: Path, runs: Path, tmp_path: Path) -> None:
    good, bad = _sealed(home, runs), _sealed(home, runs)
    _edit_record(bad)
    out = tmp_path / "set.zip"
    with pytest.raises(CapsuleSealInvalidError) as caught:
        CapsuleSetBundleBuilder([good, bad], _signer(tmp_path), out).build()
    assert caught.value.capsule_dir.name == bad.name
    assert not out.exists()


def test_an_edit_between_the_check_and_the_copy_is_refused(
    home: Path, runs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What goes into the bundle is what gets checked, not only what was there first."""
    capsule = _sealed(home, runs)
    monkeypatch.setattr(
        EvidenceBundleBuilder, "_run_policy_gate", lambda self, *a: _edit_record(capsule)
    )
    out = tmp_path / "raced.zip"
    with pytest.raises(CapsuleSealInvalidError) as caught:
        EvidenceBundleBuilder(capsule, _signer(tmp_path), out).build()
    assert caught.value.capsule_dir.name == capsule.name
    assert not out.exists()


def test_a_seal_removed_between_the_check_and_the_copy_is_refused(
    home: Path, runs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _sealed(home, runs)
    monkeypatch.setattr(
        EvidenceBundleBuilder,
        "_run_policy_gate",
        lambda self, *a: shutil.rmtree(capsule / ".seal"),
    )
    out = tmp_path / "unsealed-in-flight.zip"
    with pytest.raises(CapsuleSealInvalidError):
        EvidenceBundleBuilder(capsule, _signer(tmp_path), out).build()
    assert not out.exists()


def test_everything_signed_is_read_from_the_checked_copy(
    home: Path, runs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A change to the source after the copy was checked does not reach the bundle."""
    capsule = _sealed(home, runs)
    original = EvidenceBundleBuilder._stage_lineage_subgraph

    def edit_source_then_stage(self: EvidenceBundleBuilder, *args: object) -> None:
        with (capsule / "lineage.jsonl").open("a") as fh:
            fh.write('{"added": "after the copy"}\n')
        original(self, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(EvidenceBundleBuilder, "_stage_lineage_subgraph", edit_source_then_stage)
    out = tmp_path / "copy.zip"
    EvidenceBundleBuilder(capsule, _signer(tmp_path), out).build()
    with zipfile.ZipFile(out) as zf:
        assert zf.read("lineage-subgraph/edges.jsonl") == zf.read("run-capsule/lineage.jsonl")


@pytest.mark.parametrize("name", ["lineage.jsonl", "energy-receipts.jsonl", "extra.pipe"])
def test_a_special_file_is_still_refused_in_an_unsealed_capsule(
    home: Path, runs: Path, tmp_path: Path, name: str
) -> None:
    """The copy skips special files, so it must not be what decides they are fine."""
    capsule = _capture(runs)
    (capsule / name).unlink(missing_ok=True)
    os.mkfifo(capsule / name)
    out = tmp_path / "fifo.zip"
    with pytest.raises(CapsuleValidationError, match="not a regular file"):
        EvidenceBundleBuilder(capsule, _signer(tmp_path), out).build()
    assert not out.exists()


def test_unsealed_and_validly_sealed_capsules_still_export(
    home: Path, runs: Path, tmp_path: Path
) -> None:
    unsealed = _capture(runs)
    assert capsule_seal_status(unsealed) == "absent"
    sealed = _sealed(home, runs)
    for name, capsule in (("unsealed", unsealed), ("sealed", sealed)):
        out = tmp_path / f"{name}.zip"
        EvidenceBundleBuilder(capsule, _signer(tmp_path), out).build()
        verdict = runner.invoke(cli, ["verify", str(out)])
        assert verdict.exit_code == 0, verdict.output


# -- every surface that builds a bundle ---------------------------------------


def test_cli_exits_2_and_writes_no_file(home: Path, runs: Path, tmp_path: Path) -> None:
    capsule = _sealed(home, runs)
    _edit_record(capsule)
    key, _ = generate_keypair(tmp_path / "cli-keys")
    out = tmp_path / "cli.zip"
    result = runner.invoke(
        cli, ["export-evidence", str(capsule), "--key", str(key), "--output", str(out)]
    )
    assert result.exit_code == 2, result.output
    assert not out.exists()
    assert "seal" in result.output


def test_dashboard_export_answers_409(home: Path, runs: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    capsule = _sealed(home, runs)
    _edit_record(capsule)
    app = create_app(token=TOKEN, capsule_dir=runs, static_mounted_by_caller=True)
    with TestClient(app) as client:
        reply = client.post(f"/api/evidence/{capsule.name}", json={"confirmed": True}, headers=HEADERS)
    assert reply.status_code == 409, reply.text
    assert "seal" in reply.json()["detail"]
    assert str(runs) not in reply.text  # the capsule is named, never its server path
    assert not _bundles(home)


def test_cart_export_answers_409(home: Path, runs: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    good, bad = _sealed(home, runs), _sealed(home, runs)
    _edit_record(bad)
    app = create_app(token=TOKEN, capsule_dir=runs, static_mounted_by_caller=True)
    with TestClient(app) as client:
        items = [
            {"kind": "capsule", "ref": c.name, "added_at": "2026-12-17T00:00:00Z"}
            for c in (good, bad)
        ]
        body = {"confirmed": True, "items": items}
        reply = client.post("/api/evidence/cart/export", json=body, headers=HEADERS)
    assert reply.status_code == 409, reply.text
    detail = reply.json()["detail"]  # this route also answers 409 for unresolved items
    assert "seal verification failed" in detail and bad.name in detail, detail
    assert str(runs) not in reply.text
    assert not _bundles(home)


def test_server_export_answers_409(home: Path, runs: Path, tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.server import deps
    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig

    capsule = _sealed(home, runs)
    _edit_record(capsule)
    app = create_app(ServerConfig(db_path=str(tmp_path / "s.db"), insecure_no_auth=True))
    app.dependency_overrides[deps.get_capsule_dir] = lambda: runs
    client = TestClient(app, raise_server_exceptions=False)
    reply = client.post("/v0/evidence", json={"run_id": capsule.name})
    assert reply.status_code == 409, reply.text
    assert "seal verification failed" in reply.text and capsule.name in reply.text
    assert str(runs) not in reply.text
    assert not _bundles(home)
