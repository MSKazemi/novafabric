"""A legal hold placed or released through ``nova serve`` names the credential.

The hash-chained audit entry for ``hold.create`` and ``hold.release`` used to
carry the fixed actor ``serve-api`` whatever credential made the call. With
issued tokens (ADR-0252) several credentials can place holds, and an ``admin``
one can release them, after which a delete destroys the evidence. The entry now
carries ``serve-api:<fingerprint>``, the same non-secret fingerprint the
dashboard audit records for every other mutation, and never the token itself.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.auth import token_fingerprint  # noqa: E402

SERVER_TOKEN = "server-token-0123456789abcdef"
HEADERS = {"host": "127.0.0.1:4321"}


@pytest.fixture
def chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "chain" / "audit.jsonl"
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(path))
    return path


@pytest.fixture
def client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chain: Path
) -> Iterator[TestClient]:
    home = tmp_path / "home" / ".novafabric"
    home.mkdir(parents=True)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "dashboard-audit.jsonl"))
    capsules = tmp_path / "runs"
    capsules.mkdir()
    app = create_app(token=SERVER_TOKEN, capsule_dir=capsules, static_mounted_by_caller=True)
    with TestClient(app) as c:
        yield c


def _bearer(token: str) -> dict[str, str]:
    return {**HEADERS, "Authorization": f"Bearer {token}"}


def _mint(scope: str) -> str:
    secret = f"issued-{scope}-token-abcdefghijklmnop"
    token_store.issue(f"test-{scope}", secret, scope)
    return secret


def _entries(chain: Path, event_type: str) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in chain.read_text().splitlines() if line.strip()]
    return [r for r in rows if r["event_type"] == event_type]


def _place(client: TestClient, token: str) -> str:
    r = client.post(
        "/api/holds", headers=_bearer(token), json={"registry": "reg1", "reason": "litigation"}
    )
    assert r.status_code == 200, r.text
    return str(r.json()["hold_id"])


def test_hold_create_names_the_issued_credential(client: TestClient, chain: Path) -> None:
    operate = _mint("operate")
    hold_id = _place(client, operate)

    [entry] = _entries(chain, "hold.create")
    assert entry["details"]["hold_id"] == hold_id
    assert entry["actor"] == f"serve-api:{token_store.fingerprint(operate)[:8]}"
    assert operate not in chain.read_text(), "the token itself is never written"


def test_hold_release_names_the_admin_credential_not_the_placer(
    client: TestClient, chain: Path
) -> None:
    operate = _mint("operate")
    admin = _mint("admin")
    hold_id = _place(client, operate)

    r = client.post(f"/api/holds/{hold_id}/release", headers=_bearer(admin))
    assert r.status_code == 200, r.text

    [created] = _entries(chain, "hold.create")
    [released] = _entries(chain, "hold.release")
    assert released["details"]["hold_id"] == hold_id
    assert released["actor"] == f"serve-api:{token_store.fingerprint(admin)[:8]}"
    # Two credentials, two actors: the chain tells who placed and who released.
    assert created["actor"] != released["actor"]
    assert admin not in chain.read_text()


def test_server_token_changes_name_its_fingerprint(client: TestClient, chain: Path) -> None:
    hold_id = _place(client, SERVER_TOKEN)
    r = client.post(f"/api/holds/{hold_id}/release", headers=_bearer(SERVER_TOKEN))
    assert r.status_code == 200, r.text

    expected = f"serve-api:{token_fingerprint(SERVER_TOKEN)}"
    assert [e["actor"] for e in _entries(chain, "hold.create")] == [expected]
    assert [e["actor"] for e in _entries(chain, "hold.release")] == [expected]
    assert SERVER_TOKEN not in chain.read_text()


def test_a_refused_release_writes_no_release_entry(client: TestClient, chain: Path) -> None:
    """An ``operate`` credential is refused (403) before the handler: no release is recorded."""
    operate = _mint("operate")
    hold_id = _place(client, operate)

    r = client.post(f"/api/holds/{hold_id}/release", headers=_bearer(operate))
    assert r.status_code == 403, r.text
    assert _entries(chain, "hold.release") == []
