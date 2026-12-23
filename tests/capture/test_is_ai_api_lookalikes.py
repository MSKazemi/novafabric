"""The network-event flag ``is_ai_api`` names a provider only for its own host.

It used to substring-match the six provider hosts, so a look-alike URL (the host in a
path, query, userinfo, fragment or a longer host name) was flagged as AI traffic. It now
uses the same anchored rule as the URL registry for those six. The wider list of other
providers is unchanged and is not asserted here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.capture import event_recorder
from novafabric.capture.hooks import _url_registry

_VENDORED = Path(_url_registry.__file__).with_name("url_registry.yaml")
_REGISTRY = _url_registry.load_url_registry(_override_path=_VENDORED)

SIX_HOSTS = [
    "api.openai.com",
    "api.anthropic.com",
    "api.cohere.com",
    "api.cohere.ai",
    "api.together.ai",
    "api.together.xyz",
    "api.mistral.ai",
    "api.replicate.com",
]

EXACT = [
    "https://api.openai.com/v1/chat/completions",
    "https://api.anthropic.com/v1/messages",
    "https://api.cohere.com/v2/chat",
    "https://api.cohere.ai/v1/chat",
    "https://api.together.ai/v1/chat/completions",
    "https://api.together.xyz/v1/chat/completions",
    "https://api.mistral.ai/v1/chat/completions",
    "https://api.replicate.com/v1/predictions",
    "https://API.OpenAI.com/v1/chat/completions",
    "https://api.openai.com./v1/chat/completions",
    "https://api.openai.com:443/v1/chat/completions",
    "https://alice:secret@api.mistral.ai/v1/chat/completions",
]

LOOKALIKE_TEMPLATES = [
    "https://evil.example/api.{host}/v1/chat",
    "https://evil.example/v1/chat?redirect=https://api.{host}/v1",
    "https://api.{host}.evil.example/v1/chat",
    "https://api.{host}@evil.example/v1/chat",
    "https://evil.example/#https://api.{host}/v1",
]


@pytest.mark.parametrize("url", EXACT)
def test_an_exact_provider_host_is_flagged(url: str) -> None:
    assert event_recorder._is_ai_api(url) is True


@pytest.mark.parametrize("template", LOOKALIKE_TEMPLATES)
@pytest.mark.parametrize("host", SIX_HOSTS)
def test_a_lookalike_of_a_provider_host_is_not_flagged(template: str, host: str) -> None:
    url = template.format(host=host.removeprefix("api."))
    assert event_recorder._is_ai_api(url) is False, url


@pytest.mark.parametrize("url", EXACT)
def test_the_flag_agrees_with_the_registry_for_the_six_hosts(url: str) -> None:
    entry = _REGISTRY.lookup(url)
    assert entry is not None and event_recorder._is_ai_api(url) is True


def test_other_providers_still_flagged_by_their_host_name() -> None:
    assert event_recorder._is_ai_api("https://api.groq.com/openai/v1/chat/completions") is True
    assert event_recorder._is_ai_api("https://bedrock-runtime.us-east-1.amazonaws.com/model/m/converse") is True
