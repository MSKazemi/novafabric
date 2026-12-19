"""``nova serve`` sends browser security headers on every response (review frontend-dashboard-01).

Defence in depth behind the ReportChart fix: no plugins or ``<base>`` hijack, no
framing (click-jacking), no MIME sniffing, and **no Referer** — the dashboard token
travels in ``?token=``, so any outbound link would otherwise hand it to the linked
site.

Issue #278 adds ``script-src``: ``'self'`` plus the SHA-256 hash of each inline
script in the HTML being served, never ``'unsafe-inline'``. The API docs page
(``/api/docs``) runs no script at all and loads nothing, so nothing on the dashboard
origin comes from another host (no Swagger UI from a CDN).
It also adds ``default-src 'self'`` and a loopback-only ``connect-src``, and serves
the topology viewer without ``'unsafe-eval'`` (only the run inspector's Ajv needs it).
"""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import patch

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import csp  # noqa: E402
from novafabric.serve.app import SECURITY_HEADERS, create_app  # noqa: E402

TOKEN = "test-token-security-headers-0123"
HOST = {"host": "127.0.0.1:4321"}
AUTH_HEADERS = {**HOST, "Authorization": f"Bearer {TOKEN}"}
CSP = "Content-Security-Policy"
SHIPPED_STATIC = Path(csp.__file__).parent / "static"

INLINE = "document.documentElement.dataset.ok = '1';"
PAGE = f"<!doctype html><html><head><script>{INLINE}</script></head><body></body></html>"


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    capsules = tmp_path / "runs"
    capsules.mkdir()
    return TestClient(create_app(token=TOKEN, capsule_dir=capsules, static_dir=None))


def _site(tmp_path: Path) -> Path:
    site = tmp_path / "site"
    (site / "dashboard").mkdir(parents=True)
    (site / "dashboard" / "index.html").write_text(PAGE, encoding="utf-8")
    return site


