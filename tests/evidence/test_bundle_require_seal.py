"""``--require-seal``: an export that refuses a capsule that carries no ``.seal`` at all.

By default an unsealed capsule exports. An operator who treats a capsule without a seal as
unacceptable asks for ``require_seal`` and gets a refusal (CLI exit 2, HTTP 409) before anything
is written. A seal that was deleted from a run the NovaSeal log records is refused with or
without the flag, as ``nova verify`` calls it tampering. Requiring a seal does not make
``nova verify`` check the seal in a bundle.
"""

from __future__ import annotations

import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from _help_assert import assert_flag_in_help, strip_ansi
from typer.testing import CliRunner

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app as cli
from novafabric.compliance.export._seal_guard import (
    CapsuleSealInvalidError,
    CapsuleSealRequiredError,
)
from novafabric.evidence.bundle import CapsuleSetBundleBuilder, EvidenceBundleBuilder
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.trust.novaseal.capsule_verify import capsule_seal_status

runner = CliRunner()
TOKEN = "server-token-require-seal-0123456789"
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


def _sealed(home: Path, runs: Path) -> Path:
    if not (home / "novaseal.yaml").exists():
        result = runner.invoke(cli, ["seal", "init", "--home", str(home)])
        assert result.exit_code == 0, result.output
    capsule = _capture(runs)
    assert capsule_seal_status(capsule) == "valid"
    return capsule


def _remove_seal(capsule: Path) -> None:
    seal = capsule / ".seal"
    if seal.is_dir():
        shutil.rmtree(seal)
    elif seal.exists():
        seal.unlink()


def _unsealed(runs: Path) -> Path:
    """A capsule that was never sealed, also after the test has created a signing profile."""
    config = Path.home() / ".novafabric" / "novaseal.yaml"
    aside = config.with_suffix(".aside")
    if config.exists():
        config.rename(aside)
    try:
        capsule = _capture(runs)
    finally:
        if aside.exists():
            aside.rename(config)
    _remove_seal(capsule)
    assert capsule_seal_status(capsule) == "absent"
    return capsule


def _seal_removed(home: Path, runs: Path) -> Path:
    capsule = _sealed(home, runs)
    _remove_seal(capsule)
    assert capsule_seal_status(capsule) == "absent"
    return capsule


def _signer(tmp_path: Path) -> LocalSigner:
    priv, _ = generate_keypair(tmp_path / "bundle-keys")
    return LocalSigner(priv)


def _bundles(home: Path) -> list[Path]:
    return [p for d in (home / "evidence", home.parent / "evidence") for p in d.rglob("*.zip*")]


# -- the builders ------------------------------------------------------------------


def test_the_refusal_is_a_seal_invalid_error_so_every_route_already_maps_it() -> None:
    assert issubclass(CapsuleSealRequiredError, CapsuleSealInvalidError)


@pytest.mark.parametrize("how", ["never-sealed", "seal-deleted"])
def test_a_required_seal_refuses_a_capsule_with_none_and_writes_nothing(
    home: Path, runs: Path, tmp_path: Path, how: str
) -> None:
    capsule = _unsealed(runs) if how == "never-sealed" else _seal_removed(home, runs)
    out = tmp_path / "bundle.zip"
    with pytest.raises(CapsuleSealInvalidError) as caught:
        EvidenceBundleBuilder(capsule, _signer(tmp_path), out, require_seal=True).build()
    assert caught.value.capsule_dir == capsule
    if how == "never-sealed":
        assert isinstance(caught.value, CapsuleSealRequiredError)
        assert "no .seal" in str(caught.value)
    else:  # tampering is the stronger reason, and it does not depend on the flag
        assert caught.value.reason == "seal_removed"
    assert not out.exists()


def test_a_required_seal_still_exports_a_validly_sealed_capsule(
    home: Path, runs: Path, tmp_path: Path
) -> None:
    out = tmp_path / "ok.zip"
    EvidenceBundleBuilder(_sealed(home, runs), _signer(tmp_path), out, require_seal=True).build()
    assert out.is_file()


