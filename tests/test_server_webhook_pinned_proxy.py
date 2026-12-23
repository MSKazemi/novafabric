"""Webhook pinning applies to direct connections; a proxied delivery goes by name.

Whether a proxy applies is decided with the standard library's proxy environment
(``HTTP(S)_PROXY``, ``ALL_PROXY``, ``NO_PROXY``), approximating httpx's own
matching, against the hook URL's original host name. A
delivery pinned to an address used to be routed by httpx's own proxy lookup made
against that address, so a ``NO_PROXY`` entry naming the host stopped matching.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from novafabric.events import sinks
from novafabric.events.sinks import WebhookSink, env_proxy_for

NAME = "hooks.example.test"
ADDRESS = "93.184.216.34"
PROXY = "http://proxy.corp.test:3128"
_PROXY_VARS = (
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy", "REQUEST_METHOD",
)


@pytest.fixture(autouse=True)
def _clean_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in _PROXY_VARS:
        monkeypatch.delenv(var, raising=False)


def _recording_transport(seen: list[httpx.Request]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    return httpx.MockTransport(handler)


# ---------------------------------------------------------------------------
# env_proxy_for: the environment's proxy rule, on the name
# ---------------------------------------------------------------------------


def test_no_proxy_environment_means_direct() -> None:
    assert env_proxy_for(httpx.URL(f"https://{NAME}/hook")) is None


def test_https_proxy_applies_to_an_https_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", PROXY)
    assert env_proxy_for(httpx.URL(f"https://{NAME}/hook")) == PROXY
    # Scheme-specific: an http hook is not routed by HTTPS_PROXY.
    assert env_proxy_for(httpx.URL(f"http://{NAME}/hook")) is None


@pytest.mark.parametrize("entry", [NAME, ".example.test", "example.test", "*"])
def test_no_proxy_naming_the_host_exempts_it(
    monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", PROXY)
    monkeypatch.setenv("NO_PROXY", f"other.test,{entry}")
    assert env_proxy_for(httpx.URL(f"https://{NAME}/hook")) is None


def test_all_proxy_applies_and_the_scheme_proxy_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    other = "http://other-proxy.corp.test:8080"
    monkeypatch.setenv("ALL_PROXY", other)
    assert env_proxy_for(httpx.URL(f"https://{NAME}/hook")) == other
    monkeypatch.setenv("HTTPS_PROXY", PROXY)
    assert env_proxy_for(httpx.URL(f"https://{NAME}/hook")) == PROXY


def test_no_proxy_for_another_host_leaves_the_proxy_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", PROXY)
    monkeypatch.setenv("NO_PROXY", "other.test,notexample.test")
    assert env_proxy_for(httpx.URL(f"https://{NAME}/hook")) == PROXY


def test_no_proxy_naming_only_the_address_does_not_exempt_the_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The decision is made on the host as written, never on what it resolved to.
    monkeypatch.setenv("HTTPS_PROXY", PROXY)
    monkeypatch.setenv("NO_PROXY", ADDRESS)
    assert env_proxy_for(httpx.URL(f"https://{NAME}/hook")) == PROXY


# ---------------------------------------------------------------------------
# WebhookSink: pin when direct, by name through the proxy otherwise
# ---------------------------------------------------------------------------


def test_a_proxied_host_is_delivered_by_name_not_pinned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", PROXY)
    seen: list[httpx.Request] = []
    sink = WebhookSink(
        f"https://{NAME}/hook",
        max_retries=0,
        connect_addresses=(ADDRESS,),
        transport=_recording_transport(seen),
    )
    assert sink.deliver({}, body=b"{}").ok is True
    (request,) = seen
    assert request.url.host == NAME
    assert request.headers["Host"] == NAME
    assert "sni_hostname" not in request.extensions


def test_no_proxy_by_name_keeps_the_delivery_pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", PROXY)
    monkeypatch.setenv("NO_PROXY", NAME)
    seen: list[httpx.Request] = []
    sink = WebhookSink(
        f"https://{NAME}/hook",
        max_retries=0,
        connect_addresses=(ADDRESS,),
        transport=_recording_transport(seen),
    )
    assert sink.deliver({}, body=b"{}").ok is True
    (request,) = seen
    assert request.url.host == ADDRESS
    assert request.headers["Host"] == NAME
    assert request.extensions["sni_hostname"] == NAME


def test_a_proxied_delivery_goes_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without an injected transport the proxied path is httpx's own, proxy lookup included."""
    monkeypatch.setenv("HTTPS_PROXY", PROXY)
    calls: list[tuple[httpx.Request, Any]] = []

    def fake_send(client: httpx.Client, request: httpx.Request, **_kw: Any) -> httpx.Response:
        calls.append((request, client._transport_for_url(request.url)))
        return httpx.Response(200, request=request)

    monkeypatch.setattr(sinks.httpx.Client, "send", fake_send)
    sink = WebhookSink(f"https://{NAME}/hook", max_retries=0, connect_addresses=(ADDRESS,))
    assert sink.deliver({}, body=b"{}").ok is True
    ((request, transport),) = calls
    assert str(request.url) == f"https://{NAME}/hook"
    assert request.headers["Host"] == NAME
    assert "sni_hostname" not in request.extensions
    assert type(transport._pool).__name__ == "HTTPProxy"


def test_a_pinned_delivery_ignores_the_environment_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The direct path gets an explicit transport, so httpx makes no proxy lookup of
    its own against the address (where the NO_PROXY name would not match)."""
    monkeypatch.setenv("HTTPS_PROXY", PROXY)
    monkeypatch.setenv("NO_PROXY", NAME)
    seen: list[httpx.Request] = []
    built: list[bool] = []

    def fake_transport(*_args: Any, **_kwargs: Any) -> httpx.MockTransport:
        built.append(True)
        return _recording_transport(seen)

    monkeypatch.setattr(sinks.httpx, "HTTPTransport", fake_transport)
    sink = WebhookSink(f"https://{NAME}/hook", max_retries=0, connect_addresses=(ADDRESS,))
    assert sink.deliver({}, body=b"{}").ok is True
    assert built == [True]
    (request,) = seen
    assert request.url.host == ADDRESS
    assert request.extensions["sni_hostname"] == NAME
