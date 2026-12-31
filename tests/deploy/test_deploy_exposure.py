"""What the deployment files expose, and what their containers may do.

Static checks (the unit shards have no ``helm``); the chart is also rendered where
``helm`` is installed.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
JANUSGRAPH = REPO / "deploy" / "helm" / "janusgraph"
FLUENT_BIT = REPO / "deploy" / "k8s" / "daemonset-fluent-bit.yaml"
NGINX_EXAMPLE = (
    REPO / "deploy/iac/modules/novafabric-single-host/templates/nginx.conf.example.tftpl"
)


def test_the_graph_server_is_not_open_to_the_whole_cluster_by_default() -> None:
    values = yaml.safe_load((JANUSGRAPH / "values.yaml").read_text())
    assert values["networkPolicy"] == {"enabled": True, "ingressFrom": []}
    template = (JANUSGRAPH / "templates" / "networkpolicy.yaml").read_text()
    assert "ne $policy.enabled false" in template  # only an explicit false drops it
    assert "- podSelector: {}" in template


def _policies(*args: str) -> list[dict[str, Any]]:
    out = subprocess.run(
        ["helm", "template", "jg", str(JANUSGRAPH), *args],
        capture_output=True, text=True, check=True, timeout=60,
    ).stdout
    return [d for d in yaml.safe_load_all(out) if d and d["kind"] == "NetworkPolicy"]


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
@pytest.mark.parametrize(
    ("args", "peers"),
    [
        ((), [{"podSelector": {}}]),
        (("--set", "networkPolicy=null"), [{"podSelector": {}}]),
        (
            ("--set", "networkPolicy.ingressFrom[0].namespaceSelector.matchLabels.team=a"),
            [{"namespaceSelector": {"matchLabels": {"team": "a"}}}],
        ),
        (("--set", "networkPolicy.enabled=false"), None),
    ],
    ids=["default", "value-missing", "named-peers", "opted-out"],
)
def test_rendered_graph_server_policy(
    args: tuple[str, ...], peers: list[dict[str, Any]] | None
) -> None:
    policies = _policies(*args)
    if peers is None:
        assert policies == []
        return
    (policy,) = policies
    (rule,) = policy["spec"]["ingress"]
    assert rule["ports"] == [{"protocol": "TCP", "port": 8182}]
    assert rule["from"] == peers


def test_the_node_log_shipper_keeps_only_the_right_to_read() -> None:
    (daemonset,) = [
        d for d in yaml.safe_load_all(FLUENT_BIT.read_text()) if d and d["kind"] == "DaemonSet"
    ]
    pod = daemonset["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    (container,) = pod["containers"]
    context = container["securityContext"]
    assert context["privileged"] is False
    assert context["allowPrivilegeEscalation"] is False
    assert context["readOnlyRootFilesystem"] is True
    assert context["capabilities"] == {"drop": ["ALL"], "add": ["DAC_READ_SEARCH"]}


def test_the_provisioning_nginx_example_logs_no_query_and_overwrites_the_address() -> None:
    site = NGINX_EXAMPLE.read_text()
    assert "access_log /var/log/nginx/access.log novafabric_no_query;" in site
    log_format = site.split("log_format novafabric_no_query", 1)[1].split(";", 1)[0]
    for logged in ('"$request"', "$request_uri", "$args", "$query_string", "$http_referer"):
        assert logged not in log_format
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in site
    assert "$proxy_add_x_forwarded_for" not in site


def test_the_gateway_collector_admits_its_own_namespace_only() -> None:
    k8s = REPO / "deploy" / "k8s"
    policy = yaml.safe_load((k8s / "networkpolicy-gateway-collector.yaml").read_text())
    deployment = yaml.safe_load((k8s / "deployment-gateway-collector.yaml").read_text())
    spec = policy["spec"]
    assert spec["podSelector"]["matchLabels"] == deployment["spec"]["selector"]["matchLabels"]
    assert spec["policyTypes"] == ["Ingress"]
    (rule,) = spec["ingress"]
    assert rule["from"] == [{"podSelector": {}}]
    (container,) = deployment["spec"]["template"]["spec"]["containers"]
    assert {p["port"] for p in rule["ports"]} == {p["containerPort"] for p in container["ports"]}
    assert "has no authentication" in (k8s / "README.md").read_text()