def test_a_required_seal_does_not_excuse_a_broken_seal(home: Path, runs: Path, tmp_path: Path) -> None:
    capsule = _sealed(home, runs)
    with (capsule / "replay.yaml").open("a") as fh:
        fh.write("# edited after sealing\n")
    out = tmp_path / "bad.zip"
    with pytest.raises(CapsuleSealInvalidError) as caught:
        EvidenceBundleBuilder(capsule, _signer(tmp_path), out, require_seal=True).build()
    assert not isinstance(caught.value, CapsuleSealRequiredError), "a broken seal keeps its own reason"
    assert not out.exists()


def test_the_default_is_unchanged_an_unsealed_capsule_still_exports(
    home: Path, runs: Path, tmp_path: Path
) -> None:
    out = tmp_path / "never.zip"
    EvidenceBundleBuilder(_unsealed(runs), _signer(tmp_path), out).build()
    assert out.is_file()


def test_a_removed_seal_is_refused_without_the_flag_where_the_log_records_the_run(
    home: Path, runs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _seal_removed(home, runs)
    out = tmp_path / "deleted.zip"
    with pytest.raises(CapsuleSealInvalidError) as caught:
        EvidenceBundleBuilder(capsule, _signer(tmp_path), out).build()
    assert caught.value.reason == "seal_removed"
    assert not out.exists()

    # A host without that log cannot tell, and exports it as unsealed.
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(tmp_path / "no-such-log.db"))
    EvidenceBundleBuilder(capsule, _signer(tmp_path), out).build()
    assert out.is_file()


def test_a_set_with_one_unsealed_capsule_is_refused_whole(home: Path, runs: Path, tmp_path: Path) -> None:
    good, bare = _sealed(home, runs), _unsealed(runs)
    out = tmp_path / "set.zip"
    with pytest.raises(CapsuleSealRequiredError) as caught:
        CapsuleSetBundleBuilder([good, bare], _signer(tmp_path), out, require_seal=True).build()
    assert caught.value.capsule_dir.name == bare.name
    assert not out.exists()

    ok = tmp_path / "set-default.zip"
    CapsuleSetBundleBuilder([good, bare], _signer(tmp_path), ok).build()
    assert ok.is_file()


