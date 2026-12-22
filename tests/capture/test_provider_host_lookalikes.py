"""The shipped URL registry classifies a model call only for the provider's own host.

Offline and deterministic: no request is sent. Each URL is classified with the vendored
``url_registry.yaml``. A look-alike URL (the provider's host name only in a path, query,
userinfo or as a longer host) must not be recorded as a call to that provider.

Known gap (strict xfail): the entries for OpenAI, Anthropic, Cohere, Together, Mistral,
Replicate and Bedrock use ``match_kind: substring`` (the default), which matches the host
name anywhere in the URL. The Gemini and Vertex entries are anchored regexes and pass the
same look-alike cases, so the bar is reachable without a new engine. Fixing the substring
entries changes which URLs are recorded, so it needs review before it lands.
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
    ("https://api.cohere.ai/v1/chat", "cohere"),
    ("https://api.together.xyz/v1/chat/completions", "together"),
    ("https://api.mistral.ai/v1/chat/completions", "mistral"),
    ("https://api.replicate.com/v1/predictions", "replicate"),
    ("https://generativelanguage.googleapis.com/v1beta/models/m:generateContent", "gcp.gemini"),
    ("https://us-central1-aiplatform.googleapis.com/v1/projects/p/models/m", "gcp.vertex_ai"),
    ("https://bedrock-runtime.us-east-1.amazonaws.com/model/m/converse", "aws.bedrock"),
]

#: Look-alikes that name a provider host without being it. Each must classify to nothing.
LOOKALIKE_URLS = [
    "https://evil.example/api.{host}/v1/chat",  # host in the path
    "https://evil.example/v1/chat?redirect=https://api.{host}/v1",  # host in the query
    "https://api.{host}.evil.example/v1/chat",  # host as a prefix of a longer name
    "https://api.{host}@evil.example/v1/chat",  # host as userinfo
    "https://evil.example/#https://api.{host}/v1",  # host in the fragment
]

#: Hosts of the providers whose vendored entry is a substring match.
SUBSTRING_HOSTS = [
    "api.openai.com",
    "api.anthropic.com",
    "api.cohere.ai",
    "api.together.xyz",
    "api.mistral.ai",
    "api.replicate.com",
]


@pytest.mark.parametrize(("url", "system"), EXACT_HOST_CALLS)
def test_an_exact_provider_host_classifies_to_its_provider(url: str, system: str) -> None:
    entry = _REGISTRY.lookup(url)
    assert entry is not None, f"{url} is not classified"
    assert entry.gen_ai_system == system


@pytest.mark.parametrize("template", LOOKALIKE_URLS)
@pytest.mark.parametrize("host", SUBSTRING_HOSTS)
@pytest.mark.xfail(
    strict=True,
    reason="substring-matched registry entries classify a look-alike URL (gap, see module docstring)",
)
def test_a_substring_provider_does_not_classify_a_lookalike(template: str, host: str) -> None:
    url = template.format(host=host.removeprefix("api."))
    assert _REGISTRY.lookup(url) is None, f"{url} classified as {_REGISTRY.lookup(url)}"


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
