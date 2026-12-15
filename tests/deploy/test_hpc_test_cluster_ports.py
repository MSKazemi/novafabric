"""Published ports of the HPC test cluster (deploy/hpc/test-cluster).

The stack is a local integration fixture: its services talk to each other over the
Compose network, and anything published is meant for the Docker host only. These
tests read the file; no container is started.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE = REPO_ROOT / "deploy" / "hpc" / "test-cluster" / "docker-compose.yml"


def _services() -> dict[str, Any]:
    services = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]
    assert isinstance(services, dict)
    return services


def test_every_published_port_is_on_loopback() -> None:
    published = {
        name: [str(p) for p in svc["ports"]]
        for name, svc in _services().items()
        if svc.get("ports")
    }
    assert "nats-hub" in published
    for name, ports in published.items():
        for port in ports:
            assert port.startswith("127.0.0.1:"), (name, port)


def test_no_service_uses_the_host_network() -> None:
    # host networking would expose every listener without a `ports:` entry
    for name, svc in _services().items():
        assert svc.get("network_mode") != "host", name


def test_the_leaf_node_port_is_not_published_at_all() -> None:
    # leaf nodes join over the Compose network; nothing on the host needs the port
    for name, svc in _services().items():
        for port in svc.get("ports") or []:
            assert not str(port).endswith(":7422"), (name, port)


def test_the_file_says_it_is_for_tests_only() -> None:
    header = COMPOSE.read_text(encoding="utf-8").split("services:", 1)[0]
    assert "TEST ONLY" in header
    assert "not a model" in header
