"""A static model of OpenShift's ``restricted-v2`` SCC, for tests.

It reports the settings in a pod spec that admission is expected to reject. It is a
hand-written model, not the admission plugin, and a clean result is not proof that a
cluster accepts the pod. The UID and group range stands for one namespace's
``openshift.io/sa.scc.uid-range`` annotation; every namespace has its own.
"""

from __future__ import annotations

from typing import Any

NAMESPACE_RANGE = range(1_000_660_000, 1_000_670_000)

ALLOWED_VOLUME_TYPES = frozenset(
    {
        "configMap",
        "csi",
        "downwardAPI",
        "emptyDir",
        "ephemeral",
        "persistentVolumeClaim",
        "projected",
        "secret",
    }
)
ALLOWED_ADDED_CAPABILITIES = frozenset({"NET_BIND_SERVICE"})


def _context_violations(context: dict[str, Any], where: str) -> list[str]:
    found: list[str] = []
    uid = context.get("runAsUser")
    if uid is not None and uid not in NAMESPACE_RANGE:
        found.append(f"{where}: runAsUser")
    seccomp = (context.get("seccompProfile") or {}).get("type")
    if seccomp is not None and seccomp != "RuntimeDefault":
        found.append(f"{where}: seccompProfile")
    if context.get("privileged"):
        found.append(f"{where}: privileged")
    if context.get("allowPrivilegeEscalation"):
        found.append(f"{where}: allowPrivilegeEscalation")
    added = (context.get("capabilities") or {}).get("add") or []
    if set(added) - ALLOWED_ADDED_CAPABILITIES:
        found.append(f"{where}: capabilities.add")
    return found


def pod_violations(spec: dict[str, Any]) -> list[str]:
    """Return ``"<where>: <setting>"`` for each setting the model rejects."""
    pod = spec.get("securityContext") or {}
    found = _context_violations(pod, "pod")
    group = pod.get("fsGroup")
    if group is not None and group not in NAMESPACE_RANGE:
        found.append("pod: fsGroup")
    for flag in ("hostNetwork", "hostPID", "hostIPC"):
        if spec.get(flag):
            found.append(f"pod: {flag}")
    for volume in spec.get("volumes") or []:
        if set(volume) - {"name"} - ALLOWED_VOLUME_TYPES:
            found.append(f"volume {volume.get('name')}: type")
    for container in [*(spec.get("initContainers") or []), *(spec.get("containers") or [])]:
        where = f"container {container.get('name')}"
        found.extend(_context_violations(container.get("securityContext") or {}, where))
        if any(port.get("hostPort") for port in container.get("ports") or []):
            found.append(f"{where}: hostPort")
    return found


def manifest_violations(documents: list[Any]) -> dict[str, list[str]]:
    """Check every Deployment in a rendered manifest; keys are Deployment names."""
    return {
        doc["metadata"]["name"]: pod_violations(doc["spec"]["template"]["spec"])
        for doc in documents
        if isinstance(doc, dict) and doc.get("kind") == "Deployment"
    }
