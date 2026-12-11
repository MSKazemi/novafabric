"""The Fluent Bit DaemonSet sends to a host name, and mounts only what it reads.

Before: the ``opentelemetry`` output's ``Host`` was ``${OTEL_EXPORTER_OTLP_ENDPOINT}``,
set to ``http://novafabric-gateway-collector:4318``. ``Host`` takes a name or an
address (the port is ``Port``), so that value was looked up as a host name and the
DaemonSet never delivered a record. The pod also mounted the node's ``/var/log``,
which no input reads, and set ``NOVAFABRIC_CLUSTER_ID`` from an annotation the pod
does not carry, which nothing reads either.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]
MANIFEST = REPO / "deploy" / "k8s" / "daemonset-fluent-bit.yaml"
SERVICE = REPO / "deploy" / "k8s" / "service.yaml"


def _docs() -> list[dict[str, Any]]:
    return [d for d in yaml.safe_load_all(MANIFEST.read_text()) if d]


def _daemonset() -> dict[str, Any]:
    (ds,) = [d for d in _docs() if d["kind"] == "DaemonSet"]
    return ds


def _conf() -> str:
    (cm,) = [d for d in _docs() if d["kind"] == "ConfigMap"]
    return str(cm["data"]["fluent-bit.conf"])


def _output_settings() -> dict[str, str]:
    block = _conf().split("[OUTPUT]", 1)[1]
    settings: dict[str, str] = {}
    for line in block.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2 and not line.lstrip().startswith("#"):
            settings[parts[0]] = parts[1].strip()
    return settings


def _env() -> dict[str, Any]:
    container = _daemonset()["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e for e in container["env"]}


def test_output_host_resolves_to_a_bare_host_name() -> None:
    host = _output_settings()["Host"]
    match = re.fullmatch(r"\$\{(\w+)\}", host)
    assert match, f"Host should come from one env var, got {host!r}"
    value = _env()[match.group(1)]["value"]
    assert "://" not in value and ":" not in value and "/" not in value
    service = yaml.safe_load(SERVICE.read_text())
    assert value == service["metadata"]["name"]


def test_output_port_is_the_collector_http_port() -> None:
    port = int(_output_settings()["Port"])
    service = yaml.safe_load(SERVICE.read_text())
    assert port in {p["port"] for p in service["spec"]["ports"] if p["name"] == "http"}


def test_every_env_var_in_the_config_is_set() -> None:
    referenced = set(re.findall(r"\$\{(\w+)\}", _conf()))
    assert referenced <= set(_env())


def test_no_env_var_from_an_annotation_the_pod_does_not_carry() -> None:
    annotations = _daemonset()["spec"]["template"]["metadata"].get("annotations") or {}
    for entry in _env().values():
        path = (entry.get("valueFrom") or {}).get("fieldRef", {}).get("fieldPath", "")
        found = re.fullmatch(r"metadata\.annotations\['([^']+)'\]", path)
        if found:
            assert found.group(1) in annotations


SPOOL = "/var/lib/novafabric/spool"
STATE = "/var/lib/novafabric/fluent-bit-state"


def _section(name: str) -> dict[str, str]:
    block = _conf().split(f"[{name}]", 1)[1].split("\n[", 1)[0]
    settings: dict[str, str] = {}
    for line in block.splitlines():
        stripped = line.strip()
        parts = stripped.split(None, 1)
        if len(parts) == 2 and not stripped.startswith("#"):
            settings[parts[0]] = parts[1].strip()
    return settings


def _spec() -> dict[str, Any]:
    spec = _daemonset()["spec"]["template"]["spec"]
    assert isinstance(spec, dict)
    return spec


def test_only_the_spool_and_the_state_directory_come_from_the_host() -> None:
    spec = _spec()
    host_paths = {v["name"]: v["hostPath"] for v in spec["volumes"] if "hostPath" in v}
    assert {hp["path"] for hp in host_paths.values()} == {SPOOL, STATE}
    assert host_paths["fluent-bit-state"]["type"] == "DirectoryOrCreate"
    mounts = spec["containers"][0]["volumeMounts"]
    assert all(m["mountPath"] != "/var/log" for m in mounts)


def test_the_spool_stays_read_only() -> None:
    mounts = {m["name"]: m for m in _spec()["containers"][0]["volumeMounts"]}
    assert mounts["nova-spool"]["readOnly"] is True
    assert mounts["nova-spool"]["mountPath"] == SPOOL


def test_the_state_mount_is_writable_and_outside_the_spool() -> None:
    mounts = {m["name"]: m for m in _spec()["containers"][0]["volumeMounts"]}
    state = mounts["fluent-bit-state"]
    assert state["mountPath"] == STATE
    assert state.get("readOnly", False) is False
    assert not state["mountPath"].startswith(SPOOL + "/")


def test_tail_offsets_persist_and_new_files_are_read_from_their_start() -> None:
    tail = _section("INPUT")
    assert tail["Name"] == "tail"
    db = tail["DB"]
    assert db.startswith(STATE + "/")  # on the writable state mount
    assert not db.startswith(SPOOL)  # never in the read-only spool
    assert not db.endswith(".jsonl")  # and never matched by the tail's own glob
    assert tail["Read_from_Head"] == "On"
