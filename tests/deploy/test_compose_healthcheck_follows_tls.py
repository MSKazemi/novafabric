"""The Compose healthcheck asks the listener the way the listener speaks.

With native TLS configured the container serves HTTPS only, so a probe over plain HTTP
would leave a working stack unhealthy and ``up --wait`` would time out. The probe's
own code is run here with ``urlopen`` replaced, so no socket is opened.
"""

from __future__ import annotations

import shlex
import ssl
import urllib.request
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
FILES = {
    "source": REPO / "deploy" / "docker" / "docker-compose.yml",
    "release": REPO / "deploy" / "docker" / "release" / "compose.yaml",
}
SETTINGS = ("NOVA_MODE", "NOVA_TLS_ENABLED", "NOVA_TLS_CERT_PATH", "NOVA_TLS_KEY_PATH")
PATHS = {"NOVA_TLS_CERT_PATH": "/certs/tls.crt", "NOVA_TLS_KEY_PATH": "/certs/tls.key"}


def _probe_code(path: Path) -> str:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    kind, command = doc["services"]["nova"]["healthcheck"]["test"]
    assert kind == "CMD-SHELL"
    words = shlex.split(command.replace("${NOVA_PORT:-4321}", "4321"))
    assert words[:2] == ["python", "-c"]
    assert len(words) == 3
    return words[2]


@pytest.mark.parametrize("which", sorted(FILES))
@pytest.mark.parametrize(
    ("env", "scheme"),
    [
        ({}, "http"),
        (PATHS, "https"),
        ({"NOVA_TLS_CERT_PATH": "/certs/tls.crt"}, "http"),
        # Server mode serves HTTPS only when it is also switched on.
        ({"NOVA_MODE": "server", **PATHS}, "http"),
        ({"NOVA_MODE": "server", "NOVA_TLS_ENABLED": "true", **PATHS}, "https"),
    ],
    ids=["plain", "dashboard-tls", "half-configured", "server-paths-only", "server-tls"],
)
def test_the_probe_follows_the_listener(
    which: str, env: dict[str, str], scheme: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    asked: list[tuple[str, Any]] = []

    class Answer:
        status = 200

    def urlopen(url: str, *, context: Any = None) -> Answer:
        asked.append((url, context))
        return Answer()

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    with pytest.raises(SystemExit) as ended:
        exec(compile(_probe_code(FILES[which]), "<healthcheck>", "exec"), {})

    assert ended.value.code == 0
    [(url, context)] = asked
    assert url == f"{scheme}://localhost:4321/livez"
    assert isinstance(context, ssl.SSLContext) is (scheme == "https")


@pytest.mark.parametrize("which", sorted(FILES))
def test_tls_set_only_in_server_yaml_is_still_found(
    which: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NOVA_MODE", "server")
    asked: list[str] = []

    class Answer:
        status = 200

    def urlopen(url: str, *, context: Any = None) -> Answer:
        asked.append(url.partition(":")[0])
        if url.startswith("http:"):
            raise ConnectionResetError
        return Answer()

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    with pytest.raises(SystemExit) as ended:
        exec(compile(_probe_code(FILES[which]), "<healthcheck>", "exec"), {})

    assert ended.value.code == 0
    assert asked == ["http", "https"]
