"""The optional GKE values overlay and the GCP example's IAM notes (#241).

Neither has run on Google Cloud. These tests check what can be checked offline: the overlay only
pins settings the stock chart already has, it exposes nothing and grants no cloud identity, and
the documentation says it is unverified, how to clean up and that a real run needs approval.
The ``helm template`` test runs where ``helm`` is installed; the ``release-toolchain`` workflow
renders the overlay with real Helm.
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
CHART = REPO / "deploy" / "helm" / "novafabric"
GKE = CHART / "values-gke.yaml"
STOCK = CHART / "values.yaml"
PROD = CHART / "values-production.yaml"
CHART_README = CHART / "README.md"
TOOLCHAIN = REPO / ".github" / "workflows" / "release-toolchain.yml"
EXAMPLE = REPO / "deploy" / "iac" / "examples" / "gcp-compute"
SECTION = "Google Kubernetes Engine values (experimental, not run on GKE)"


def _leaves(value: Any, prefix: str = "") -> dict[str, Any]:
    if not isinstance(value, dict):
        return {prefix: value}
    found: dict[str, Any] = {}
    for key, child in value.items():
        found.update(_leaves(child, f"{prefix}.{key}" if prefix else key))
    return found


def _section(path: Path, title: str) -> str:
    text = path.read_text(encoding="utf-8")
    start = text.index(f"\n## {title}\n")
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else None]


def test_the_overlay_pins_storage_and_exposure_and_nothing_else() -> None:
    # An exact set: anything more could weaken values-production.yaml underneath it.
    assert _leaves(yaml.safe_load(GKE.read_text(encoding="utf-8"))) == {
        "persistence.storageClass": "standard-rwo",
        "service.type": "ClusterIP",
        "ingress.enabled": False,
    }


def test_every_overlay_key_exists_in_the_stock_values() -> None:
    # Helm ignores a misspelt key without a word.
    stock = _leaves(yaml.safe_load(STOCK.read_text(encoding="utf-8")))
    assert set(_leaves(yaml.safe_load(GKE.read_text(encoding="utf-8")))) <= set(stock)


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
def test_the_overlay_renders_on_top_of_the_production_values() -> None:
    done = subprocess.run(
        [
            "helm",
            "template",
            "nova",
            str(CHART),
            "-f",
            str(PROD),
            "-f",
            str(GKE),
            "--set",
            "externalDatabase.host=pg.example.invalid",
            "--set",
            "externalDatabase.existingSecret=nova-db",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    docs = [d for d in yaml.safe_load_all(done.stdout) if d]
    by_kind = {d["kind"]: d for d in docs}
    assert by_kind["PersistentVolumeClaim"]["spec"]["storageClassName"] == "standard-rwo"
    assert by_kind["Service"]["spec"]["type"] == "ClusterIP"
    assert "Ingress" not in by_kind


def test_ci_renders_the_overlay_with_real_helm() -> None:
    workflow = TOOLCHAIN.read_text(encoding="utf-8")
    assert '-f "$prod" -f "$chart/values-gke.yaml"' in workflow


def test_the_guide_says_unverified_and_gives_cleanup_and_the_gate() -> None:
    section = _section(CHART_README, SECTION)
    assert "has not installed the chart on GKE" in section
    for command in (
        "-f deploy/helm/novafabric/values-production.yaml",
        "-f deploy/helm/novafabric/values-gke.yaml",
        "helm uninstall",
        "kubectl delete pvc",
        "gcloud compute disks list",
    ):
        assert command in section, command
    assert "#real-provider-test-gate" in section
    # The annotation GKE Ingress needs; className alone is ignored by it.
    assert "kubernetes.io/ingress.class" in section


def test_the_iam_notes_cover_every_resource_the_example_creates() -> None:
    created = set(
        re.findall(r'^resource "(google_[a-z_]+)"', (EXAMPLE / "main.tf").read_text(), re.M)
    )
    # A new resource type needs its role added to the README table first.
    assert created == {
        "google_compute_disk",
        "google_compute_firewall",
        "google_compute_instance",
    }
    section = _section(EXAMPLE / "README.md", "IAM for the person who applies")
    for role in (
        "roles/compute.instanceAdmin.v1",
        "roles/compute.securityAdmin",
        "roles/iam.serviceAccountUser",
    ):
        assert role in section, role
    for basic in ("roles/owner", "roles/editor"):
        assert basic not in section, basic