def test_a_seal_removed_between_the_check_and_the_copy_is_refused(
    home: Path, runs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _sealed(home, runs)
    builder = EvidenceBundleBuilder(capsule, _signer(tmp_path), tmp_path / "race.zip", require_seal=True)
    original = builder._validate_capsule

    def validate_then_remove(capsule_dir: Path | None = None) -> None:
        original(capsule_dir)
        _remove_seal(capsule)

    monkeypatch.setattr(builder, "_validate_capsule", validate_then_remove)
    with pytest.raises(CapsuleSealInvalidError) as caught:
        builder.build()
    assert caught.value.reason == "seal_removed"
    assert not (tmp_path / "race.zip").exists()


def test_a_seal_removed_between_the_check_and_the_copy_is_refused_in_a_set(
    home: Path, runs: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = _sealed(home, runs), _sealed(home, runs)
    out = tmp_path / "set-race.zip"
    builder = CapsuleSetBundleBuilder([first, second], _signer(tmp_path), out, require_seal=True)
    original = builder._validate_capsule

    def validate_then_remove(capsule_dir: Path | None = None) -> None:
        original(capsule_dir)
        assert capsule_dir is not None
        _remove_seal(capsule_dir)

    monkeypatch.setattr(builder, "_validate_capsule", validate_then_remove)
    with pytest.raises(CapsuleSealInvalidError) as caught:
        builder.build()
    assert caught.value.reason == "seal_removed"
    assert caught.value.capsule_dir in (first, second)
    assert not out.exists()


# -- every surface -----------------------------------------------------------------


def test_cli_flag_exits_2_and_writes_no_file_and_default_exports(
    home: Path, runs: Path, tmp_path: Path
) -> None:
    capsule = _unsealed(runs)
    key, _ = generate_keypair(tmp_path / "cli-keys")
    out = tmp_path / "cli.zip"
    args = ["export-evidence", str(capsule), "--key", str(key), "--output", str(out)]

    refused = runner.invoke(cli, [*args, "--require-seal"])
    assert refused.exit_code == 2, refused.output
    assert not out.exists()
    assert "no .seal" in " ".join(strip_ansi(refused.output).split())

    assert runner.invoke(cli, args).exit_code == 0
    assert out.is_file()


def test_cli_help_names_the_flag_and_what_it_does_not_do() -> None:
    result = runner.invoke(cli, ["export-evidence", "--help"], env={"COLUMNS": "200"})
    assert result.exit_code == 0
    assert_flag_in_help(result, "--require-seal")
    flat = " ".join(strip_ansi(result.output).split())
    assert "does not make `nova verify`" in flat or "does not make nova verify" in flat


def test_dashboard_export_answers_409_only_when_asked(home: Path, runs: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    capsule = _unsealed(runs)
    app = create_app(token=TOKEN, capsule_dir=runs, static_mounted_by_caller=True)
    with TestClient(app) as client:
        url = f"/api/evidence/{capsule.name}"
        refused = client.post(url, json={"confirmed": True, "require_seal": True}, headers=HEADERS)
        assert refused.status_code == 409, refused.text
        assert "no .seal" in refused.json()["detail"]
        assert str(runs) not in refused.text
        assert not _bundles(home)

        allowed = client.post(url, json={"confirmed": True}, headers=HEADERS)
        assert allowed.status_code == 200, allowed.text


def test_cart_export_answers_409_only_when_asked(home: Path, runs: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    good, bare = _sealed(home, runs), _unsealed(runs)
    app = create_app(token=TOKEN, capsule_dir=runs, static_mounted_by_caller=True)
    items = [
        {"kind": "capsule", "ref": c.name, "added_at": "2026-12-17T00:00:00Z"} for c in (good, bare)
    ]
    with TestClient(app) as client:
        body = {"confirmed": True, "items": items}
        refused = client.post(
            "/api/evidence/cart/export", json={**body, "require_seal": True}, headers=HEADERS
        )
        assert refused.status_code == 409, refused.text
        assert bare.name in refused.json()["detail"] and "no .seal" in refused.json()["detail"]
        assert str(runs) not in refused.text
        assert not _bundles(home)

        allowed = client.post("/api/evidence/cart/export", json=body, headers=HEADERS)
        assert allowed.status_code == 200, allowed.text


def test_server_export_answers_409_only_when_asked_and_400_for_a_non_boolean(
    home: Path, runs: Path, tmp_path: Path
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.server import deps
    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig

    capsule = _unsealed(runs)
    app = create_app(ServerConfig(db_path=str(tmp_path / "s.db"), insecure_no_auth=True))
    app.dependency_overrides[deps.get_capsule_dir] = lambda: runs
    client = TestClient(app, raise_server_exceptions=False)

    refused = client.post("/v0/evidence", json={"run_id": capsule.name, "require_seal": True})
    assert refused.status_code == 409, refused.text
    assert "no .seal" in refused.text and capsule.name in refused.text
    assert str(runs) not in refused.text

    # "false" is a string: coercing it would have turned it into True, so it is refused outright.
    bad = client.post("/v0/evidence", json={"run_id": capsule.name, "require_seal": "false"})
    assert bad.status_code == 400, bad.text

    allowed = client.post("/v0/evidence", json={"run_id": capsule.name})
    assert allowed.status_code in (200, 202), allowed.text


def test_the_server_request_model_and_the_checked_in_spec_list_the_flag() -> None:
    pytest.importorskip("fastapi")
    import yaml

    from novafabric.server.schemas import EvidenceExportRequest

    assert EvidenceExportRequest.model_fields["require_seal"].default is False
    spec = yaml.safe_load((Path(__file__).resolve().parents[2] / "api" / "openapi.yaml").read_text())
    body = spec["paths"]["/v0/evidence"]["post"]["requestBody"]["content"]["application/json"]["schema"]
    props = body["properties"]
    assert props["require_seal"]["type"] == "boolean"
    assert props["require_seal"]["default"] is False
