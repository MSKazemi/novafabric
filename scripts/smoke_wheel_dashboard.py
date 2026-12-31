#!/usr/bin/env python3
"""Start the dashboard of an installed wheel and request every file its pages load.

The browser tests run on the source tree, so they cannot see a dashboard file that the wheel
lacks. Run this with the interpreter of a clean venv that holds the wheel and its ``serve``
extra. It exits 1 unless:

* the package was installed into that venv;
* its dashboard files are exactly those of ``serve/static-manifest.json``, which the build wrote;
* ``nova capture`` works and ``nova serve`` then answers with the installed version;
* the dashboard's scripts were built for that version ("About this console" shows it);
* the dashboard and topology pages, and every script, style and font that they or their
  scripts name, are served;
* the captured run is listed with the server's token, and nothing is listed without one.

Stdlib only, loopback only, all files in a temporary directory. It does not run the scripts:
the browser tests do that on the source tree. CI calls it; see docs/release-process.md.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from urllib.parse import urljoin

PAGES = ("/dashboard/", "/topology/")
START_SECONDS = 120.0
#: A quoted or ``url(...)`` path of a file that a page, style or script loads. The bundler
#: writes ``/_astro/x``, ``/topology/assets/x`` and ``./x``, and ``_astro/x`` (from the root)
#: in its list of files to load later.
_REFERENCE = re.compile(
    r"""["'(`]((?:\./|/|_astro/)[\w./-]+\.(?:js|css|woff2?|svg|wasm))["')`]"""
)
_CONTENT_TYPE = {".js": "javascript", ".css": "css", ".svg": "svg"}

#: path -> (status, content type, body)
Fetch = Callable[[str], tuple[int, str, bytes]]


class SmokeError(Exception):
    """The installed wheel does not serve a working dashboard."""


def check_pages(fetch: Fetch) -> set[str]:
    """Request :data:`PAGES` and all they load; return the paths, or raise on a bad one."""
    reached: set[str] = set(PAGES)
    waiting = list(PAGES)
    while waiting:
        path = waiting.pop()
        status, content_type, body = fetch(path)
        if status != 200 or not body:
            raise SmokeError(f"{path} answered {status} with {len(body)} bytes")
        expected = _CONTENT_TYPE.get(Path(path).suffix, "html" if path in PAGES else "")
        if expected not in content_type:
            raise SmokeError(f"{path} was served as {content_type!r}")
        if path not in PAGES and not path.endswith((".js", ".css")):
            continue
        found = set()
        for name in _REFERENCE.findall(body.decode("utf-8", "replace")):
            found.add(urljoin(path, "/" + name if name.startswith("_astro/") else name))
        if path in PAGES and not any(name.endswith(".js") for name in found):
            raise SmokeError(f"{path} loads no file of the dashboard's scripts")
        waiting += sorted(found - reached)
        reached |= found
    return reached


def check_release(scripts: Iterable[bytes], version: str) -> None:
    """Raise unless a script holds *version* as a whole string, where the build puts it."""
    literal = re.compile(rb"""(["'`])""" + re.escape(version.encode()) + rb"""\1""")
    if not any(literal.search(body) for body in scripts):
        raise SmokeError(
            f"no script of the dashboard names release {version}: "
            "it was built for another release"
        )


