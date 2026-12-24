"""The output of a real ``nova serve`` and ``nova server start`` never holds the token.

Both run here as they do under a supervisor: standard output and error go to a file, and
real HTTP requests carry the token in every place a client puts one, the wrong ones too.
Each file the server leaves is then searched. A finding is reported as file and line; the
value is never shown.
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

import pytest

from ._live_serve import isolated_env

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")

#: What the client sends instead of the token in one request. Not a real one.
_STRANGER = "stranger-" + "0123456789abcdef" * 2


def _requests(base: str, path: str, token: str) -> list[tuple[str, dict[str, str]]]:
    url = base + path
    nested = quote(f"/dashboard?token={token}", safe="")
    return [
        (url, {"Authorization": f"Bearer {token}"}),
        (url, {"Authorization": f"Bearer {_STRANGER}"}),
        (url, {"Authorization": f"Basic {token}"}),
        (f"{url}?token={token}", {}),
        (f"{url}?access_token={token}&limit=1", {}),
        (f"{url}?ticket={token}", {}),
        (f"{url}?%74oken={token}", {}),
        (f"{url}?next={nested}", {}),
        (f"{base}/dashboard?token={token}", {"Referer": f"{base}/dashboard?token={token}"}),
        (f"{base}/no-such-page?token={token}", {"Cookie": f"token={token}"}),
    ]


def _status(url: str, headers: dict[str, str]) -> int:
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as answer:
            return int(answer.status)
    except urllib.error.HTTPError as exc:
        return exc.code


def _places(path: Path, needles: list[str]) -> list[str]:
    lines = path.read_bytes().split(b"\n")
    return [
        f"{path.name}:{number}"
        for number, line in enumerate(lines, 1)
        if any(needle.encode() in line for needle in needles)
    ]


@pytest.mark.parametrize(
    ("command", "ready", "api", "token_file"),
    [
        (["serve", "--experimental", "--no-browser"], "/api/health", "/api/runs", ".serve-token"),
        (["server", "start"], "/health", "/v0/assets", ".server-token"),
        (["server", "start", "--log-format", "json"], "/health", "/v0/assets", ".server-token"),
    ],
    ids=["serve", "server-text", "server-json"],
)
def test_no_file_a_server_writes_holds_the_token(
    tmp_path: Path, command: list[str], ready: str, api: str, token_file: str
) -> None:
    home = tmp_path / "home"
    (home / "tmp").mkdir(parents=True)
    log = tmp_path / "server.log"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    with log.open("wb") as out:
        server = subprocess.Popen(
            [sys.executable, "-c", "from novafabric.cli.main import app; app()",
             *command, "--port", str(port)],
            env=isolated_env(home), cwd=home, stdout=out, stderr=subprocess.STDOUT,
        )
    try:
        deadline = time.monotonic() + 90
        while True:
            # The log is not shown: this test is about what it may hold.
            assert server.poll() is None, f"the server exited {server.returncode} at once"
            try:
                urllib.request.urlopen(base + ready, timeout=2).close()
                break
            except urllib.error.HTTPError:
                raise
            except OSError:
                assert time.monotonic() < deadline, "the server did not start listening"
                time.sleep(0.1)
        stored = home / ".novafabric" / token_file
        token = stored.read_text().strip()
        statuses = [_status(url, headers) for url, headers in _requests(base, api, token)]
    finally:
        server.terminate()
        try:
            server.wait(timeout=30)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()

    # The first request signed in, the second did not: the token was the right one.
    assert statuses[:2] == [200, 401]
    text = log.read_text(encoding="utf-8", errors="replace")
    says_fingerprint = "fingerprint" in text
    assert says_fingerprint, "the server did not say which token it uses"
    if command[0] == "server":
        logs_requests = f"{api}?token=" in text
        assert logs_requests, "no request line in the log: this test would pass on nothing"

    written = [p for p in home.rglob("*") if p.is_file() and p != stored]
    found = [place for path in [log, *written] for place in _places(path, [token, _STRANGER])]
    assert not found, f"a token is in these places (value not shown): {found}"
