"""The JanusGraph chart runs non-root, unprivileged, and can write its volume.

Before: the chart set no security context at all. The janusgraph/janusgraph
image runs as uid/gid 999 (the Compose service gives its tmpfs mounts that
owner), and a freshly provisioned PersistentVolume is root-owned, so with
``persistence.enabled`` (the default) BerkeleyJE could not create its directory.
The probe values also carried ``tcpSocket`` keys the template never read.

Static checks (the unit shards have no ``helm``); the rendered chart is linted
where ``helm`` is installed.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
CHART = REPO / "deploy" / "helm" / "janusgraph"
COMPOSE = REPO / "deploy" / "docker" / "docker-compose.yml"


def _values() -> dict[str, Any]:
    loaded = yaml.safe_load((CHART / "values.yaml").read_text())
    assert isinstance(loaded, dict)
    return loaded


def _template() -> str:
    return (CHART / "templates" / "deployment.yaml").read_text()


def test_pod_runs_as_the_image_user_with_a_writable_volume() -> None:
    pod = _values()["podSecurityContext"]
    assert pod["runAsNonRoot"] is True
    assert pod["runAsUser"] == 999
    assert pod["runAsGroup"] == 999
    assert pod["fsGroup"] == 999  # a root-owned PV becomes writable for uid 999
    assert pod["seccompProfile"] == {"type": "RuntimeDefault"}


def test_container_is_unprivileged() -> None:
    ctx = _values()["securityContext"]
    assert ctx["privileged"] is False
    assert ctx["allowPrivilegeEscalation"] is False
    assert ctx["capabilities"]["drop"] == ["ALL"]


def test_template_applies_both_security_contexts_and_no_api_token() -> None:
    text = _template()
    assert "automountServiceAccountToken: false" in text
    assert re.search(r"with \.Values\.podSecurityContext \}\}\s+securityContext:", text)
    assert re.search(r"with \.Values\.securityContext \}\}\s+securityContext:", text)


def test_uid_matches_the_compose_service() -> None:
    """The chart's uid and the Compose service's tmpfs owner describe one image."""
    compose = COMPOSE.read_text()
    block = compose[compose.index("\n  janusgraph:\n"):]
    tmpfs = re.findall(r"uid=(\d+),gid=(\d+)", block.split("\n\n", 1)[0])
    assert tmpfs, "the Compose janusgraph service no longer names its uid"
    pod = _values()["podSecurityContext"]
    assert {(int(u), int(g)) for u, g in tmpfs} == {(pod["runAsUser"], pod["runAsGroup"])}


@pytest.mark.parametrize("probe", ["livenessProbe", "readinessProbe"])
def test_probe_values_hold_only_keys_the_template_reads(probe: str) -> None:
    keys = set(_values()[probe])
    assert keys == {"initialDelaySeconds", "periodSeconds", "failureThreshold"}
    for key in keys:
        assert f".Values.{probe}.{key}" in _template()


#: What each chart value configures, as the image's entrypoint reads it.
_ENV_FROM_VALUES = {
    "JANUS_PROPS_TEMPLATE": ".Values.config.propsTemplate",
    "janusgraph.storage.backend": ".Values.config.storageBackend",
    "janusgraph.storage.directory": ".Values.config.storageDirectory",
    "janusgraph.index.search.backend": ".Values.config.indexSearchBackend",
    "janusgraph.index.search.directory": ".Values.config.indexSearchDirectory",
    "gremlinserver.port": ".Values.gremlinPort",
}


@pytest.mark.parametrize(("env", "value"), sorted(_ENV_FROM_VALUES.items()))
def test_each_setting_reaches_the_variable_the_image_reads(env: str, value: str) -> None:
    """JANUS_PROPS_TEMPLATE plus ``janusgraph.<key>`` overrides: the image copies the
    named template over janusgraph.properties on every start, so a mounted file
    was never read (JANUSGRAPH_PROPS_TEMPLATE is not a variable the image knows)."""
    text = _template()
    assert re.search(
        rf"- name: {re.escape(env)}\n\s+value: \{{\{{ {re.escape(value)} \| quote \}}\}}", text
    ), f"{env} is not set from {value}"


def test_no_unread_variable_or_config_mount() -> None:
    text = _template()
    assert "JANUSGRAPH_PROPS_TEMPLATE" not in text
    assert "configMap:" not in text
    assert "/etc/janusgraph" not in text
    assert not (CHART / "templates" / "configmap.yaml").exists()


def test_props_template_matches_the_backends() -> None:
    config = _values()["config"]
    assert config["propsTemplate"] == (
        f"{config['storageBackend']}-{config['indexSearchBackend']}"
    )


def test_the_data_mount_holds_both_directories() -> None:
    config = _values()["config"]
    root = Path(config["storageDirectory"]).parent
    assert Path(config["indexSearchDirectory"]).parent == root
    assert ".Values.config.storageDirectory | dir" in _template()


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
def test_rendered_deployment_carries_the_contexts() -> None:
    out = subprocess.run(
        ["helm", "template", "jg", str(CHART)], capture_output=True, text=True, check=True
    ).stdout
    docs = [d for d in yaml.safe_load_all(out) if d and d.get("kind") == "Deployment"]
    assert len(docs) == 1
    spec = docs[0]["spec"]["template"]["spec"]
    assert spec["automountServiceAccountToken"] is False
    assert spec["securityContext"]["fsGroup"] == 999
    container = spec["containers"][0]
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