def check_static_manifest(package_dir: Path) -> None:
    """Raise unless the dashboard files of *package_dir* are exactly the built ones."""
    serve = package_dir / "serve"
    try:
        document = json.loads((serve / "static-manifest.json").read_text(encoding="utf-8"))
        listed = dict(document["files"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SmokeError(f"serve/static-manifest.json cannot be read: {exc!r}") from None
    static = serve / "static"
    found = {
        p.relative_to(static).as_posix(): {
            "size": p.stat().st_size,
            "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
        }
        for p in static.rglob("*")
        if p.is_file()
    }
    problems = [
        f"{what}: {', '.join(sorted(names)[:10])}"
        for what, names in (
            ("missing", listed.keys() - found.keys()),
            ("not in the manifest", found.keys() - listed.keys()),
            ("changed", {n for n in listed.keys() & found.keys() if listed[n] != found[n]}),
        )
        if names
    ]
    if problems:
        raise SmokeError("the dashboard files are not the built ones; " + "; ".join(problems))


def _get(url: str, token: str | None = None) -> tuple[int, str, bytes]:
    request = urllib.request.Request(url)  # noqa: S310 - always http://127.0.0.1
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    # No proxy from the environment: the address is this machine.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=30) as answer:
            return answer.status, answer.headers.get("Content-Type", ""), answer.read()
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.headers.get("Content-Type", ""), exc.read()


@contextlib.contextmanager
def _served(nova: Path, work: Path, env: dict[str, str]) -> Iterator[str]:
    """``nova serve`` on a free port; yields its address once it answers."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    log = work / "serve.log"
    argv = [str(nova), "serve", "--experimental", "--no-browser", "--port", str(port)]
    with log.open("wb") as out:
        server = subprocess.Popen(  # noqa: S603 - the venv's own nova with fixed arguments
            argv, cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=out
        )
    try:
        deadline = time.monotonic() + START_SECONDS
        while True:
            if server.poll() is not None:
                raise SmokeError(f"nova serve exited {server.returncode}:\n{log.read_text()}")
            with contextlib.suppress(OSError):
                _get(base + "/api/health")
                break
            if time.monotonic() > deadline:
                raise SmokeError(f"nova serve did not answer in {START_SECONDS:.0f} s")
            time.sleep(0.2)
        yield base
    finally:
        server.terminate()
        try:
            server.wait(timeout=30)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


def _json(answer: tuple[int, str, bytes], what: str) -> dict[str, object]:
    status, _, body = answer
    if status != 200:
        raise SmokeError(f"{what} answered {status}")
    parsed = json.loads(body)
    if not isinstance(parsed, dict):
        raise SmokeError(f"{what} did not answer an object")
    return parsed


def run_smoke(*, prefix: Path, package_dir: Path, installed_version: str) -> int:
    """Check the install in the venv at *prefix*; the number of files requested."""
    if not package_dir.is_relative_to(prefix):
        raise SmokeError(f"{package_dir} is not installed in {prefix}: a source tree was imported")
    check_static_manifest(package_dir)
    nova = prefix / "bin" / "nova"
    with tempfile.TemporaryDirectory(prefix="nova-dashboard-smoke-") as tmp:
        work = Path(tmp)
        home, capsules = work / "home", work / "capsules"
        # Nothing of the caller's own NovaFabric settings, and nothing written outside `work`.
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("NOVAFABRIC_", "NOVA_", "XDG_"))
        }
        env.update(HOME=tmp, NOVAFABRIC_HOME=str(home), NOVAFABRIC_CAPSULE_DIR=str(capsules))
        python = str(prefix / "bin" / "python")
        capture = subprocess.run(  # noqa: S603 - the venv's own nova with fixed arguments
            [str(nova), "capture", python, "-c", "print('dashboard smoke')"],
            cwd=work, env=env, capture_output=True, text=True, timeout=300,
        )
        runs = sorted(p.name for p in capsules.glob("*") if p.is_dir())
        if capture.returncode != 0 or len(runs) != 1:
            raise SmokeError(
                f"nova capture exited {capture.returncode} and wrote {len(runs)} capsules:\n"
                f"{capture.stdout}{capture.stderr}"
            )
        with _served(nova, work, env) as base:
            version = _json(_get(base + "/api/health"), "/api/health").get("version")
            if version != installed_version:
                raise SmokeError(f"the server says {version}, installed is {installed_version}")
            scripts: list[bytes] = []

            def fetch(path: str) -> tuple[int, str, bytes]:
                answer = _get(base + path)
                if path.endswith(".js"):
                    scripts.append(answer[2])
                return answer

            reached = check_pages(fetch)
            check_release(scripts, installed_version)
            if _get(base + "/api/runs")[0] != 401:
                raise SmokeError("/api/runs answered without a token")
            token = (home / ".serve-token").read_text(encoding="utf-8").strip()
            listed = _json(_get(base + "/api/runs", token), "/api/runs").get("runs")
            if not isinstance(listed, list) or runs != [r.get("run_id") for r in listed]:
                raise SmokeError(f"the captured run {runs[0]} is not the one listed: {listed}")
    return len(reached)


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    try:
        # Located, not imported: this process must not be the one that runs package code.
        spec = importlib.util.find_spec("novafabric")
        if spec is None or spec.origin is None:
            raise SmokeError(f"novafabric is not installed for {sys.executable}")
        files = run_smoke(
            prefix=Path(sys.prefix),
            package_dir=Path(spec.origin).parent,
            installed_version=importlib.metadata.version("novafabric"),
        )
    except (SmokeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    print(f"the installed wheel serves the dashboard: {files} pages and files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
