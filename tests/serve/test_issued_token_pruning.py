"""An issued token that has ended is removed from the store, and no mint is ever lost.

The topology viewer on another origin mints a 15-minute token each time it needs one. The
store stopped *finding* an ended token but never removed it, so the file grew by one record
per mint for ever and every authenticated request read all of it. Issuing a token now
drops the records whose lifetime is over. The store is rewritten whole when that happens, so
issuing, revoking and pruning share one exclusive lock: a token issued while another process
revokes or prunes must still be in the file afterwards.
"""

from __future__ import annotations

import json
import stat
import threading
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

SERVER_TOKEN = "server-token-0123456789abcdef"
HOST = {"host": "127.0.0.1:4321"}
START = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
TTL = 900


def _secret(n: int) -> str:
    return f"viewer-token-{n:04d}-abcdefghijklmnopqrstuvwxyz"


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


def _labels() -> list[str]:
    return [str(r.get("label")) for r in token_store.load()]


def test_issuing_a_token_removes_the_ones_that_have_ended(
    home: Path, clock: dict[str, datetime]
) -> None:
    token_store.issue("topology-viewer", _secret(1), "read", ttl_s=TTL)
    clock["at"] = START + timedelta(seconds=TTL)  # the first one ends here

    token_store.issue("topology-viewer", _secret(2), "read", ttl_s=TTL)

    assert [r["fingerprint"] for r in token_store.load()] == [token_store.fingerprint(_secret(2))]
    assert token_store.find_active(_secret(1)) is None
    assert token_store.find_active(_secret(2)) is not None


def test_a_token_still_in_its_lifetime_is_kept(home: Path, clock: dict[str, datetime]) -> None:
    token_store.issue("topology-viewer", _secret(1), "read", ttl_s=TTL)
    clock["at"] = START + timedelta(seconds=TTL - 1)

    token_store.issue("topology-viewer", _secret(2), "read", ttl_s=TTL)

    assert len(token_store.load()) == 2
    assert token_store.find_active(_secret(1)) is not None


def test_a_token_with_no_end_is_never_removed_even_after_years(
    home: Path, clock: dict[str, datetime]
) -> None:
    token_store.issue("ci", _secret(1), "admin")
    token_store.issue("topology-viewer", _secret(2), "read", ttl_s=TTL)
    clock["at"] = START + timedelta(days=3650)

    token_store.issue("topology-viewer", _secret(3), "read", ttl_s=TTL)

    assert sorted(_labels()) == ["ci", "topology-viewer"]
    assert token_store.find_active(_secret(1)) is not None


def test_a_revoked_token_that_has_not_ended_stays_visible(
    home: Path, clock: dict[str, datetime]
) -> None:
    token_store.issue("topology-viewer", _secret(1), "read", ttl_s=TTL)
    assert token_store.revoke(token_store.fingerprint(_secret(1)))
    clock["at"] = START + timedelta(seconds=TTL // 2)

    token_store.issue("topology-viewer", _secret(2), "read", ttl_s=TTL)

    revoked = [r for r in token_store.load() if r.get("revoked")]
    assert [r["fingerprint"] for r in revoked] == [token_store.fingerprint(_secret(1))]


def test_a_record_whose_end_cannot_be_read_is_left_alone(
    home: Path, clock: dict[str, datetime]
) -> None:
    """Pruning removes what is provably over; a damaged record stays (it is already refused)."""
    token_store.issue("damaged", _secret(1), "read", ttl_s=TTL)
    path = token_store.tokens_path()
    records = [json.loads(line) for line in path.read_text().splitlines()]
    records[0]["expires_at"] = "tomorrow-ish"
    path.write_text("".join(json.dumps(r) + "\n" for r in records))

    token_store.issue("topology-viewer", _secret(2), "read", ttl_s=TTL)

    assert sorted(_labels()) == ["damaged", "topology-viewer"]
    assert token_store.find_active(_secret(1)) is None


def test_the_store_stays_small_however_many_tokens_are_minted(
    home: Path, clock: dict[str, datetime]
) -> None:
    for n in range(200):
        token_store.issue("topology-viewer", _secret(n), "read", ttl_s=TTL)
        clock["at"] += timedelta(seconds=TTL + 1)

    assert len(token_store.load()) == 1
    assert len(token_store.tokens_path().read_text().splitlines()) == 1


def test_the_rewritten_store_keeps_its_private_mode(
    home: Path, clock: dict[str, datetime]
) -> None:
    token_store.issue("topology-viewer", _secret(1), "read", ttl_s=TTL)
    clock["at"] = START + timedelta(seconds=TTL)

    token_store.issue("topology-viewer", _secret(2), "read", ttl_s=TTL)

    mode = stat.S_IMODE(token_store.tokens_path().stat().st_mode)
    assert mode == 0o600, oct(mode)


def test_the_credential_route_does_not_grow_the_store(
    home: Path, clock: dict[str, datetime]
) -> None:
    (home / "runs").mkdir()
    app = create_app(
        token=SERVER_TOKEN,
        capsule_dir=home / "runs",
        static_mounted_by_caller=True,
        topology_enabled=True,  # the credential route exists only with --topology
    )
    headers = {**HOST, "Authorization": f"Bearer {SERVER_TOKEN}"}
    with TestClient(app) as client:
        for _ in range(25):
            answer = client.post("/api/topology/credential", headers=headers)
            assert answer.status_code == 200, answer.text
            clock["at"] += timedelta(seconds=TTL + 1)

    assert len(token_store.load()) == 1


# ---------- the lock ----------


@pytest.mark.skipif(not hasattr(__import__("os"), "geteuid"), reason="the lock is POSIX only")
def test_issuing_waits_for_whoever_holds_the_store(home: Path, clock: dict[str, datetime]) -> None:
    done = threading.Event()

    def mint() -> None:
        token_store.issue("topology-viewer", _secret(1), "read", ttl_s=TTL)
        done.set()

    with token_store.locked():
        worker = threading.Thread(target=mint)
        worker.start()
        assert not done.wait(0.4), "issue() wrote while the store was held"
    worker.join(5)
    assert done.is_set()
    assert token_store.find_active(_secret(1)) is not None


def test_issuing_revoking_and_pruning_together_lose_no_token(
    home: Path, clock: dict[str, datetime]
) -> None:
    """Every token minted from many threads, with revokes of others, is still in the store."""
    keep = [_secret(n) for n in range(40)]
    victims = [_secret(1000 + n) for n in range(10)]
    for victim in victims:
        token_store.issue("victim", victim, "read")
    clock["at"] = START + timedelta(seconds=TTL)
    errors: list[BaseException] = []

    def mint(chunk: list[str]) -> None:
        try:
            for secret in chunk:
                token_store.issue("topology-viewer", secret, "read", ttl_s=10 * TTL)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def revoke() -> None:
        try:
            for victim in victims:
                token_store.revoke(token_store.fingerprint(victim))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=mint, args=(keep[i::4],)) for i in range(4)]
    threads.append(threading.Thread(target=revoke))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert errors == []
    missing = [s for s in keep if token_store.find_active(s) is None]
    assert missing == []
    assert all(token_store.find_active(v) is None for v in victims)
