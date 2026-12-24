"""No proxy example we ship, and neither of our servers, compresses API answers.

An ``/api`` answer can hold a captured secret beside text somebody else wrote.
Compressed together, the answer gets shorter when that text repeats the secret,
so its length gives the secret away to whoever can add text and see the traffic.
Files the dashboard is built from hold neither, and may be compressed.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SHIPPED = ("deploy", "docs", "examples", "integrations")
#: Content-hashed build output: no captured content, no caller's text.
STATIC = ("/_astro/", "/topology/assets/")

_FENCE = re.compile(r"^\s*```[^\n]*\n(.*?)^\s*```", re.M | re.S)
#: Switches that compress whatever a proxy, ingress or CDN passes on.
_SWITCHES = re.compile(
    r"""^\s*(?:gzip|brotli|zstd)\s+on\b                             # nginx
      | ^\s*(?:gzip|brotli|zstd)_types\b
      | (?:use|enable)-(?:gzip|brotli)["']?\s*:\s*["']?true         # ingress-nginx
      | ^\s*compress\s*:\s*(?:\{\s*\}|true)                         # Traefik
      | \.compress["']?\s*[:=]\s*["']?true
      | ^\s*compression\s+(?:algo|type)\b                           # HAProxy
      | compression_?mode["']?\s*[:=]\s*["']?AUTOMATIC              # Google Cloud CDN
      | ^\s*compress\s*=\s*true                                     # CloudFront
    """,
    re.M | re.X | re.I,
)
_CADDY_ENCODE = re.compile(r"^[ \t]*encode\b[ \t]*([^\n]*)", re.M)


def _caddy_problems(text: str) -> list[str]:
    problems = []
    for found in _CADDY_ENCODE.finditer(text):
        matcher = (found[1].split() or [""])[0]
        if matcher.startswith("@"):
            named = re.search(rf"^[ \t]*{re.escape(matcher)}[ \t]+path[ \t]+([^\n{{]+)$", text, re.M)
            paths = named[1].split() if named else []
        else:
            paths = [matcher] if matcher.startswith("/") else []
        if not paths or not all(path.startswith(STATIC) for path in paths):
            problems.append(found[0].strip())
    return problems


def _problems(text: str) -> list[str]:
    return [found[0].strip() for found in _SWITCHES.finditer(text)] + _caddy_problems(text)


def _shipped() -> Iterator[tuple[str, str]]:
    """Every shipped text file; of a Markdown page, its code blocks."""
    for top in SHIPPED:
        for path in sorted((REPO / top).rglob("*")):
            rel = path.relative_to(REPO)
            if any(p.startswith(".") or p == "node_modules" for p in rel.parts) or not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            if path.suffix == ".md":
                text = "\n".join(_FENCE.findall(text))
            yield str(rel), text


def test_no_shipped_example_compresses_api_answers() -> None:
    files = dict(_shipped())
    assert any("reverse_proxy" in text for text in files.values()), "no Caddy example was read"
    assert any("proxy_pass" in text for text in files.values()), "no nginx example was read"
    assert {rel: found for rel, text in files.items() if (found := _problems(text))} == {}


def test_every_nginx_site_turns_compression_off() -> None:
    """Debian's and Ubuntu's nginx.conf say ``gzip on`` for every site."""
    sites = {rel: text for rel, text in _shipped() if re.search(r"^\s*proxy_pass\s", text, re.M)}
    assert len(sites) >= 2
    assert [rel for rel, text in sites.items() if not re.search(r"^\s*gzip off;", text, re.M)] == []


@pytest.mark.parametrize(
    "example",
    [
        "example.org {\n\tencode zstd gzip\n\treverse_proxy 127.0.0.1:4321\n}\n",
        "example.org {\n\tencode\n}\n",
        "example.org {\n\tencode /api/* gzip\n}\n",
        "example.org {\n\t@some path /_astro/* /api/*\n\tencode @some gzip\n}\n",
        "example.org {\n\t@not not path /healthz\n\tencode @not gzip\n}\n",
        "server {\n    gzip on;\n}\n",
        "server {\n    gzip_types application/json;\n}\n",
        'data:\n  use-gzip: "true"\n',
        "spec:\n  compress: {}\n",
        "    compress = true\n",
        "    compression_mode = \"AUTOMATIC\"\n",
    ],
)
def test_an_example_that_compresses_api_answers_is_found(example: str) -> None:
    assert _problems(example)


def test_compressing_only_the_dashboard_files_is_allowed() -> None:
    assert _problems("x {\n\t@files path /_astro/* /topology/assets/*\n\tencode @files gzip\n}\n") == []


def test_the_dashboard_files_are_where_the_example_looks_for_them() -> None:
    static = REPO / "src/novafabric/serve/static"
    for prefix in STATIC:
        assert any((static / prefix.strip("/")).glob("*.js")), prefix


@pytest.mark.parametrize("module", ["serve", "server"])
def test_our_servers_do_not_compress_websocket_messages(module: str) -> None:
    """uvicorn does by default."""
    tree = ast.parse((REPO / f"src/novafabric/cli/{module}.py").read_text(encoding="utf-8"))
    runs = [
        {k.arg: ast.unparse(k.value) for k in node.keywords}
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "uvicorn.run"
    ]
    assert runs
    assert [run.get("ws_per_message_deflate") for run in runs] == ["False"] * len(runs)


def test_nova_serve_does_not_compress_an_answer(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    token = "test-token-" + "1234567890abcdef"
    app = create_app(token=token, capsule_dir=tmp_path / "capsules", db_path=tmp_path / "r.db")
    client = TestClient(app, base_url="http://127.0.0.1")
    answer = client.get(
        "/api/openapi.json",
        headers={"Authorization": f"Bearer {token}", "Accept-Encoding": "gzip, br, zstd, deflate"},
    )
    assert answer.status_code == 200
    assert len(answer.content) > 100_000
    assert "content-encoding" not in answer.headers


def test_nova_server_does_not_compress_an_answer(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig

    client = TestClient(create_app(ServerConfig(db_path=str(tmp_path / "s.db"))))
    answer = client.get("/openapi.json", headers={"Accept-Encoding": "gzip, br, zstd, deflate"})
    assert answer.status_code == 200
    assert len(answer.content) > 10_000
    assert "content-encoding" not in answer.headers