def _directives(policy: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for part in policy.split(";"):
        words = part.split()
        if words:
            out[words[0]] = words[1:]
    return out


def _assert_headers(headers: object) -> None:
    for name, value in SECURITY_HEADERS.items():
        if name == CSP:
            continue
        assert headers[name] == value, name  # type: ignore[index]
    policy = headers[CSP]  # type: ignore[index]
    for directive in csp.BASE_DIRECTIVES:
        assert directive in policy, directive
    directives = _directives(policy)
    assert directives["script-src"][0] == "'self'"
    assert "'unsafe-inline'" not in directives["script-src"]
    assert directives["default-src"] == ["'self'"]
    assert directives["connect-src"] == list(csp.CONNECT_SOURCES)


def test_api_responses_carry_the_security_headers(client: TestClient) -> None:
    res = client.get("/api/runs", headers=AUTH_HEADERS)
    assert res.status_code == 200
    _assert_headers(res.headers)


def test_refusals_carry_them_too(client: TestClient) -> None:
    _assert_headers(client.get("/api/runs", headers=HOST).headers)  # 401
    _assert_headers(client.get("/api/runs", headers={"host": "evil.example"}).headers)  # host guard


def test_the_policy_closes_framing_plugins_base_and_referrer() -> None:
    base = SECURITY_HEADERS[CSP]
    for directive in ("object-src 'none'", "base-uri 'none'", "frame-ancestors 'none'"):
        assert directive in base
    assert SECURITY_HEADERS["Referrer-Policy"] == "no-referrer"
    assert SECURITY_HEADERS["X-Content-Type-Options"] == "nosniff"
    assert SECURITY_HEADERS["X-Frame-Options"] == "DENY"


#: An element that makes the browser load (or run) something from another host.
#: ``<a href>`` is a link a person follows, not a load, so it is not matched.
_EXTERNAL_LOAD = re.compile(
    r"<(?!link\b[^>]*\brel=[\"']canonical)"  # names the page's address; loads nothing
    r"(?:script|link|img|iframe|frame|source|embed|object|video|audio)\b[^>]*?"
    r"\s(?:src|href|data)\s*=\s*[\"']?\s*(?:https?:)?//",
    re.IGNORECASE,
)


def test_the_external_load_pattern_catches_what_it_must() -> None:
    for sample in (
        '<script src="https://cdn.example.org/x.js"></script>',
        "<link rel='stylesheet' href='//cdn.example.org/x.css'>",
        '<img alt="" src=http://example.org/favicon.png>',
    ):
        assert _EXTERNAL_LOAD.search(sample), sample
    for sample in (
        '<a href="https://example.org/">docs</a>',
        '<script type="module" src="/_astro/x.js"></script>',
        '<link rel="icon" href="/favicon.svg">',
        '<link rel="canonical" href="https://example.org/dashboard/">',
    ):
        assert not _EXTERNAL_LOAD.search(sample), sample


def test_the_api_docs_page_loads_nothing_and_runs_no_script(client: TestClient) -> None:
    res = client.get("/api/docs", headers=HOST)  # public: no token
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/html")
    assert not _EXTERNAL_LOAD.search(res.text)
    assert "<script" not in res.text.lower()
    assert 'href="/api/openapi.json"' in res.text
    directives = _directives(res.headers[CSP])
    assert directives["script-src"] == ["'none'"]
    assert directives["default-src"] == ["'none'"]
    for directive in csp.BASE_DIRECTIVES:
        assert directive in res.headers[CSP], directive
    assert res.headers["Referrer-Policy"] == "no-referrer"


def test_swagger_ui_and_redoc_are_not_mounted(client: TestClient) -> None:
    # FastAPI's own docs pages load their script from a CDN by default.
    app = client.app
    assert app.docs_url is None  # type: ignore[attr-defined]
    assert app.redoc_url is None  # type: ignore[attr-defined]
    res = client.get("/docs/oauth2-redirect", headers=AUTH_HEADERS)
    assert res.status_code == 404
    assert "script-src" in res.headers[CSP]


def test_no_page_of_the_shipped_bundle_loads_from_another_host() -> None:
    if not SHIPPED_STATIC.is_dir():
        pytest.skip("dashboard bundle not built in this checkout")
    pages = sorted(SHIPPED_STATIC.rglob("*.html"))
    assert pages, "the shipped bundle has no HTML"
    offenders = [
        f"{page.relative_to(SHIPPED_STATIC).as_posix()}: {match.group(0)}"
        for page in pages
        for match in _EXTERNAL_LOAD.finditer(page.read_text(encoding="utf-8"))
    ]
    assert offenders == []


def test_an_inline_script_is_allowed_by_its_hash_not_by_unsafe_inline(tmp_path: Path) -> None:
    capsules = tmp_path / "runs"
    capsules.mkdir()
    app = create_app(token=TOKEN, capsule_dir=capsules, static_dir=_site(tmp_path))
    res = TestClient(app).get("/dashboard/", headers=HOST)
    assert res.status_code == 200
    scripts = _directives(res.headers[CSP])["script-src"]
    assert f"'{csp.script_hash(INLINE)}'" in scripts
    assert "'unsafe-inline'" not in scripts
    assert "'self'" in scripts
    _assert_headers(res.headers)


def test_a_caller_mounted_site_is_hashed_through_csp_static_dir(tmp_path: Path) -> None:
    # `nova serve` mounts the site after create_app returns; the hashes must still be there.
    capsules = tmp_path / "runs"
    capsules.mkdir()
    site = _site(tmp_path)
    app = create_app(
        token=TOKEN,
        capsule_dir=capsules,
        static_dir=None,
        static_mounted_by_caller=True,
        csp_static_dir=site,
    )
    res = TestClient(app).get("/api/runs", headers=AUTH_HEADERS)
    assert f"'{csp.script_hash(INLINE)}'" in res.headers[CSP]


def test_connect_src_is_this_origin_and_loopback_only() -> None:
    sources = _directives(csp.build_content_security_policy(()))["connect-src"]
    assert sources[0] == "'self'"
    for scheme in ("http", "https", "ws", "wss"):
        for host in ("127.0.0.1", "localhost"):
            assert f"{scheme}://{host}:*" in sources
    # Nothing that would let a page reach an arbitrary host.
    for source in sources[1:]:
        assert re.fullmatch(r"(https?|wss?)://(127\.0\.0\.1|localhost):\*", source), source


def test_every_fetch_directive_is_set_so_none_falls_back_open() -> None:
    directives = _directives(csp.build_content_security_policy(()))
    assert directives["default-src"] == ["'self'"]
    assert directives["style-src"] == ["'self'", "'unsafe-inline'"]
    assert directives["img-src"] == ["'self'", "data:", "blob:"]
    assert directives["font-src"] == ["'self'", "data:"]
    assert directives["worker-src"] == ["'self'"]
    for name, sources in directives.items():
        assert "*" not in sources, name
        assert "https:" not in sources and "http:" not in sources, name


def test_eval_is_allowed_only_off_the_topology_viewer() -> None:
    with_eval = _directives(csp.build_content_security_policy(()))["script-src"]
    without = _directives(csp.build_content_security_policy((), allow_eval=False))["script-src"]
    assert "'unsafe-eval'" in with_eval
    assert "'unsafe-eval'" not in without
    assert csp.eval_free_path("/topology/")
    assert csp.eval_free_path("/topology/assets/fa2-worker.js")
    for path in ("/dashboard/", "/", "/api/runs", "/topologyx/", "/dashboard/topology/"):
        assert not csp.eval_free_path(path), path


def test_the_topology_viewer_is_served_without_unsafe_eval(tmp_path: Path) -> None:
    capsules = tmp_path / "runs"
    capsules.mkdir()
    site = _site(tmp_path)
    (site / "topology").mkdir()
    (site / "topology" / "index.html").write_text(PAGE, encoding="utf-8")
    client = TestClient(create_app(token=TOKEN, capsule_dir=capsules, static_dir=site))
    viewer = client.get("/topology/", headers=HOST)
    dashboard = client.get("/dashboard/", headers=HOST)
    assert viewer.status_code == dashboard.status_code == 200
    viewer_scripts = _directives(viewer.headers[CSP])["script-src"]
    assert "'unsafe-eval'" not in viewer_scripts
    assert f"'{csp.script_hash(INLINE)}'" in viewer_scripts
    assert "'unsafe-eval'" in _directives(dashboard.headers[CSP])["script-src"]
    _assert_headers(viewer.headers)


#: A call of ``eval`` or the ``Function`` constructor: bare (``eval(``, ``Function(``,
#: ``new Function(``), through a global (``window.``/``globalThis.``/``self.``), or the
#: indirect ``(0, eval)(``; not a method or identifier that merely ends in "Function".
_EVAL_CALL = re.compile(
    r"(?:(?<![\w$.])|(?<=\bwindow\.)|(?<=\bglobalThis\.)|(?<=\bself\.))"
    r"(?:eval|Function)\s*\("
    r"|\(\s*0\s*,\s*(?:window\.|globalThis\.|self\.)?eval\s*\)\s*\("
)

#: Strings only Ajv's own build contains (its meta-schema reference and two of its
#: internal error messages), so the eval caller is identified as Ajv, not as any chunk
#: that happens to mention "ajv".
_AJV_MARKERS = (
    "ajv-validator/ajv/master/lib/refs/data.json",
    "ajv implementation error",
    "schema with key or id",
)


def test_the_eval_pattern_catches_every_spelling() -> None:
    for sample in (
        "eval(x)",
        "new Function('a', b)",
        "Function(`${a}`, b)(this)",
        "window.eval(x)",
        "globalThis.eval (x)",
        "self.eval(x)",
        "(0,eval)(x)",
        "( 0 , eval ) (x)",
        "(0, globalThis.eval)(x)",
        "globalThis.Function(a)",
        "window.Function(a)",
        "x=new globalThis.Function(a)",
    ):
        assert _EVAL_CALL.search(sample), sample
    for sample in (
        "isFunction(x)",
        "o.normalizationFunction(e)",
        "obj.eval(x)",
        "evaluate(x)",
        "zoomToSizeRatioFunction(t)",
        "typeof x === 'function'",
    ):
        assert not _EVAL_CALL.search(sample), sample


def test_the_shipped_bundle_needs_eval_only_for_ajv() -> None:
    # 'unsafe-eval' is justified by Ajv alone, and the viewer is served without it: a new
    # eval/Function user in the dashboard, or any in the viewer, must fail here first.
    if not SHIPPED_STATIC.is_dir():
        pytest.skip("dashboard bundle not built in this checkout")
    users = {
        path.relative_to(SHIPPED_STATIC).as_posix(): path.read_text(
            encoding="utf-8", errors="replace"
        )
        for path in sorted(SHIPPED_STATIC.rglob("*.js"))
    }
    assert users, "the shipped bundle has no scripts"
    callers = {rel: text for rel, text in users.items() if _EVAL_CALL.search(text)}
    assert callers, "no eval/Function caller found: drop 'unsafe-eval' or fix the pattern"
    assert not [rel for rel in callers if csp.eval_free_path("/" + rel)], callers.keys()
    not_ajv = [rel for rel, text in callers.items() if not all(m in text for m in _AJV_MARKERS)]
    assert not_ajv == [], "an eval/Function caller that is not Ajv's build"


#: Hosts that serve scripts, styles or fonts to other sites. The viewer must not load
#: from any of them: it has to work offline, and its policy refuses them.
_CDN_HOSTS = (
    "cdn.jsdelivr.net",
    "unpkg.com",
    "cdnjs.cloudflare.com",
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    "esm.sh",
    "cdn.skypack.dev",
)

#: An absolute URL whose path names a font, script, style, image, model or data file.
_REMOTE_ASSET = re.compile(
    r"(?:https?:)?//[A-Za-z0-9.-]+(?::\d+)?/[^\s\"'`)<>]*?"
    r"\.(?:woff2?|ttf|otf|eot|m?js|css|json|wasm|png|jpe?g|gif|webp|svg|hdr|exr|glb|gltf|ktx2)\b",
    re.IGNORECASE,
)


def test_the_shipped_topology_viewer_loads_nothing_from_another_host() -> None:
    # The 3D view's text renderer used to fetch its font from a public CDN. The viewer
    # now bundles the font and its build points the renderer's fallback at /topology/.
    viewer = SHIPPED_STATIC / "topology"
    if not viewer.is_dir():
        pytest.skip("topology viewer bundle not built in this checkout")
    files = sorted(p for p in viewer.rglob("*") if p.suffix in {".js", ".html", ".css"})
    assert files, "the shipped viewer has no scripts"
    offenders: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        rel = path.relative_to(SHIPPED_STATIC).as_posix()
        offenders += [f"{rel}: {host}" for host in _CDN_HOSTS if host in text]
        offenders += [f"{rel}: {m.group(0)}" for m in _REMOTE_ASSET.finditer(text)]
    assert offenders == []
    fonts = sorted(p.name for p in (viewer / "assets").glob("*.woff"))
    assert fonts, "the 3D view's label font is not bundled"


def test_the_remote_asset_pattern_catches_what_it_must() -> None:
    for sample in (
        "https://cdn.example.org/fonts/Roboto.woff",
        '"//fonts.example.com/a.woff2"',
        "fetch(`https://x.example/lib/a.min.js`)",
        "http://127.0.0.1:9/env/studio.hdr",
    ):
        assert _REMOTE_ASSET.search(sample), sample
    for sample in (
        "http://www.w3.org/2000/svg",
        "https://react.dev/errors/",
        "/topology/assets/font.woff",
        "https://github.com/pmndrs/react-three-fiber#readme",
    ):
        assert not _REMOTE_ASSET.search(sample), sample


# ---------- the hashing itself ----------


def test_script_hash_matches_the_browser_definition() -> None:
    # sha256 over the UTF-8 text, base64; CRLF counts as LF (HTML parser normalisation).
    assert csp.script_hash("alert(1)") == "sha256-bhHHL3z2vDgxUt0W3dWQOrprscmda2Y5pLsLg4GF+pI="
    assert csp.script_hash("a;\r\nb;") == csp.script_hash("a;\nb;")


def test_scripts_with_src_and_empty_scripts_are_not_hashed() -> None:
    html = (
        '<script type="module" src="/_astro/x.js"></script>'
        "<script></script>"
        "<SCRIPT>one()</SCRIPT >"
        '<script type="module">two()</script>'
    )
    assert csp.inline_script_hashes_in_html(html) == {
        csp.script_hash("one()"),
        csp.script_hash("two()"),
    }


def test_no_static_dir_gives_self_only(tmp_path: Path) -> None:
    for missing in (None, tmp_path / "absent"):
        policy = csp.dashboard_content_security_policy(missing)
        assert "script-src 'self' 'unsafe-eval'; " in policy
        assert "sha256-" not in policy


def test_oversized_html_is_skipped_and_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = _site(tmp_path)
    monkeypatch.setattr(csp, "MAX_HTML_BYTES", 10)
    assert csp.inline_script_hashes(site) == ()


def test_every_inline_script_in_the_shipped_bundle_is_allowed() -> None:
    # The wheel's own dashboard: a policy that missed one of its inline scripts would
    # blank the page in the browser while every API test stays green.
    if not SHIPPED_STATIC.is_dir():
        pytest.skip("dashboard bundle not built in this checkout")
    policy = csp.dashboard_content_security_policy(SHIPPED_STATIC)
    allowed = set(_directives(policy)["script-src"])
    pages = sorted(SHIPPED_STATIC.rglob("*.html"))
    assert pages, "the shipped bundle has no HTML"
    for page in pages:
        html = page.read_text(encoding="utf-8")
        for match in re.finditer(r"<script\b([^>]*)>(.*?)</script\s*>", html, re.I | re.S):
            attrs, body = match.group(1), match.group(2)
            if "src=" in attrs or not body:
                continue
            assert f"'{csp.script_hash(body)}'" in allowed, page
    assert "'unsafe-inline'" not in allowed


def test_nova_serve_sends_the_hashes_of_the_site_it_mounts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("uvicorn")
    from typer.testing import CliRunner  # noqa: PLC0415

    from novafabric.cli.main import app as nova_app  # noqa: PLC0415

    if not SHIPPED_STATIC.is_dir():
        pytest.skip("dashboard bundle not built in this checkout")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    caps = tmp_path / "runs"
    caps.mkdir()
    with patch("uvicorn.run") as run:
        result = CliRunner().invoke(
            nova_app,
            ["serve", "--experimental", "--capsule-dir", str(caps), "--no-browser"],
        )
    assert result.exit_code == 0, result.output
    served = run.call_args.args[0]
    res = TestClient(served).get("/dashboard/", headers=HOST)
    assert res.status_code == 200
    assert res.headers[CSP] == csp.dashboard_content_security_policy(SHIPPED_STATIC)
    assert "sha256-" in res.headers[CSP]
