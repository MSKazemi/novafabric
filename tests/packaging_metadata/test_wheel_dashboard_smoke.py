"""An installed wheel serves the dashboard, with every file its pages load.

The browser tests run on the source tree, so they cannot see a dashboard file that the wheel
lacks. This file covers:

* the check (``scripts/smoke_wheel_dashboard.py``), against a stand-in ``nova`` executable:
  each way a broken install shows up fails;
* that it reaches the script files of the dashboard as committed;
* the wiring in CI.

Not covered here (needs a runner): building and installing the real wheel.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
STATIC = REPO / "src" / "novafabric" / "serve" / "static"
VERSION = "9.8.7"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "smoke_wheel_dashboard", REPO / "scripts" / "smoke_wheel_dashboard.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


smoke = _load()

PAGE = '<html><link href="/_astro/a.css"><astro-island component-url="/_astro/app.js"></html>'
SITE: dict[str, tuple[str, str]] = {
    "/dashboard/": ("text/html", PAGE),
    "/topology/": ("text/html", '<html><script src="/topology/assets/t.js"></script></html>'),
    "/_astro/a.css": ("text/css", "@font-face{src:url(/_astro/f.woff2)}"),
    "/_astro/f.woff2": ("font/woff2", "font"),
    "/_astro/app.js": (
        "text/javascript",
        f'const v="{VERSION}",d=["_astro/lazy.js"];import"./dep.js"',
    ),
    "/_astro/dep.js": ("text/javascript", "export{}"),
    "/_astro/lazy.js": ("text/javascript", "export{}"),
    "/topology/assets/t.js": ("text/javascript", "1"),
}

# A ``nova`` that behaves like a healthy install. Each test breaks one behaviour.
FAKE_NOVA = """\
#!{python}
import http.server, json, os, pathlib, sys
cfg = json.loads({config!r})
command = sys.argv[1]
if command == "capture":
    pathlib.Path(os.environ["NOVAFABRIC_CAPSULE_DIR"], "run-1").mkdir(parents=True)
    sys.exit(0)
leaked = sorted(k for k in os.environ if k.startswith("NOVAFABRIC_"))
if leaked != ["NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_HOME"]:
    sys.exit("ambient NovaFabric settings reached the smoke: %s" % leaked)
if cfg["exit"]:
    print("The serve extra is not installed.")
    sys.exit(cfg["exit"])
home = pathlib.Path(os.environ["NOVAFABRIC_HOME"])
home.mkdir(parents=True, exist_ok=True)
(home / ".serve-token").write_text("tok")

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        status, kind, body = 404, "text/html", "<html>not found</html>"
        if self.path in cfg["site"]:
            status, (kind, body) = 200, cfg["site"][self.path]
        elif self.path == "/api/health":
            status, kind, body = 200, "application/json", json.dumps(cfg["health"])
        elif self.path == "/api/runs":
            signed_in = self.headers.get("Authorization") == "Bearer tok"
            status = 200 if signed_in or cfg["open"] else 401
            kind, body = "application/json", json.dumps(cfg["runs"])
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body.encode())

