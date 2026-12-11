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
