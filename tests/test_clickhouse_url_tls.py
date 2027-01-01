"""A ``NOVA_CLICKHOUSE_URL`` that says TLS is connected with TLS.

``clickhouse_connect`` is given a host and a port, so the URL's scheme has to be passed on.
"""

from __future__ import annotations

from typing import Any

import pytest

from novafabric.cost.clickhouse_store import _parse_url, connection_target
from novafabric.evidence_fabric import clickhouse_accumulator


@pytest.mark.parametrize(
    ("url", "port", "secure"),
    [
        ("https://ch.example", 8443, True),
        ("https://ch.example:9440", 9440, True),
        ("clickhouses://ch.example", 8443, True),
        ("HTTPS://ch.example", 8443, True),
        ("http://ch.example", 8123, False),
        ("http://ch.example:8443", 8443, False),
        ("clickhouse://ch.example", 8123, False),
    ],
)
def test_the_scheme_decides_tls_and_the_default_port(url: str, port: int, secure: bool) -> None:
    for found in (connection_target(url), _parse_url(url)):
        assert (found["host"], found["port"]) == ("ch.example", port)
        assert found.get("secure", False) is secure


def test_the_accumulator_connects_with_tls(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class _Driver:
        @staticmethod
        def get_client(**kwargs: Any) -> object:
            seen.update(kwargs)
            return object()

    monkeypatch.setattr(clickhouse_accumulator, "clickhouse_connect", _Driver, raising=False)
    monkeypatch.setattr(clickhouse_accumulator, "_CH_AVAILABLE", True)
    monkeypatch.setenv("NOVA_CLICKHOUSE_URL", "https://ch.example")

    clickhouse_accumulator.ClickHouseAccumulator()._get_client()

    assert (seen["port"], seen["secure"]) == (8443, True)
