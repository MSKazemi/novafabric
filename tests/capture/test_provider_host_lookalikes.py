"""The shipped URL registry classifies a model call only for the provider's own host.

Offline and deterministic: no request is sent. Each URL is classified with the vendored
``url_registry.yaml``. A look-alike URL (the provider's host name only in a path, query,
userinfo or as a longer host) must not be recorded as a call to that provider.

The OpenAI, Anthropic, Cohere, Together, Mistral and Replicate entries are anchored regexes
(scheme, host, optional trailing dot, optional ``:443``, then ``/``, ``?`` or the end), so a
look-alike never classifies. Bedrock's ``bedrock-runtime.`` entry is still a substring match;
its look-alike cases are not asserted here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.capture.hooks import _url_registry

_VENDORED = Path(_url_registry.__file__).with_name("url_registry.yaml")
_REGISTRY = _url_registry.load_url_registry(_override_path=_VENDORED)

#: Exact-host calls: each must classify to the named provider.
EXACT_HOST_CALLS = [
    ("https://api.openai.com/v1/chat/completions", "openai"),
    ("https://api.anthropic.com/v1/messages", "anthropic"),
    ("https://api.cohere.com/v2/chat", "cohere"),
    ("https://api.cohere.ai/v1/chat", "cohere"),
    ("https://api.together.ai/v1/chat/completions", "together"),
    ("https://api.together.xyz/v1/chat/completions", "together"),
    ("https://api.mistral.ai/v1/chat/completions", "mistral"),
    ("https://api.replicate.com/v1/predictions", "replicate"),
    ("https://generativelanguage.googleapis.com/v1beta/models/m:generateContent", "gcp.gemini"),
    ("https://us-central1-aiplatform.googleapis.com/v1/projects/p/models/m", "gcp.vertex_ai"),
    ("https://bedrock-runtime.us-east-1.amazonaws.com/model/m/converse", "aws.bedrock"),
    *[
        (f"https://{r}.api.openai.com/v1/responses", "openai")
        for r in ("us", "eu", "au", "ca", "jp", "in", "sg", "kr", "gb", "ae")
    ],
    ("https://us-api.together.ai/v1/chat/completions", "together"),
    ("https://bedrock-runtime-fips.us-east-1.amazonaws.com/model/m/converse", "aws.bedrock"),
    ("https://bedrock-mantle.eu-west-1.api.aws/v1/responses", "aws.bedrock"),
    ("https://api.groq.com/openai/v1/chat/completions", "groq"),
    ("https://openrouter.ai/api/v1/chat/completions", "openrouter"),
    ("https://eu.openrouter.ai/api/v1/responses", "openrouter"),
    ("https://api.perplexity.ai/chat/completions", "perplexity"),
    ("https://res.openai.azure.com/openai/v1/chat/completions", "azure.ai.openai"),
    ("https://res.services.ai.azure.com/models/chat/completions", "azure.ai.inference"),
]

#: Regional and alternate hosts, under look-alike names. Each must classify to nothing.
REGIONAL_LOOKALIKES = [
    "https://zz.api.openai.com/v1/responses",  # not a listed region
    "https://eu.api.openai.com.evil.example/v1",
    "https://evileu.api.openai.com/v1",
    "https://us-api.together.ai.evil.example/v1",
    "https://bedrock-mantle.us-east-1.api.aws.evil.example/v1",
    "https://bedrock-mantle.evil.example.api.aws/v1",
    "https://bedrock-runtime-fips.us-east-1.amazonaws.com.evil.example/model/m/converse",
    "https://evil.example/https://bedrock-runtime-fips.us-east-1.amazonaws.com/",
    "https://api.groq.com.evil.example/openai/v1",
    "https://evil.example/openrouter.ai/api/v1",
    "https://evilopenrouter.ai/api/v1",
    "https://api.perplexity.ai.evil.example/v1",
    "https://res.openai.azure.com.evil.example/openai/v1",
    "https://evil.example/?u=https://res.services.ai.azure.com/models",
]


@pytest.mark.parametrize("url", REGIONAL_LOOKALIKES)
def test_a_lookalike_of_a_regional_host_does_not_classify(url: str) -> None:
    from novafabric.capture import event_recorder

    assert _REGISTRY.lookup(url) is None
    assert event_recorder._is_ai_api(url) is False


#: Look-alikes that name a provider host without being it. Each must classify to nothing.
LOOKALIKE_URLS = [
    "https://evil.example/api.{host}/v1/chat",  # host in the path
    "https://evil.example/v1/chat?redirect=https://api.{host}/v1",  # host in the query
    "https://api.{host}.evil.example/v1/chat",  # host as a prefix of a longer name
    "https://api.{host}@evil.example/v1/chat",  # host as userinfo
    "https://evil.example/#https://api.{host}/v1",  # host in the fragment
]

#: Hosts whose vendored entry is an anchored regex (formerly a substring match).
ANCHORED_HOSTS = [
    "api.openai.com",
    "api.anthropic.com",
    "api.cohere.com",
    "api.cohere.ai",
    "api.together.ai",
    "api.together.xyz",
    "api.mistral.ai",
    "api.replicate.com",
    "api.groq.com",
    "api.perplexity.ai",
]


@pytest.mark.parametrize(("url", "system"), EXACT_HOST_CALLS)
def test_an_exact_provider_host_classifies_to_its_provider(url: str, system: str) -> None:
    entry = _REGISTRY.lookup(url)
    assert entry is not None, f"{url} is not classified"
    assert entry.gen_ai_system == system


@pytest.mark.parametrize("template", LOOKALIKE_URLS)
@pytest.mark.parametrize("host", ANCHORED_HOSTS)
def test_an_anchored_openai_style_provider_does_not_classify_a_lookalike(
    template: str, host: str
) -> None:
    url = template.format(host=host.removeprefix("api."))
    assert _REGISTRY.lookup(url) is None, f"{url} classified as {_REGISTRY.lookup(url)}"


#: Spellings the old substring match accepted for the official host: all still classify.
SAME_HOST_SPELLINGS = [
    "https://API.OpenAI.com/v1/chat/completions",  # case
    "https://api.openai.com./v1/chat/completions",  # trailing dot
    "https://api.openai.com:443/v1/chat/completions",  # explicit default port
    "http://api.openai.com/v1/chat/completions",  # plain http, as before
    "https://api.openai.com?x=1",  # query with no path
    "https://alice:secret@api.openai.com/v1/chat/completions",  # userinfo before the real host
    "https://api.openai.com",  # no path at all
]


@pytest.mark.parametrize("url", SAME_HOST_SPELLINGS)
def test_the_same_host_in_another_spelling_still_classifies(url: str) -> None:
    entry = _REGISTRY.lookup(url)
    assert entry is not None and entry.gen_ai_system == "openai", url


@pytest.mark.parametrize("url", [
    "https://api.openai.com:8443/v1/chat/completions",  # another port: not the default host
    "https://api.openai.com.evil.example/v1/chat/completions",
    "https://api.openai.com@evil.example/v1/chat/completions",  # host after userinfo is evil
])
def test_another_port_or_a_longer_host_is_not_the_provider(url: str) -> None:
    assert _REGISTRY.lookup(url) is None, url


@pytest.mark.parametrize("template", LOOKALIKE_URLS)
@pytest.mark.parametrize(("host", "system"), [
    ("generativelanguage.googleapis.com", "gcp.gemini"),
    ("aiplatform.googleapis.com", "gcp.vertex_ai"),
])
def test_an_anchored_provider_does_not_classify_a_lookalike(
    template: str, host: str, system: str
) -> None:
    url = template.format(host=host)
    entry = _REGISTRY.lookup(url)
    assert entry is None or entry.gen_ai_system != system, f"{url} classified as {system}"
