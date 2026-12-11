"""The Kubernetes gateway collector manifest asks for no root and no privileges.

CLAUDE.md lists "require root containers or privileged Kubernetes access" as an
anti-pattern. ``deploy/k8s/deployment-gateway-collector.yaml`` had no
``securityContext`` at all, so the pod ran as whatever user the image named
(root when it names none), could escalate privileges, kept the runtime's
default capabilities and mounted a Kubernetes API token it never uses. The
Helm chart and the Compose files already harden their containers; this pins
the same floor for the collector manifest.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
MANIFEST = REPO / "deploy" / "k8s" / "deployment-gateway-collector.yaml"


@pytest.fixture(scope="module")
def pod() -> dict[str, Any]:
    doc = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
    assert doc["kind"] == "Deployment"
    spec = doc["spec"]["template"]["spec"]
    assert isinstance(spec, dict)
    return spec


def test_the_pod_runs_as_a_non_root_user(pod: dict[str, Any]) -> None:
    ctx = pod["securityContext"]
    assert ctx["runAsNonRoot"] is True
    assert isinstance(ctx["runAsUser"], int) and ctx["runAsUser"] > 0
    assert ctx["seccompProfile"]["type"] == "RuntimeDefault"


def test_no_api_token_is_mounted(pod: dict[str, Any]) -> None:
    assert pod["automountServiceAccountToken"] is False


def test_every_container_drops_privileges(pod: dict[str, Any]) -> None:
    containers = pod["containers"]
    assert containers, "the Deployment has no containers"
    for container in containers:
        ctx = container["securityContext"]
        assert ctx["allowPrivilegeEscalation"] is False, container["name"]
        assert ctx.get("privileged", False) is False, container["name"]
        assert ctx["readOnlyRootFilesystem"] is True, container["name"]
        assert ctx["capabilities"]["drop"] == ["ALL"], container["name"]
        assert "add" not in ctx["capabilities"], container["name"]


def test_no_container_listens_on_a_privileged_port(pod: dict[str, Any]) -> None:
    """Dropping every capability (NET_BIND_SERVICE included) needs ports >= 1024."""
    for container in pod["containers"]:
        for port in container.get("ports", []):
            assert port["containerPort"] >= 1024, (container["name"], port)


def test_the_pod_uses_no_host_namespaces(pod: dict[str, Any]) -> None:
    for key in ("hostNetwork", "hostPID", "hostIPC"):
        assert pod.get(key, False) is False, key
