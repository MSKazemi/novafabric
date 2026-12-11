"""The chart's DSNs carry no password: libpq reads it from ``PGPASSWORD``.

Spliced into a URL, a password holding ``@``, ``/``, ``:`` or ``#`` changes what
the URL says, and the init container and server cannot log in.
"""

from __future__ import annotations

import re
import shutil
import socket
import struct
import subprocess
import threading
from pathlib import Path

import pytest
import yaml

CHART = Path(__file__).resolve().parents[2] / "deploy" / "helm" / "novafabric"
DSN_NAMES = ("NOVAFABRIC_METADATA_DSN", "NOVAFABRIC_POSTGRES_DSN")
DSN = "postgresql://$(PGUSER)@$(PGHOST):$(PGPORT)/$(PGDATABASE)"
PASSWORD = "p@ss/w:rd#1?%20 x"


def test_env_helper_builds_the_dsns_without_the_password() -> None:
    text = (CHART / "templates" / "_helpers.tpl").read_text(encoding="utf-8")
    for name in DSN_NAMES:
        match = re.search(rf'- name: {name}\n\s+value: "([^"]*)"', text)
        assert match, name
        assert match.group(1) == DSN
    assert "- name: PGPASSWORD\n  valueFrom:" in text


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
def test_rendered_containers_get_the_password_only_from_the_secret() -> None:
    result = subprocess.run(
        ["helm", "template", "t", str(CHART), "--set", "postgres.auth.password=chart-test-only"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    (app,) = [
        d
        for d in yaml.safe_load_all(result.stdout)
        if d
        and d["kind"] == "Deployment"
        and d["metadata"].get("labels", {}).get("app.kubernetes.io/component") != "postgres"
    ]
    pod = app["spec"]["template"]["spec"]
    for container in [*pod["initContainers"], *pod["containers"]]:
        env = {e["name"]: e for e in container["env"]}
        assert "secretKeyRef" in env["PGPASSWORD"]["valueFrom"]
        for name in DSN_NAMES:
            assert env[name]["value"] == DSN


def _read(conn: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = conn.recv(size - len(data))
        if not chunk:
            raise ConnectionError("client closed the connection")
        data += chunk
    return data


def _ask_for_password(server: socket.socket, seen: list[str]) -> None:
    """Speak just enough of the Postgres protocol to receive the password."""
    conn, _ = server.accept()
    with conn:
        conn.settimeout(10)
        while True:
            (length,) = struct.unpack("!I", _read(conn, 4))
            body = _read(conn, length - 4)
            if struct.unpack("!I", body[:4])[0] in (80877103, 80877104):  # TLS, GSS
                conn.sendall(b"N")
                continue
            break
        conn.sendall(b"R" + struct.pack("!II", 8, 3))  # cleartext password, please
        assert _read(conn, 1) == b"p"
        (length,) = struct.unpack("!I", _read(conn, 4))
        seen.append(_read(conn, length - 4).rstrip(b"\x00").decode())


def test_psycopg_sends_pgpassword_for_a_dsn_without_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    psycopg = pytest.importorskip("psycopg")
    monkeypatch.setenv("PGPASSWORD", PASSWORD)
    seen: list[str] = []
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(10)
        thread = threading.Thread(target=_ask_for_password, args=(server, seen), daemon=True)
        thread.start()
        port = server.getsockname()[1]
        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(f"postgresql://nova@127.0.0.1:{port}/nova", connect_timeout=5)
        thread.join(10)
    assert seen == [PASSWORD]
