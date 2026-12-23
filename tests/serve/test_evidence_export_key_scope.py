"""Choosing the signing key of an Evidence Bundle export is ``admin``.

The route is ``operate`` (export with the server's default key); a
request-named ``key_path`` is key handling and needs ``admin`` as well.
"""
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "server-token-for-tests"


def test_an_operate_token_cannot_name_the_signing_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / "keys").mkdir(parents=True)
    key = home / "keys" / "chosen.pem"
    key.write_text("not a real key")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dash.jsonl"))
    (tmp_path / "runs").mkdir()
    client = TestClient(
        create_app(token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db"),
        base_url="http://127.0.0.1:4321",
    )
    admin = {"authorization": f"Bearer {TOKEN}"}
    minted = client.post(
        "/api/admin/tokens",
        headers=admin,
        json={"label": "op", "scope": "operate", "confirmed": True},
    )
    assert minted.status_code == 200, minted.text
    operate = {"authorization": f"Bearer {minted.json()['token']}"}

    def export(headers: dict[str, str], **extra: str) -> int:
        return client.post(
            "/api/evidence/no-such-run", headers=headers, json={"confirmed": True, **extra}
        ).status_code

    assert export(operate, key_path=str(key)) == 403
    # Without a chosen key the operate token gets past authorization.
    assert export(operate) != 403
    # admin may choose; the request then fails later, on the run that does not exist.
    assert export(admin, key_path=str(key)) != 403
