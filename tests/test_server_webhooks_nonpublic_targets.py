"""The webhook SSRF guard refuses every non-public address, not only the "private" ones.

The guard checked ``is_private``, ``is_link_local``, ``is_reserved`` and
``is_unspecified``. Python's ``is_private`` deliberately leaves out the shared
address space ``100.64.0.0/10`` (RFC 6598: carrier-grade NAT, internal cloud
networks), which is not globally reachable either. So a webhook pointing at
``100.100.100.200`` — the Alibaba Cloud instance metadata service — or at any
host on a CGNAT internal network passed the guard that exists to stop exactly
that. The guard now refuses anything that is not globally reachable.
"""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import pytest

from novafabric.server import webhooks as store


@pytest.fixture(autouse=True)
def _tmp_audit_log(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "registry.db"


@pytest.mark.parametrize(
    "address",
    [
        "100.100.100.200",  # shared address space: Alibaba Cloud metadata service
        "100.64.0.1",  # bottom of 100.64.0.0/10
        "100.127.255.254",  # top of 100.64.0.0/10
    ],
)
def test_shared_address_space_literal_is_blocked(address: str) -> None:
    """Neither private, link-local, reserved nor unspecified: passed the old guard."""
    assert store._blocked_ssrf_addresses(address) == [address]


@pytest.mark.parametrize(
    "address",
    [
        "10.0.0.5",
        "192.168.1.1",
        "169.254.169.254",
        "0.0.0.0",
        "240.0.0.1",
        "198.18.0.1",
        "fd00::1",
    ],
)
def test_previously_blocked_ranges_stay_blocked(address: str) -> None:
    assert store._blocked_ssrf_addresses(address) == [address]


@pytest.mark.parametrize("address", ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111"])
def test_public_address_is_not_blocked(address: str) -> None:
    assert store._blocked_ssrf_addresses(address) == []


@pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
def test_loopback_is_not_blocked(address: str) -> None:
    assert store._blocked_ssrf_addresses(address) == []


def test_name_resolving_to_shared_address_space_is_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _resolve(host: str, *_args: Any, **_kwargs: Any) -> list[Any]:
        assert host == "metadata.internal.example"
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("100.100.100.200", 0)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", _resolve)
    assert store._blocked_ssrf_addresses("metadata.internal.example") == ["100.100.100.200"]


def test_create_webhook_refuses_shared_address_space(db: Path) -> None:
    with pytest.raises(store.InvalidWebhookUrlError) as exc_info:
        store.create_webhook(
            "https://100.100.100.200/latest/meta-data", actor="test", db_path=db
        )
    message = str(exc_info.value)
    assert "100.100.100.200" in message
    assert "allow_internal_targets" in message
    assert store.list_webhooks(db_path=db) == []


def test_allow_internal_targets_still_opts_out_for_shared_address_space(db: Path) -> None:
    _, record = store.create_webhook(
        "https://100.64.0.10/hook",
        actor="test",
        db_path=db,
        allow_internal_targets=True,
    )
    assert record["url"] == "https://100.64.0.10/hook"
