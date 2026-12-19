"""``nova serve`` checks the credential first.

Requests are driven as raw ASGI calls (``asgi_probe``), so a test can tell
whether the body was read at all.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from asgi_probe import send_request  # noqa: E402
from fastapi.routing import iter_route_contexts  # noqa: E402

from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import QUERY_TOKEN_REFUSED, create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
JSON = {"content-type": "application/json"}
QUERY = json.dumps({"q": json.dumps({"select": ["count()"]})}).encode()


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    (tmp_path / "runs").mkdir()
    return create_app(
        token=TOKEN,
        capsule_dir=tmp_path / "runs",
        db_path=tmp_path / "r.db",
        static_dir=None,
        topology_enabled=True,
    )


def _writes(app: Any) -> list[tuple[str, str]]:
    return [
        (method, context.path)
        for context in iter_route_contexts(app.routes)
        for method in sorted((context.methods or set()) - {"GET", "HEAD", "OPTIONS"})
        # Public: it is where a credential is exchanged; its body is bounded instead.
        if context.path != "/api/session"
    ]


@pytest.mark.parametrize("authorization", [None, "Bearer wrong", "Basic abc"])
def test_every_write_route_checks_the_credential_first(
    app: Any, authorization: str | None
) -> None:
    headers = dict(JSON)
    if authorization is not None:
        headers["authorization"] = authorization
    routes = _writes(app)
    assert len(routes) > 80
    for method, path in routes:
        answer = send_request(
            app, method, re.sub(r"\{[^}]+\}", "x", path), chunks=[b"{not json"], headers=headers
        )
        assert (answer.status, answer.reads) == (401, 0), f"{method} {path}"
        assert json.loads(answer.body) == {"detail": "missing or invalid token"}


def test_the_public_session_route_reads_only_a_small_body(app: Any) -> None:
    answer = send_request(
        app, "POST", "/api/session", chunks=[b"a" * 8192] * 8, headers=JSON, chunked=True
    )
    assert (answer.status, answer.reads) == (413, 1), answer.body


def test_the_credential_check_comes_before_a_chunked_read(app: Any) -> None:
    answer = send_request(
        app, "POST", "/api/query", chunks=[b"a" * 65536] * 8, headers=JSON, chunked=True
    )
    assert (answer.status, answer.reads) == (401, 0)


@pytest.mark.parametrize("scope", ["local", "read"])
def test_a_valid_request_is_served(app: Any, scope: str) -> None:
    token = TOKEN
    if scope != "local":
        token = "issued-" + "c" * 32
        token_store.issue("t", token, scope=scope)
    answer = send_request(
        app,
        "POST",
        "/api/query",
        chunks=[QUERY],
        headers={**JSON, "authorization": f"Bearer {token}"},
    )
    assert answer.status == 200, answer.body


def test_a_scope_refusal_is_unchanged(app: Any) -> None:
    token = "issued-" + "d" * 32
    token_store.issue("t", token, scope="read")
    answer = send_request(
        app,
        "POST",
        "/api/admin/tokens",
        chunks=[b"{}"],
        headers={**JSON, "authorization": f"Bearer {token}"},
    )
    assert answer.status == 403, answer.body


def test_a_query_token_on_a_write_keeps_its_explanation(app: Any) -> None:
    answer = send_request(
        app, "POST", f"/api/query?token={TOKEN}", chunks=[QUERY], headers=JSON
    )
    assert (answer.status, answer.reads) == (401, 0)
    assert json.loads(answer.body)["detail"] == QUERY_TOKEN_REFUSED


def test_an_unclassified_route_is_still_denied_by_scope(app: Any) -> None:
    """ADR-0228 D3: the classification refusal is not replaced by this check."""

    @app.post("/api/not-classified")
    async def _route(body: dict[str, Any]) -> dict[str, Any]:
        return body

    answer = send_request(app, "POST", "/api/not-classified", chunks=[b"{}"], headers=JSON)
    assert answer.status == 403, answer.body


def test_an_early_refusal_is_counted_under_its_route(app: Any) -> None:
    pytest.importorskip("prometheus_client")

    send_request(app, "POST", "/api/query", chunks=[QUERY], headers=JSON)
    send_request(app, "POST", f"/api/query?token={TOKEN}", chunks=[QUERY], headers=JSON)

    registry = app.state.http_metrics.registry
    labels = {"app": "serve", "route": "/api/query"}
    assert (
        registry.get_sample_value(
            "nova_http_requests_total", {**labels, "method": "POST", "status": "401"}
        )
        == 2
    )
    assert registry.get_sample_value("nova_query_token_requests_total", labels) == 1
