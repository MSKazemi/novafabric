"""The Helm chart under OpenShift's ``restricted-v2`` SCC (static checks only).

No cluster is involved. The checks use the model in ``_scc_restricted_v2.py``. The
YAML-level tests run everywhere; the ``helm template`` tests run where ``helm`` is
installed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml

from ._scc_restricted_v2 import manifest_violations, pod_violations

REPO = Path(__file__).resolve().parents[2]
CHART = REPO / "deploy" / "helm" / "novafabric"
FIXTURES = REPO / "tests" / "fixtures" / "openshift_scc"
OVERLAY = CHART / "values-openshift.yaml"
PRODUCTION = CHART / "values-production.yaml"

helm_required = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")

EXPECTED_DENIALS = {
    "pinned-uid": ["pod: runAsUser"],
    "pinned-fsgroup": ["pod: fsGroup"],
    "privileged": ["container app: privileged"],
    "escalation": ["container app: allowPrivilegeEscalation"],
    "added-capability": ["container app: capabilities.add"],
    "host-network": ["pod: hostNetwork"],
    "host-path": ["volume host: type"],
    "host-port": ["container app: hostPort"],
}


def _load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _documents(text: str) -> list[Any]:
    return [doc for doc in yaml.safe_load_all(text) if doc]


def _coalesce(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """Helm's map coalescing: the overlay wins, and a null removes the key."""
    out = dict(base)
    for key, value in over.items():
        if value is None:
            out.pop(key, None)
        elif isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _coalesce(out[key], value)
        else:
            out[key] = value
    return out


# ---------------------------------------------------------------------------
# The model, against golden manifests
# ---------------------------------------------------------------------------


def test_the_allowed_manifest_is_accepted() -> None:
    documents = _documents((FIXTURES / "allowed.yaml").read_text(encoding="utf-8"))
    assert manifest_violations(documents) == {"allowed": []}


def test_each_denied_manifest_is_rejected_for_its_one_reason() -> None:
    documents = _documents((FIXTURES / "denied.yaml").read_text(encoding="utf-8"))
    assert manifest_violations(documents) == EXPECTED_DENIALS


def test_a_uid_inside_the_namespace_range_is_accepted() -> None:
    assert pod_violations({"securityContext": {"runAsUser": 1_000_660_000}}) == []


# ---------------------------------------------------------------------------
# Values level
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", [("podSecurityContext",), ("postgres", "podSecurityContext")])
def test_stock_values_are_denied_and_the_overlay_fixes_them(path: tuple[str, ...]) -> None:
    stock: Any = _load(CHART / "values.yaml")
    merged: Any = _coalesce(stock, _load(OVERLAY))
    for key in path:
        stock, merged = stock[key], merged[key]
    assert pod_violations({"securityContext": stock}) == ["pod: runAsUser", "pod: fsGroup"]
    assert pod_violations({"securityContext": merged}) == []
    assert not {"runAsUser", "runAsGroup", "fsGroup"} & set(merged)


