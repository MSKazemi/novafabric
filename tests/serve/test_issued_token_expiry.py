"""An issued token can carry a lifetime: after it, the store no longer knows it.

The topology viewer on another origin is meant to hold a short-lived, read-only credential
instead of the server token. The store's part of that is a token that stops working on its
own. A record with no ``expires_at`` (every record written before this) never expires.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.authz import resolve_scope  # noqa: E402

SERVER_TOKEN = "server-token-0123456789abcdef"
HOST = {"host": "127.0.0.1:4321"}
SECRET = "short-lived-read-token-abcdefghijklmnop"
START = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    h = tmp_path / "home"
    (h / ".novafabric").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: h))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(h / ".novafabric"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(h / ".novafabric" / "audit.jsonl"))
    yield h


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> dict[str, datetime]:
    now = {"at": START}
    monkeypatch.setattr(token_store, "_now", lambda: now["at"])
    return now


def test_a_token_with_a_lifetime_is_known_until_it_ends(
    home: Path, clock: dict[str, datetime]
) -> None:
    record = token_store.issue("topology", SECRET, "read", ttl_s=600)

    assert record["expires_at"] == (START + timedelta(seconds=600)).isoformat()
    assert token_store.find_active(SECRET) is not None
    assert token_store.is_active_digest(token_store.digest(SECRET))

    clock["at"] = START + timedelta(seconds=599)
    assert token_store.find_active(SECRET) is not None

    clock["at"] = START + timedelta(seconds=600)
    assert token_store.find_active(SECRET) is None
    assert not token_store.is_active_digest(token_store.digest(SECRET))


def test_a_token_without_a_lifetime_never_expires(home: Path, clock: dict[str, datetime]) -> None:
    record = token_store.issue("ci", SECRET, "read")

    assert "expires_at" not in record
    clock["at"] = START + timedelta(days=3650)
    assert token_store.find_active(SECRET) is not None


@pytest.mark.parametrize("ttl", [0, -1, float("nan"), float("inf"), True])
def test_a_lifetime_must_be_a_positive_finite_number(home: Path, ttl: float) -> None:
    with pytest.raises(ValueError, match="ttl_s"):
        token_store.issue("x", SECRET, "read", ttl_s=ttl)
    assert token_store.load() == []


def test_a_record_whose_end_cannot_be_read_is_not_active(
    home: Path, clock: dict[str, datetime]
) -> None:
    """A damaged ``expires_at`` fails closed: the token is refused, not kept for ever."""
    token_store.issue("x", SECRET, "read", ttl_s=600)
    path = token_store.tokens_path()
    records = [json.loads(line) for line in path.read_text().splitlines()]
    records[0]["expires_at"] = "tomorrow-ish"
    path.write_text("".join(json.dumps(r) + "\n" for r in records))

    assert token_store.find_active(SECRET) is None


def test_the_listing_says_when_a_token_ends(home: Path, clock: dict[str, datetime]) -> None:
    token_store.issue("topology", SECRET, "read", ttl_s=600)
    app = create_app(token=SERVER_TOKEN, capsule_dir=home / "runs", static_mounted_by_caller=True)
    (home / "runs").mkdir()
    with TestClient(app) as client:
        resp = client.get(
            "/api/admin/tokens", headers={**HOST, "Authorization": f"Bearer {SERVER_TOKEN}"}
        )
    assert resp.status_code == 200, resp.text
    row = next(t for t in resp.json()["tokens"] if t["label"] == "topology")
    assert row["expires_at"] == (START + timedelta(seconds=600)).isoformat()


def test_a_short_lived_read_token_reads_is_refused_a_write_then_everything(
    home: Path, clock: dict[str, datetime]
) -> None:
    (home / "runs").mkdir()
    token_store.issue("topology", SECRET, "read", ttl_s=600)
    app = create_app(token=SERVER_TOKEN, capsule_dir=home / "runs", static_mounted_by_caller=True)
    headers = {**HOST, "Authorization": f"Bearer {SECRET}"}
    with TestClient(app) as client:
        assert resolve_scope(SECRET, server_token=SERVER_TOKEN) is not None
        assert client.get("/api/runs", headers=headers).status_code == 200
        # A write is refused for its scope, not for being unknown.
        assert client.post("/api/admin/tokens", headers=headers, json={"label": "x"}).status_code == 403

        clock["at"] = START + timedelta(seconds=601)
        assert resolve_scope(SECRET, server_token=SERVER_TOKEN) is None
        assert client.get("/api/runs", headers=headers).status_code == 401
        assert client.post("/api/admin/tokens", headers=headers, json={"label": "x"}).status_code == 401
        # The server token is unaffected by any of this.
        server = {**HOST, "Authorization": f"Bearer {SERVER_TOKEN}"}
        assert client.get("/api/runs", headers=server).status_code == 200
    assert resolve_scope(SECRET, server_token=SERVER_TOKEN) is None

