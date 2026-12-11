"""``OLLAMA_HOST`` / ``OLLAMA_BASE_URL`` classify only requests to that exact endpoint.

The call-time Ollama detection was a substring test of ``host[:port]`` against
the whole URL. ``OLLAMA_HOST=localhost`` therefore made every request to any
``http://localhost:<port>/`` service an Ollama model call whose bodies were
recorded, and a URL holding the endpoint only in its query string matched too.
The endpoint is now resolved the way the ollama client resolves it and compared
as host and port.
"""

from __future__ import annotations

import pytest

from novafabric.capture.hooks._url_registry import UrlRegistry


@pytest.fixture()
def registry(monkeypatch: pytest.MonkeyPatch) -> UrlRegistry:
    for name in (
        "OLLAMA_HOST",
        "OLLAMA_BASE_URL",
        "AWS_ENDPOINT_URL_BEDROCK_RUNTIME",
        "AWS_ENDPOINT_URL_BEDROCK",
    ):
        monkeypatch.delenv(name, raising=False)
    return UrlRegistry(patterns=[])  # no vendored entries: only the env detection


def test_a_bare_host_means_the_default_ollama_port(
    registry: UrlRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OLLAMA_HOST", "localhost")
    assert registry.gen_ai_system("http://localhost:11434/api/chat") == "ollama"
    assert not registry.is_known("http://localhost:6333/collections/docs/points")
    assert not registry.is_known("http://localhost:8080/v1/query")


def test_the_endpoint_in_a_query_string_does_not_match(
    registry: UrlRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://localhost:11437")
    assert registry.is_known("http://localhost:11437/api/chat")
    assert not registry.is_known("https://api.example.com/hook?next=http://localhost:11437")
    assert not registry.is_known("http://localhost:1143/api/chat")


def test_a_port_only_value_means_the_loopback_address(
    registry: UrlRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OLLAMA_HOST", ":56789")
    assert registry.is_known("http://127.0.0.1:56789/api/generate")
    assert not registry.is_known("http://other-host:56789/api/generate")


def test_a_scheme_without_a_port_uses_the_scheme_port(
    registry: UrlRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OLLAMA_HOST", "http://GPU-Box")
    assert registry.is_known("http://gpu-box/api/chat")
    assert not registry.is_known("http://gpu-box:11434/api/chat")


def test_either_variable_can_match(registry: UrlRegistry, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://a-host:1111")
    monkeypatch.setenv("OLLAMA_HOST", "b-host:2222")
    assert registry.is_known("http://a-host:1111/api/chat")
    assert registry.is_known("http://b-host:2222/api/chat")
    assert not registry.is_known("http://a-host:2222/api/chat")


def test_nothing_is_classified_without_the_variables(registry: UrlRegistry) -> None:
    assert not registry.is_known("http://localhost:11437/api/chat")
    assert registry.gen_ai_system("http://localhost:11437/api/chat") == "unknown"
