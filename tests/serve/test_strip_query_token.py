"""``strip_query_token`` removes only the ``token`` parameter and keeps the rest byte for byte."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.serve.app import strip_query_token


@pytest.mark.parametrize(
    ("raw", "expected", "found"),
    [
        (b"", b"", False),
        (b"limit=5", b"limit=5", False),
        (b"tokens=1&mytoken=2", b"tokens=1&mytoken=2", False),
        (b"token=abc", b"", True),
        (b"token=abc&limit=5", b"limit=5", True),
        (b"q=a%20b&token=x&x=%2B", b"q=a%20b&x=%2B", True),
        (b"t%6Fken=abc&limit=5", b"limit=5", True),  # percent-encoded key
        (b"token&limit=5", b"limit=5", True),  # no value
        (b"token=a&token=b", b"", True),  # repeated
        (b"ticket=t1&token=a", b"ticket=t1", True),
    ],
)
def test_strip_query_token(raw: bytes, expected: bytes, found: bool) -> None:
    assert strip_query_token(raw) == (expected, found)


def test_a_page_link_keeps_its_token_through_the_static_redirect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``/dashboard?token=`` is served by the static mount: its trailing-slash redirect
    must keep the token, which the browser app reads (and then sends as a header)."""
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    site = tmp_path / "site"
    (site / "dashboard").mkdir(parents=True)
    (site / "dashboard" / "index.html").write_text("<html></html>")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    app = create_app(
        token="page-link-secret",
        capsule_dir=tmp_path / "runs",
        db_path=tmp_path / "r.db",
        static_dir=site,
    )
    client = TestClient(app, base_url="http://127.0.0.1:4321")
    res = client.get("/dashboard?token=page-link-secret&tab=runs", follow_redirects=False)
    assert res.status_code in (301, 307, 308), res.status_code
    assert "token=page-link-secret" in res.headers["location"]
    assert "tab=runs" in res.headers["location"]
    # An API route still refuses the query form.
    api = client.get("/api/stats?token=page-link-secret")
    assert api.status_code == 401