port = int(sys.argv[sys.argv.index("--port") + 1])
http.server.HTTPServer(("127.0.0.1", port), Handler).serve_forever()
"""


def _install(tmp_path: Path, **changes: Any) -> dict[str, Any]:
    """A stand-in venv; returns the arguments of :func:`smoke.run_smoke`."""
    config = {
        "site": SITE,
        "health": {"ok": True, "version": VERSION},
        "runs": {"runs": [{"run_id": "run-1"}]},
        "open": False,
        "exit": 0,
        **changes,
    }
    prefix = tmp_path / "venv"
    nova = prefix / "bin" / "nova"
    nova.parent.mkdir(parents=True)
    nova.write_text(
        FAKE_NOVA.format(python=sys.executable, config=json.dumps(config)), encoding="utf-8"
    )
    nova.chmod(0o755)
    package = prefix / "lib" / "site-packages" / "novafabric"
    static = package / "serve" / "static"
    static.mkdir(parents=True)
    (static / "index.html").write_bytes(b"<html>")
    (package / "serve" / "static-manifest.json").write_text(
        json.dumps({"format_version": 1, "files": {"index.html": {
            "size": 6, "sha256": hashlib.sha256(b"<html>").hexdigest()}}}),
        encoding="utf-8",
    )
    return {"prefix": prefix, "package_dir": package, "installed_version": VERSION}


def _without(path: str) -> dict[str, tuple[str, str]]:
    return {k: v for k, v in SITE.items() if k != path}


def test_a_healthy_install_passes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A developer's or runner's own settings must not reach the smoke.
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "live"))
    monkeypatch.setenv("NOVAFABRIC_SERVE_TOKEN", "ambient")
    assert smoke.run_smoke(**_install(tmp_path)) == len(SITE)
    assert not (tmp_path / "live").exists()


@pytest.mark.parametrize("path", sorted(SITE))
def test_a_file_the_wheel_lacks_fails(tmp_path: Path, path: str) -> None:
    with pytest.raises(smoke.SmokeError, match=path):
        smoke.run_smoke(**_install(tmp_path, site=_without(path)))


@pytest.mark.parametrize(
    ("broken", "says"),
    [
        ({"site": {**SITE, "/_astro/lazy.js": ("text/html", "<html>")}}, "/_astro/lazy.js"),
        ({"site": {**SITE, "/_astro/lazy.js": ("text/javascript", "")}}, "/_astro/lazy.js"),
        ({"site": {**SITE, "/dashboard/": ("text/html", "<html></html>")}}, "loads no file"),
        ({"health": {"ok": True, "version": "9.8.6"}}, "9.8.6"),
        (
            {"site": {**SITE, "/_astro/app.js": (
                "text/javascript", 'const v="9.8.6",d=["_astro/lazy.js"];import"./dep.js"'
            )}},
            "names release 9.8.7",
        ),
        ({"runs": {"runs": []}}, "run-1"),
        ({"open": True}, "without a token"),
        ({"exit": 1}, "serve extra is not installed"),
    ],
    ids=[
        "html-for-script", "empty-file", "no-scripts", "version", "bundle-of-another-release",
        "no-run", "open", "no-extra",
    ],
)
def test_an_install_that_does_not_work_fails(
    tmp_path: Path, broken: dict[str, Any], says: str
) -> None:
    with pytest.raises(smoke.SmokeError, match=says):
        smoke.run_smoke(**_install(tmp_path, **broken))


@pytest.mark.parametrize(
    ("damage", "says"),
    [
        (lambda s: (s / "static" / "index.html").unlink(), "missing: index.html"),
        (lambda s: (s / "static" / "old.js").write_bytes(b"1"), "not in the manifest: old.js"),
        (lambda s: (s / "static" / "index.html").write_bytes(b"<HTML>"), "changed: index.html"),
        (lambda s: (s / "static-manifest.json").unlink(), "static-manifest.json"),
        (lambda s: (s / "static-manifest.json").write_text("{}"), "static-manifest.json"),
    ],
    ids=["missing", "extra", "changed", "no-manifest", "unreadable-manifest"],
)
def test_static_files_that_are_not_the_built_ones_fail(
    tmp_path: Path, damage: Any, says: str
) -> None:
    args = _install(tmp_path)
    damage(args["package_dir"] / "serve")

    with pytest.raises(smoke.SmokeError, match=says):
        smoke.run_smoke(**args)


def test_the_committed_files_match_the_committed_manifest() -> None:
    smoke.check_static_manifest(REPO / "src" / "novafabric")


def test_a_package_imported_from_outside_the_venv_fails(tmp_path: Path) -> None:
    args = _install(tmp_path) | {"package_dir": REPO / "src" / "novafabric"}
    with pytest.raises(smoke.SmokeError, match="not installed"):
        smoke.run_smoke(**args)


def test_the_check_reaches_the_script_files_of_the_committed_dashboard() -> None:
    kinds = {
        ".js": "text/javascript",
        ".css": "text/css",
        ".html": "text/html",
        ".svg": "image/svg+xml",
    }

    def fetch(path: str) -> tuple[int, str, bytes]:
        file = STATIC / path.lstrip("/")
        file = file / "index.html" if path.endswith("/") else file
        if not file.is_file():
            return 404, "text/html", b""
        return 200, kinds.get(file.suffix, "application/octet-stream"), file.read_bytes()

    reached = smoke.check_pages(fetch)
    scripts = {"/" + f.relative_to(STATIC).as_posix() for f in STATIC.rglob("*.js")}
    # A bundler that writes its imports in another way would leave files out silently.
    assert scripts and scripts - reached == set()


def test_ci_checks_the_dashboard_of_an_installed_wheel_without_a_network() -> None:
    path = REPO / ".github" / "workflows" / "ci.yml"
    job = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]["golden-capsule"]
    (step,) = [s for s in job["steps"] if "smoke_wheel_dashboard.py" in str(s.get("run"))]
    assert not step.get("continue-on-error") and not step.get("if")
    run = step["run"]
    assert "[serve]" in run and '-c "$RUNNER_TEMP/constraints.txt"' in run
    assert "loopback_only.sh" in run
    assert "golden-venv" not in run, "the serve extra must not change the oracles' venv"
