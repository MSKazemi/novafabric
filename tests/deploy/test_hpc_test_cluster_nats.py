"""The HPC test cluster's NATS services (deploy/hpc/test-cluster).

The rig is test-only and asks for no credentials (see the header of its Compose
file), so it keeps to a server release the deploy guide accepts, and its hub and
leaf nodes are configured by files that the first test reads and the second one
runs: a leaf node must really join the hub.
"""

from __future__ import annotations

import json
import re
import time
import urllib.request
from pathlib import Path

import yaml

from .test_hpc_hub_auth import Docker, nats_docker

__all__ = ["nats_docker"]

RIG = Path(__file__).resolve().parents[2] / "deploy" / "hpc" / "test-cluster"
FLOOR = (2, 14, 10)


def _services() -> dict[str, dict[str, object]]:
    services = yaml.safe_load((RIG / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    return {name: svc for name, svc in services.items() if name.startswith("nats-")}


def test_every_nats_service_runs_a_release_the_deploy_guide_accepts() -> None:
    services = _services()
    assert "nats-hub" in services and len(services) == 11
    for name, service in services.items():
        match = re.fullmatch(r"nats:(\d+)\.(\d+)\.(\d+)-alpine", str(service["image"]))
        assert match, (name, service["image"])
        version = tuple(int(part) for part in match.groups())
        assert version >= FLOOR, (name, version)
        if version[:2] == (2, 15):
            assert version >= (2, 15, 3), (name, version)


def test_the_services_are_configured_by_files_that_are_mounted_read_only() -> None:
    for name, service in _services().items():
        config = "nats-hub.conf" if name == "nats-hub" else "nats-leaf.conf"
        assert f"./{config}:/etc/nats/nats.conf:ro" in service["volumes"], name  # type: ignore[operator]
        assert service["command"][-2:] == ["-c", "/etc/nats/nats.conf"], name  # type: ignore[index]
        assert (RIG / config).is_file()


def test_a_leaf_node_joins_the_hub_with_the_shipped_files(nats_docker: Docker) -> None:
    image = str(_services()["nats-hub"]["image"])
    hub = nats_docker.start(RIG, "nats-hub.conf", {}, ports=(8222,), alias="nats-hub", image=image)
    nats_docker.wait_for(hub, "Server is ready")
    leaf = nats_docker.start(RIG, "nats-leaf.conf", {}, image=image)
    nats_docker.wait_for(leaf, "Leafnode connection created")
    port = nats_docker.port(hub, 8222)
    deadline = time.monotonic() + 15
    leafnodes = 0
    while time.monotonic() < deadline and leafnodes != 1:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/leafz", timeout=5) as response:
            leafnodes = json.load(response)["leafnodes"]
        time.sleep(0.3)
    assert leafnodes == 1
