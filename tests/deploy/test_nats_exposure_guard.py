"""No shipped or documented NATS setup is open to the network without credentials.

nats-server listens on every interface when a config has no ``listen`` line, and
asks for nothing unless told to. The per-file tests beside this one check the
configs that exist today; this one finds configs and commands wherever they are
tracked, so that a new file or a new document snippet is checked as well.

A server config passes when every listener is on loopback, or it asks for both
credentials and TLS, or every Compose file that mounts it publishes on
``127.0.0.1`` only and it either asks for credentials or says it is TEST ONLY.
No server is started here.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
LOOPBACK = ("127.0.0.1", "localhost", "[::1]", "::1")
# Records of what earlier releases shipped; they are not instructions.
HISTORY = ("CHANGELOG.md", "SECURITY.md", "docs/releases/", "changelog.d/", "tests/")
# Folders that are never in a build or an image (.dockerignore lists them): working
# records and research runs, not setups that a user is shipped or told to follow.
NOT_SHIPPED = (".claude/", ".note", "data/", "design/", "experiments/", "papers/")


def _tracked() -> list[str]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z"], cwd=REPO_ROOT, capture_output=True, check=True
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("needs a git checkout")
    return [
        p
        for p in out.decode().split("\0")
        if p and not p.startswith(NOT_SHIPPED) and (REPO_ROOT / p).is_file()
    ]


def _read(path: str) -> str:
    return (REPO_ROOT / path).read_text(encoding="utf-8", errors="replace")


def _code(text: str) -> str:
    return "\n".join(re.sub(r"(^|\s)(#|//\s).*$", "", line) for line in text.splitlines())


def _is_server_config(text: str) -> bool:
    code = _code(text)
    return bool(
        re.search(r"^\s*(jetstream|leafnodes)\s*[:=]?\s*\{", code, re.M)
        or re.search(r"^\s*(listen|port)\s*[:=]?\s*\"?[\w.\[\]:]*:?4222\b", code, re.M)
    )


def _server_configs() -> dict[str, str]:
    configs: dict[str, str] = {}
    for path in _tracked():
        if path.startswith(HISTORY):
            continue
        if path.endswith((".conf", ".tmpl")):
            blocks = [_read(path)]
        elif path.endswith(".md"):
            blocks = re.findall(r"^ *```[^\n]*\n(.*?)^ *```", _read(path), re.M | re.S)
        elif path.endswith(".go") and not path.endswith("_test.go"):
            blocks = re.findall(r"`([^`]*)`", _read(path))
        else:
            continue
        for index, block in enumerate(blocks):
            if _is_server_config(block):
                configs[path if len(blocks) == 1 else f"{path}#{index}"] = block
    return configs


def _listeners(text: str) -> list[str]:
    """Every address the config listens on; a port with no address is every interface."""
    code = _code(text)
    found = re.findall(r"\b(?:listen|https?)\s*[:=]\s*\"?([^\s\",}]+)", code)
    found += [
        f"0.0.0.0:{port}"
        for port in re.findall(r"^\s*(?:(?:https?_|monitor_)?port)\s*[:=]?\s*(\d+)", code, re.M)
    ]
    # Without a top-level `listen` the client port is open on every interface.
    if not re.search(r"^(listen|port|host)\b", code, re.M):
        found.append("0.0.0.0:4222")
    return found


def _on_loopback(address: str) -> bool:
    return address.rsplit(":", 1)[0] in LOOPBACK


def _compose_files() -> dict[str, dict[str, object]]:
    files = {}
    for path in _tracked():
        if path.startswith("tests/") or not re.search(r"compose[^/]*\.ya?ml$", path):
            continue
        document = yaml.safe_load(_read(path))
        if isinstance(document, dict) and isinstance(document.get("services"), dict):
            files[path] = document["services"]
    return files


def _published_on_loopback(service: dict[str, object]) -> bool:
    ports = service.get("ports") or []
    assert isinstance(ports, list)
    return service.get("network_mode") != "host" and all(
        str(port).startswith("127.0.0.1:") for port in ports
    )


def _mounts(config: str) -> list[dict[str, object]]:
    target = (REPO_ROOT / config).resolve()
    return [
        service
        for compose, services in _compose_files().items()
        for service in services.values()
        if any(
            isinstance(volume, str)
            and (REPO_ROOT / compose).parent.joinpath(volume.split(":")[0]).resolve() == target
            for volume in service.get("volumes") or []
        )
    ]


def _problem(name: str, text: str) -> str | None:
    exposed = [a for a in _listeners(text) if not _on_loopback(a)]
    if not exposed:
        return None
    code = _code(text)
    asks = bool(re.search(r"^\s*(authorization|accounts)\s*[:=]?\s*\{", code, re.M))
    asks = asks and "no_auth_user" not in code
    monitor = re.search(r"^\s*(https?|https?_port|monitor_port)\s*[:=]", code, re.M)
    if asks and re.search(r"\btls\s*\{", code) and not monitor:
        return None
    mounts = _mounts(name)
    if mounts and all(map(_published_on_loopback, mounts)) and (asks or "TEST ONLY" in text):
        return None
    return f"{name} listens on {exposed} without credentials and TLS"


def test_the_shipped_configs_are_found() -> None:
    assert {
        "deploy/docker/nats.conf",
        "deploy/hpc/cluster-hub.conf.tmpl",
        "deploy/hpc/leaf-node.conf.tmpl",
        "deploy/hpc/test-cluster/nats-hub.conf",
        "deploy/hpc/test-cluster/nats-leaf.conf",
    } <= set(_server_configs())
    assert any(name.startswith("collector/internal/hpc/leaf.go") for name in _server_configs())


def test_no_server_config_is_open_without_credentials() -> None:
    problems = [_problem(name, text) for name, text in _server_configs().items()]
    assert [p for p in problems if p] == []


@pytest.mark.parametrize(
    "text",
    [
        "jetstream {\n}\n",
        'listen: "0.0.0.0:4222"\n',
        "port: 4222\njetstream {\n}\n",
        'listen: "127.0.0.1:4222"\nleafnodes {\n  listen: "0.0.0.0:7422"\n}\n',
        'listen: "127.0.0.1:4222"\nhttp: 8222\njetstream {\n}\n',
        'listen: "0.0.0.0:4222"\nauthorization {\n  user: a\n}\n',
    ],
)
def test_an_open_config_is_reported(text: str) -> None:
    assert _problem("example.conf", text)


def test_a_bare_nats_server_or_container_is_not_documented() -> None:
    bad = []
    for path in _tracked():
        if path.startswith(HISTORY) or not path.endswith((".md", ".sh", ".yml", ".yaml", ".txt")):
            continue
        text = re.sub(r"\\\n\s*", " ", _read(path))
        for line in text.splitlines():
            server = re.search(r"(?:^\s*(?:\$\s+|sudo\s+)?|`)nats-server\s+(-[^`#]*)", line)
            if server and "--healthz" not in server[1]:
                if not re.search(r"(?:^|\s)(-c|--config|(-a|--addr)[ =]127\.0\.0\.1)\b", server[1]):
                    bad.append((path, line.strip()))
            run = re.search(r"\b(?:docker|podman)\s+run\b.*\s(?:\S+/)?nats(?::\S+)?(?=\s|$|`)", line)
            if run:
                ports = re.findall(r"(?:\s-p|\s--publish)[ =]?(\S+)", run[0])
                open_port = any(not p.startswith("127.0.0.1:") for p in ports)
                if open_port or re.search(r"\s(-P|--publish-all|--net(work)?[ =]host)\b", run[0]):
                    bad.append((path, line.strip()))
    assert bad == []


def test_every_compose_nats_server_is_configured_and_stays_on_loopback() -> None:
    seen = 0
    for compose, services in _compose_files().items():
        for name, service in services.items():
            if not re.search(r"(^|/)nats(:|$)", str(service.get("image", ""))):
                continue
            seen += 1
            assert _published_on_loopback(service), (compose, name)
            # The image's own config has no credentials.
            assert "-c" in (service.get("command") or []), (compose, name)
    assert seen >= 12
