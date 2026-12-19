"""Which requests are a model lookup on the Hugging Face Hub (``_hub_lookup``).

The positives are the lookups ``huggingface_hub`` 1.8.0, 2.1.0 and 2.5.0 were observed to
make before a model call with an explicit provider (a mock transport, no network). Each
negative is a way the rule could be too wide: another host, another scheme or port, another
part of the Hub's API, a download, a model call, another method.
"""

from __future__ import annotations

import pytest

from novafabric.replay._hub_lookup import is_hub_agent_registry_request, is_hub_model_lookup


@pytest.mark.parametrize(
    "url",
    [
        "https://huggingface.co/api/models/acme/tiny",  # hf-inference, every version observed
        "https://huggingface.co/api/models/acme/tiny?expand=inferenceProviderMapping",  # together
        "https://huggingface.co/api/models/acme/tiny?expand%5B%5D=inferenceProviderMapping",
        "https://HuggingFace.co/api/models/acme/tiny",  # host case
        "https://huggingface.co./api/models/acme/tiny",  # trailing dot: the same host
        "https://huggingface.co:443/api/models/acme/tiny",  # the default port, spelled out
    ],
)
def test_a_model_lookup_on_the_hub_is_recognised(url: str) -> None:
    assert is_hub_model_lookup("GET", url) is True
    assert is_hub_model_lookup("get", url) is True


@pytest.mark.parametrize(
    "url",
    [
        # another host that merely contains or continues the name
        "https://router.huggingface.co/api/models/acme/tiny",
        "https://huggingface.co.attacker.example/api/models/acme/tiny",
        "https://huggingface.co@attacker.example/api/models/acme/tiny",
        "https://attacker.example/api/models?next=https://huggingface.co/api/models/acme/tiny",
        "https://attacker.example/#https://huggingface.co/api/models/acme/tiny",
        "https://hf.co/api/models/acme/tiny",
        "https://my-llm.endpoints.huggingface.cloud/api/models/acme/tiny",
        # another scheme or port
        "http://huggingface.co/api/models/acme/tiny",
        "https://huggingface.co:8443/api/models/acme/tiny",
        # not a model lookup: the best-effort registry fetch of 2.x clients, a listing, the rest
        # of the Hub's API, downloads, the website, the API root itself
        "https://huggingface.co/api/agent-harnesses",
        "https://huggingface.co/api/models",
        "https://huggingface.co/api/models/",
        "https://huggingface.co/api/models?search=tiny",
        "https://huggingface.co/api/datasets/acme/qa",
        "https://huggingface.co/acme/tiny/resolve/main/config.json",
        "https://huggingface.co/datasets/acme/qa/resolve/main/data.parquet",
        "https://huggingface.co/acme/tiny",
        "https://huggingface.co/apis/models/acme/tiny",
        "https://huggingface.co/api",
        "https://huggingface.co/api/",
        "https://huggingface.co",
        # not a URL
        "",
        "not a url",
        "https://[::1/api/models",
    ],
)
def test_nothing_else_is_recognised(url: str) -> None:
    assert is_hub_model_lookup("GET", url) is False


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "HEAD", "PATCH", "", None, 7])
def test_only_a_get_is_a_lookup(method: object) -> None:
    assert is_hub_model_lookup(method, "https://huggingface.co/api/models/acme/tiny") is False


@pytest.mark.parametrize("url", [None, 7, b"https://huggingface.co/api/models/acme/tiny", ["x"]])
def test_a_url_that_is_not_text_is_never_a_lookup(url: object) -> None:
    assert is_hub_model_lookup("GET", url) is False


# -- the 2.x clients' best-effort agent-harness registry fetch ----------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://huggingface.co/api/agent-harnesses",
        "https://huggingface.co/api/agent-harnesses?v=1",  # a query does not change what it is
        "https://HuggingFace.co/api/agent-harnesses",
        "https://huggingface.co./api/agent-harnesses",
        "https://huggingface.co:443/api/agent-harnesses",
    ],
)
def test_the_agent_harness_registry_fetch_is_recognised(url: str) -> None:
    assert is_hub_agent_registry_request("GET", url) is True
    assert is_hub_model_lookup("GET", url) is False  # the two rules never overlap


@pytest.mark.parametrize(
    "url",
    [
        "https://router.huggingface.co/api/agent-harnesses",
        "https://huggingface.co.attacker.example/api/agent-harnesses",
        "https://huggingface.co@attacker.example/api/agent-harnesses",
        "https://attacker.example/?u=https://huggingface.co/api/agent-harnesses",
        "http://huggingface.co/api/agent-harnesses",
        "https://huggingface.co:8443/api/agent-harnesses",
        "https://huggingface.co/api/agent-harnesses/extra",
        "https://huggingface.co/api/agent-harness",
        "https://huggingface.co/api/models/acme/tiny",
        "https://huggingface.co/agent-harnesses",
        "",
    ],
)
def test_nothing_else_is_the_agent_harness_registry_fetch(url: str) -> None:
    assert is_hub_agent_registry_request("GET", url) is False


@pytest.mark.parametrize("method", ["POST", "PUT", "HEAD", "", None, 7])
def test_only_a_get_is_the_registry_fetch(method: object) -> None:
    assert is_hub_agent_registry_request(method, "https://huggingface.co/api/agent-harnesses") is False
