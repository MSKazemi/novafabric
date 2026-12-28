"""Verify and replay-workspace answers carry no server path and no library error text."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from compliance.export.test_seal_invalid_is_refused import _sealed_capsule  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.evidence.bundle_verify import BundleSignatureReport  # noqa: E402
from novafabric.serve import app as app_module  # noqa: E402
from novafabric.serve import evidence_verify, token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.routers import replay_workspace  # noqa: E402

ADMIN = "server-token-0123456789abcdef"
READER = "issued-read-token-abcdefghijklmnop"
SECRET = "/srv/secret/store"


def _headers(token: str) -> dict[str, str]:
    return {"host": "127.0.0.1:4321", "authorization": f"Bearer {token}"}


@pytest.fixture()
def stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, Path]]:
    """A server whose configured CA bundle cannot be read, and one sealed capsule."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova"))
    store = tmp_path / "srv" / "runs"
    store.mkdir(parents=True)
    _sealed_capsule(store, "cap")
    work = store / "_seal-cap"
    (store / "cap" / ".seal" / "log-entry.json").write_text("{}")  # log integrity fails
    ca = tmp_path / "srv" / "ca.pem"
    ca.write_bytes((work / "seal.crt").read_bytes())
    ca.chmod(0)
    config = tmp_path / "novaseal.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "profile": "local",
                "key_path": str(work / "seal.key"),
                "cert_path": str(work / "seal.crt"),
                "merkle_db": str(work / "merkle.db"),
                "ca_bundle": str(ca),
            }
        )
    )
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(config))
    app = create_app(token=ADMIN, capsule_dir=store, db_path=tmp_path / "registry.db")
    token_store.issue("reader", READER, "read")
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client, tmp_path / "srv"


def test_run_verify_gives_a_reader_no_server_path(stack: tuple[TestClient, Path]) -> None:
    client, srv = stack
    resp = client.post("/api/runs/cap/verify", headers=_headers(READER))

    assert resp.status_code == 200, resp.text
    assert "cannot read CA bundle" in resp.json()["ca_chain_reason"]
    assert str(srv) not in resp.text


def test_run_verify_hides_the_tsa_chain_reason_path(
    stack: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, srv = stack
    real = app_module._per_check_fields
    reason = f"cannot read TSA CA bundle: [Errno 13] Permission denied: '{srv}/tsa.pem'"
    monkeypatch.setattr(
        app_module, "_per_check_fields", lambda report: {**real(report), "tsa_chain_reason": reason}
    )

    resp = client.post("/api/runs/cap/verify", headers=_headers(READER))

    assert resp.status_code == 200, resp.text
    assert "cannot read TSA CA bundle" in resp.json()["tsa_chain_reason"]
    assert str(srv) not in resp.text


def test_seed_omissions_are_logged(caplog: pytest.LogCaptureFixture) -> None:
    app_module._log_seed_omissions({"errors": []})
    assert not caplog.records
    app_module._log_seed_omissions({"errors": ["run-1: model-calls.jsonl is over the limit"]})
    assert "incomplete" in caplog.text and "run-1" in caplog.text


def test_bundle_verify_gives_a_reader_no_server_path(
    stack: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, srv = stack
    check = SimpleNamespace(
        outcome=SimpleNamespace(problems=lambda: [], signatures=BundleSignatureReport()),
        timestamp_errors=[],
        run_ids=["cap"],
        run_id="cap",
        ok=True,
        timestamp_ok=None,
        tsa_chain_ok=None,
        fields=lambda: {"seal_notes": [], "unsigned_members": []},
    )
    monkeypatch.setattr(evidence_verify, "verify_bundle_file", lambda *a, **k: check)
    (srv / "runs" / "cap" / ".seal" / "manifest.dsse").unlink()  # "Missing <path>"

    resp = client.post("/api/evidence/b1/verify", headers=_headers(READER))

    assert resp.status_code == 200, resp.text
    assert resp.json()["log_integrity_ok"] is False, resp.text
    assert any("manifest.dsse" in e for e in resp.json()["errors"])
    assert str(srv) not in resp.text


def _boom(*_args: Any, **_kwargs: Any) -> Any:
    raise OSError(13, "Permission denied", SECRET)


@pytest.mark.parametrize(
    ("patched", "call"),
    [
        ("_read_bounded", lambda p: replay_workspace._calls(p)[3]),
        ("_candidate_dirs", lambda p: replay_workspace.recorded_replays("r", [p]).error),
        ("_read_member", lambda p: replay_workspace._current(p)[1]),
        ("_read_member", lambda p: replay_workspace._recorded(p)[2]),
    ],
)
def test_replay_workspace_errors_carry_no_library_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    patched: str,
    call: Any,
) -> None:
    (tmp_path / "capsule.yaml").write_text("run_id: r\n")
    monkeypatch.setattr(replay_workspace, patched, _boom)

    with caplog.at_level(logging.ERROR, logger="novafabric.serve.safe_errors"):
        text = call(tmp_path)

    assert "error ref" in text
    assert SECRET not in text and "Permission denied" not in text
    assert SECRET in caplog.text
