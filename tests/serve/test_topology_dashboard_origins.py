"""The topology viewer takes a handed token only from where a dashboard can be.

The viewer (``packages/nova-dashboard``) checks the sender's origin against a list
of its own, because the window that opens it must not be able to choose it. That
list is this server's CORS list: a dashboard on any other origin cannot connect to
it at all. The two are written in two languages, so this pins them together.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.middleware.cors import CORSMiddleware

from novafabric.serve.app import create_app

_VIEWER = (
    Path(__file__).resolve().parents[2]
    / "packages/nova-dashboard/src/auth/serveToken.ts"
)


def test_the_viewer_lists_the_origins_cors_allows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SERVE_DEV_CORS", "1")
    app = create_app(capsule_dir=tmp_path, token="t")
    (cors,) = [m for m in app.user_middleware if m.cls is CORSMiddleware]
    declared = re.search(
        r"DASHBOARD_ORIGINS\b[^=]*=\s*\[(.*?)\]",
        _VIEWER.read_text(encoding="utf-8"),
        re.DOTALL,
    )
    assert declared is not None, "the viewer no longer declares DASHBOARD_ORIGINS"
    assert sorted(re.findall(r'"([^"]+)"', declared.group(1))) == sorted(
        cors.kwargs["allow_origins"]
    )
