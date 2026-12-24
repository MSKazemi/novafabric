"""A redirect or an undecodable body raises a client error, not a parser error."""

from __future__ import annotations

import httpx
import pytest

from novafabric.client import NovaFabricAPIError, NovaFabricClient

from .conftest import ScriptedTransport


def _client(response: httpx.Response) -> NovaFabricClient:
    return NovaFabricClient("https://nova.test/v0", transport=ScriptedTransport(response))


def test_a_redirect_raises_an_api_error() -> None:
    nc = _client(httpx.Response(301, headers={"Location": "https://other.test/v0/capsules"}))
    with pytest.raises(NovaFabricAPIError) as info:
        nc.list_capsules()
    assert info.value.status == 301
    assert "https://other.test/v0/capsules" in info.value.message


@pytest.mark.parametrize("body", [b"<html>sign in</html>", b"[1, 2]"])
def test_a_success_status_with_an_unusable_body_raises_an_api_error(body: bytes) -> None:
    nc = _client(httpx.Response(200, content=body))
    for call in (
        nc.health,
        nc.list_capsules,
        lambda: nc.get_capsule("r"),
        nc.list_assets,
        lambda: nc.get_asset("a"),
    ):
        with pytest.raises(NovaFabricAPIError) as info:
            call()
        assert (info.value.status, info.value.code) == (200, "invalid_response")


def test_a_score_created_with_an_unusable_body_raises_an_api_error() -> None:
    nc = _client(httpx.Response(201, content=b""))
    with pytest.raises(NovaFabricAPIError):
        nc.submit_score("r", {})


def test_a_score_200_that_is_not_a_record_raises_an_api_error() -> None:
    nc = _client(httpx.Response(200, content=b"<html>sign in</html>"))
    with pytest.raises(NovaFabricAPIError) as info:
        nc.submit_score("r", {})
    assert (info.value.status, info.value.code) == (200, "invalid_response")


def test_a_score_replay_has_no_data() -> None:
    body = {"score": {"score_id": "s"}, "idempotent_replay": True}
    result = _client(httpx.Response(200, json=body)).submit_score("r", {})
    assert (result.meta.status, result.data) == (200, None)
