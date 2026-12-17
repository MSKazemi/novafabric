"""The bundled Compose stack's NATS service asks every client for a password.

``deploy/docker/docker-compose.yml`` runs NATS (``prod`` profile) with
``deploy/docker/nats.conf``: one user, ``nova``, whose password is the required
variable ``NOVA_NATS_PASSWORD``, on a server release the deploy guide names as the
minimum. These tests read the files, run ``docker compose config`` for the
operator's error when the variable is missing, and (container tier) start the real
server on the shipped config and connect to it.
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from .test_hpc_hub_auth import Docker, _docker, nats_docker

__all__ = ["nats_docker"]

REPO = Path(__file__).resolve().parents[2]
COMPOSE = REPO / "deploy" / "docker" / "docker-compose.yml"
NATS_CONF = REPO / "deploy" / "docker" / "nats.conf"
BOOTSTRAP = REPO / "scripts" / "compose_bootstrap.py"
VARIABLE = "NOVA_NATS_PASSWORD"
#: The oldest server the deploy guide accepts, and the first release of its 2.15 line.
FLOOR = (2, 14, 10)
FLOOR_215 = (2, 15, 3)


def _service() -> dict[str, object]:
    service = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]["nats"]
    assert isinstance(service, dict)
    return service


def _image_version() -> tuple[int, ...]:
    match = re.fullmatch(r"nats:(\d+)\.(\d+)\.(\d+)-alpine", str(_service()["image"]))
    assert match, f"the image is not a full nats:X.Y.Z-alpine tag: {_service()['image']}"
    return tuple(int(part) for part in match.groups())


def _bootstrap() -> object:
    sys.path.insert(0, str(BOOTSTRAP.parent))
    try:
        import compose_bootstrap  # type: ignore[import-not-found]
    finally:
        sys.path.remove(str(BOOTSTRAP.parent))
    return compose_bootstrap


# --- the files ----------------------------------------------------------------


def test_the_image_is_a_release_the_deploy_guide_accepts() -> None:
    version = _image_version()
    assert version >= FLOOR, version
    if version[:2] == (2, 15):
        assert version >= FLOOR_215, version


def test_the_service_reads_its_password_from_a_required_variable() -> None:
    environment = _service()["environment"]
    assert isinstance(environment, dict)
    value = str(environment[VARIABLE])
    assert value.startswith("${" + VARIABLE + ":?"), value
    assert "bootstrap" in value  # the message says what to do


def test_the_service_runs_the_shipped_config_and_not_flags_that_open_it() -> None:
    service = _service()
    assert service["command"] == ["-c", "/etc/nats/nats.conf"]
    assert "./nats.conf:/etc/nats/nats.conf:ro" in service["volumes"]  # type: ignore[operator]
    assert service["ports"] == ["127.0.0.1:4222:4222", "127.0.0.1:8222:8222"]


def test_the_config_has_one_named_user_and_no_anonymous_one() -> None:
    text = NATS_CONF.read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert re.search(
        r'authorization\s*\{[^}]*user:\s*"nova"[^}]*password:\s*\$' + VARIABLE, code, re.S
    )
    assert "no_auth_user" not in code
    assert "allow_non_tls" not in code
    assert not re.search(r"password:\s*[\"']", code), "a literal password"
    assert "--js" not in str(_service()["command"])


def test_the_bootstrap_script_writes_a_password_the_server_reads_as_a_string() -> None:
    bootstrap = _bootstrap()
    assert VARIABLE in bootstrap.REQUIRED_SECRETS  # type: ignore[attr-defined]
    for _ in range(50):
        assert re.fullmatch(r"[A-Za-z][A-Za-z0-9]{64}", bootstrap.generate_secret(VARIABLE))  # type: ignore[attr-defined]


# --- the operator's error -----------------------------------------------------


def _compose(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    if shutil.which("docker") is None:
        pytest.skip("docker CLI not available")
    plugin = subprocess.run(["docker", "compose", "version"], capture_output=True, text=True)
    if plugin.returncode != 0:
        pytest.skip("docker compose plugin not installed")
    env_file = tmp_path / "stack.env"
    values = {
        "NOVA_POSTGRES_PASSWORD": "pg-test-0123456789abcdef",
        "NOVA_CLICKHOUSE_PASSWORD": "ch-test-0123456789abcdef",
        "NOVA_AGE_PASSWORD": "age-test-0123456789abcdef",
    } | env
    env_file.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    return subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE), "--env-file", str(env_file),
         "--profile", "prod", "config"],
        capture_output=True, text=True, timeout=120, cwd=tmp_path,
        env={k: v for k, v in os.environ.items() if not k.startswith(("NOVA", "COMPOSE"))},
    )  # fmt: skip


@pytest.mark.parametrize("value", [None, ""], ids=["unset", "empty"])
def test_compose_stops_with_the_fix_when_the_password_is_missing(
    tmp_path: Path, value: str | None
) -> None:
    result = _compose(tmp_path, **({} if value is None else {VARIABLE: value}))
    assert result.returncode != 0, result.stdout
    assert f"{VARIABLE} is not set - run python3 scripts/compose_bootstrap.py" in result.stderr


def test_compose_accepts_the_stack_once_the_password_is_set(tmp_path: Path) -> None:
    result = _compose(tmp_path, **{VARIABLE: "nstackpassword0123456789abcdef0123456789"})
    assert result.returncode == 0, result.stderr
    assert "nstackpassword0123456789abcdef0123456789" in result.stdout


# --- the server (container tier) ----------------------------------------------


def _connect(port: int, line: str) -> str:
    """Send one CONNECT line to the server and return what it answers."""
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.settimeout(10)
        greeting = sock.recv(4096)
        assert greeting.startswith(b"INFO "), greeting
        assert b'"tls_required"' not in greeting  # plain TCP, loopback-published only
        sock.sendall(f"CONNECT {line}\r\nPING\r\n".encode())
        return sock.recv(4096).decode()


def _start(docker: Docker, password: str) -> int:
    name = docker.start(
        NATS_CONF.parent,
        "nats.conf",
        {VARIABLE: password},
        ports=(4222,),
        image=str(_service()["image"]),
    )
    docker.wait_for(name, "Server is ready")
    return docker.port(name, 4222)


def test_the_server_refuses_anyone_without_the_password(nats_docker: Docker) -> None:
    password = _bootstrap().generate_secret(VARIABLE)  # type: ignore[attr-defined]
    port = _start(nats_docker, password)

    accepted = _connect(port, f'{{"verbose":false,"user":"nova","pass":"{password}"}}')
    assert accepted.startswith("PONG"), accepted  # the control: the right password works

    refused = {
        "anonymous": '{"verbose":false}',
        "no password": '{"verbose":false,"user":"nova"}',
        "empty password": '{"verbose":false,"user":"nova","pass":""}',
        "wrong password": '{"verbose":false,"user":"nova","pass":"not-the-password"}',
        "another user": f'{{"verbose":false,"user":"admin","pass":"{password}"}}',
        "the password as a token": f'{{"verbose":false,"auth_token":"{password}"}}',
    }
    for label, line in refused.items():
        answer = _connect(port, line)
        assert "Authorization Violation" in answer, (label, answer)
        assert "PONG" not in answer, (label, answer)


def test_the_server_does_not_start_without_the_variable(nats_docker: Docker) -> None:
    name = nats_docker.start(NATS_CONF.parent, "nats.conf", {}, image=str(_service()["image"]))
    code = int(_docker("wait", name, timeout=30).stdout.strip())
    logs = nats_docker.logs(name)
    assert code != 0, logs
    assert f"variable reference for '{VARIABLE}'" in logs
    assert "Server is ready" not in logs
