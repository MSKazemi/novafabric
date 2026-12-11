"""An endpoint URL's credentials never become part of a knowledge-graph node id.

``EntityNormaliser.normalise_endpoint`` turns a captured URL into the node id that
the KG API and dashboard display. It dropped the query string but kept
``user:password@`` from the netloc, so a proxy credential was stored in the graph.
"""
from __future__ import annotations

import pytest

from novafabric.kg.entity_normaliser import EntityNormaliser

SECRET = "sk-live-0123456789"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (f"https://user:{SECRET}@gw.example.com/v1/", "https://gw.example.com/v1"),
        (f"http://{SECRET}@gw.example.com:8443/v1", "https://gw.example.com:8443/v1"),
        (f"https://user:{SECRET}@[::1]:8080/v1", "https://[::1]:8080/v1"),
        # urllib splits on the LAST "@": a password containing "@" is dropped whole.
        (f"https://user:{SECRET}@x@gw.example.com/v1", "https://gw.example.com/v1"),
    ],
)
def test_userinfo_is_dropped_from_the_node_id(raw: str, expected: str) -> None:
    result = EntityNormaliser().normalise("endpoint", raw)
    assert result == expected
    assert SECRET.lower() not in result


def test_url_without_userinfo_is_unchanged() -> None:
    assert (
        EntityNormaliser().normalise("endpoint", "https://API.example.com/v1/?k=1")
        == "https://api.example.com/v1"
    )


def test_unparseable_url_fallback_drops_userinfo_and_query() -> None:
    # "[::1" is an invalid IPv6 literal: urlparse raises ValueError. The old
    # fallback returned the raw string, password and query included.
    raw = f"http://user:{SECRET}@[::1/v1?api_key={SECRET}"
    result = EntityNormaliser().normalise("endpoint", raw)
    assert SECRET.lower() not in result
    assert result == "http://[::1/v1"


def test_unparseable_url_without_userinfo_keeps_its_host() -> None:
    result = EntityNormaliser().normalise("endpoint", "http://[::1/v1#frag")
    assert result == "http://[::1/v1"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # urlparse reads "user" as the scheme and the rest as a path: no netloc.
        (f"user:{SECRET}@gw.example.com/v1/", "gw.example.com/v1"),
        # No colon before the "@": a bare path, token as the user name.
        (f"{SECRET}@gw.example.com:8443/v1?k=1", "gw.example.com:8443/v1"),
    ],
)
def test_userinfo_without_an_authority_marker_is_dropped(raw: str, expected: str) -> None:
    result = EntityNormaliser().normalise("endpoint", raw)
    assert result == expected
    assert SECRET.lower() not in result


def test_schemeless_endpoint_without_userinfo_is_unchanged() -> None:
    # Edge: the no-authority branch only runs when an "@" is present.
    assert EntityNormaliser().normalise("endpoint", "gw.example.com/v1/") == "gw.example.com/v1"
    assert (
        EntityNormaliser().normalise("endpoint", "gw.example.com/users/@me")
        == "gw.example.com/users/@me"
    )


def test_path_containing_an_at_sign_is_not_mistaken_for_userinfo() -> None:
    result = EntityNormaliser().normalise("endpoint", "https://gw.example.com/users/@me")
    assert result == "https://gw.example.com/users/@me"


def test_pipeline_routes_to_a_credential_free_endpoint_node() -> None:
    from novafabric.kg.pipeline import KGIngestionPipeline

    pipeline = KGIngestionPipeline(None)  # type: ignore[arg-type]  # flush never called
    assert pipeline.ingest_event(
        {
            "event_type": "EndpointRouted",
            "agent_id": "agent-1",
            "url": f"https://user:{SECRET}@gw.example.com/v1",
            "capsule_id": "cap-1",
        }
    )
    (delta,) = pipeline._accumulator.pending()
    assert delta["dst"] == "https://gw.example.com/v1"
    assert SECRET not in repr(delta)
