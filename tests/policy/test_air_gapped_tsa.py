"""air_gapped refuses public Sigstore's timestamp authority, and no other TSA."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from novafabric.trust._rfc3161 import TimestampError, add_rfc3161_timestamp


@pytest.fixture
def posted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    """Each TSA request as (URL, follow_redirects); nothing leaves the process."""
    calls: list[tuple[str, bool]] = []

    def post(url: str, **kwargs: Any) -> httpx.Response:
        calls.append((url, kwargs["follow_redirects"]))
        return httpx.Response(503)

    monkeypatch.setattr(httpx, "post", post)
    return calls


@pytest.mark.parametrize("level", ["air_gapped", "Air-Gapped"])
@pytest.mark.parametrize(
    "url", ["https://timestamp.sigstore.dev/api/v1/timestamp", "https://TIMESTAMP.sigstage.dev./x"]
)
def test_public_sigstore_tsa_is_not_contacted(
    level: str, url: str, posted: list[tuple[str, bool]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    with pytest.raises(TimestampError, match="not contacted"):
        add_rfc3161_timestamp(b"envelope", url)
    assert posted == []


@pytest.mark.parametrize(
    ("level", "url", "follows"),
    [
        ("air_gapped", "http://tsa.internal.example/tsr", False),
        ("standard", "https://timestamp.sigstore.dev/api/v1/timestamp", True),
    ],
)
def test_other_requests_are_sent(
    level: str,
    url: str,
    follows: bool,
    posted: list[tuple[str, bool]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    with pytest.raises(TimestampError, match="HTTP 503"):
        add_rfc3161_timestamp(b"envelope", url)
    assert posted == [(url, follows)]
