"""A webhook is not sent to a cloud platform address, also a publicly routable one.

The webhook filter refuses every non-public address. Some platform services sit on
addresses that are publicly routable, so it also asks the list the other outbound
callers use.
"""

from __future__ import annotations

import socket
from typing import Any

import pytest

from novafabric.server import webhooks

PLATFORM = "168.63.129.16"
#: The same address as it can be written in IPv6: mapped, 6to4 and NAT64.
CARRIED = ("[::ffff:168.63.129.16]", "[2002:a83f:8110::]", "[64:ff9b::a83f:8110]")


@pytest.mark.parametrize("host", [PLATFORM, *CARRIED, "[fec0::1]"])
def test_registration_refuses_a_literal_platform_address(host: str) -> None:
    with pytest.raises(webhooks.InvalidWebhookUrlError):
        webhooks.validate_url(f"https://{host}/hook")
    with pytest.raises(webhooks.InvalidWebhookUrlError):
        webhooks.resolve_delivery_target(f"https://{host}/hook")


def test_a_name_that_resolves_to_a_platform_address_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def resolve(*_args: Any, **_kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PLATFORM, 443))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)

    with pytest.raises(webhooks.InvalidWebhookUrlError):
        webhooks.validate_url("https://hooks.example.com/x")
    with pytest.raises(webhooks.InvalidWebhookUrlError):
        webhooks.resolve_delivery_target("https://hooks.example.com/x")


def test_a_public_address_and_the_opt_out_still_work() -> None:
    assert webhooks.resolve_delivery_target("https://93.184.215.14/hook").addresses == ()
    url = f"https://{PLATFORM}/hook"
    assert webhooks.validate_url(url, allow_internal_targets=True) == url