@pytest.mark.parametrize("base", [None, PRODUCTION], ids=["stock", "production"])
def test_the_overlay_passes_the_values_schema(base: Path | None) -> None:
    values = _load(CHART / "values.yaml")
    if base is not None:
        values = _coalesce(values, _load(base))
    schema = json.loads((CHART / "values.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(_coalesce(values, _load(OVERLAY)), schema)


def test_the_overlay_keeps_state_off_the_read_only_root() -> None:
    overlay = _load(OVERLAY)
    env = {entry["name"]: entry["value"] for entry in overlay["extraEnv"]}
    production = {entry["name"] for entry in _load(PRODUCTION)["extraEnv"]}
    assert production <= set(env), "the overlay replaces the list, so it must repeat these"
    assert env["HOME"] == "/home/nova"
    # getpass.getuser() raises for a UID with no passwd entry unless this is set.
    assert env["LOGNAME"] == "nova"
    assert env["NOVAFABRIC_KEYRING_DIR"].startswith("/data/")
    assert overlay["securityContext"]["readOnlyRootFilesystem"] is True


def test_the_route_is_off_by_default_and_never_allows_plain_http() -> None:
    stock = _load(CHART / "values.yaml")
    assert stock["route"]["enabled"] is False
    assert stock["route"]["insecureEdgeTerminationPolicy"] == "Redirect"
    schema = json.loads((CHART / "values.schema.json").read_text(encoding="utf-8"))
    bad = _coalesce(stock, {"route": {"insecureEdgeTerminationPolicy": "Allow"}})
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, schema)


def test_the_route_template_takes_no_key_material() -> None:
    template = (CHART / "templates" / "route.yaml").read_text(encoding="utf-8")
    assert "termination: edge" in template
    for field in ("key:", "certificate:", "caCertificate:"):
        assert field not in template


# ---------------------------------------------------------------------------
# helm template
# ---------------------------------------------------------------------------


def _render(*args: str) -> list[Any]:
    proc = subprocess.run(
        ["helm", "template", "nova", str(CHART), *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return _documents(proc.stdout)


_EVAL = ("--set", "postgres.auth.password=render-only")
_EXTERNAL = (
    "-f",
    str(PRODUCTION),
    "-f",
    str(OVERLAY),
    "--set",
    "externalDatabase.host=pg.example.invalid",
    "--set",
    "externalDatabase.existingSecret=nova-db",
)


@helm_required
def test_the_stock_render_is_denied() -> None:
    found = manifest_violations(_render(*_EVAL))
    assert found
    assert all("pod: runAsUser" in reasons for reasons in found.values())


@helm_required
@pytest.mark.parametrize(
    "args", [("-f", str(OVERLAY), *_EVAL), _EXTERNAL], ids=["bundled-postgres", "production"]
)
def test_the_overlay_render_is_accepted(args: tuple[str, ...]) -> None:
    found = manifest_violations(_render(*args))
    assert found
    assert all(reasons == [] for reasons in found.values()), found


@helm_required
def test_the_render_asks_for_no_rbac_or_scc() -> None:
    kinds = {doc["kind"] for doc in _render(*_EXTERNAL, "--set", "route.enabled=true")}
    assert not kinds & {
        "Role",
        "RoleBinding",
        "ClusterRole",
        "ClusterRoleBinding",
        "SecurityContextConstraints",
    }


@helm_required
def test_the_route_points_at_the_service_with_edge_tls() -> None:
    documents = _render(*_EXTERNAL, "--set", "route.enabled=true")
    (route,) = [doc for doc in documents if doc["kind"] == "Route"]
    (service,) = [doc for doc in documents if doc["kind"] == "Service"]
    assert route["spec"]["to"]["name"] == service["metadata"]["name"]
    assert route["spec"]["port"]["targetPort"] == "http"
    assert route["spec"]["tls"] == {
        "termination": "edge",
        "insecureEdgeTerminationPolicy": "Redirect",
    }
    assert not [doc for doc in _render(*_EXTERNAL) if doc["kind"] == "Route"]


_DIGEST = "sha256:" + "a" * 64


@helm_required
def test_require_digest_refuses_an_image_named_by_tag_alone() -> None:
    args = ["helm", "template", "nova", str(CHART), *_EXTERNAL, "--set", "image.requireDigest=true"]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode != 0 and "image.digest is empty" in proc.stderr
    documents = _render(*_EXTERNAL, "--set", "image.requireDigest=true",
                        "--set", f"image.digest={_DIGEST}")
    (deployment,) = [d for d in documents if d["kind"] == "Deployment"]
    pod = deployment["spec"]["template"]["spec"]
    images = [c["image"] for c in pod["containers"] + pod.get("initContainers", [])]
    assert images and all(image.endswith("@" + _DIGEST) for image in images)


@helm_required
def test_require_digest_covers_the_bundled_postgres() -> None:
    args = ["helm", "template", "nova", str(CHART), *_EVAL, "--set", "image.requireDigest=true",
            "--set", f"image.digest={_DIGEST}"]
    # The chart's default postgres.image names a digest, so it renders.
    pinned = subprocess.run(args, capture_output=True, text=True, timeout=60, check=False)
    assert pinned.returncode == 0, pinned.stderr

    args += ["--set", "postgres.image=postgres:16-alpine"]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode != 0 and "postgres.image names no digest" in proc.stderr
