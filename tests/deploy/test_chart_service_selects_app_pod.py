"""The app Service reaches the app pod only, also with the bundled Postgres.

The Postgres pod carries the app's ``name`` and ``instance`` labels plus
``component: postgres``. A Service selector can only require labels, not their absence,
so the app pod needs a label of its own. The Deployments' ``matchLabels`` are immutable:
changing them would break ``helm upgrade``, so they are pinned here as they are.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
CHART = REPO / "deploy" / "helm" / "novafabric"

#: A fixed test value, never a real credential; the bundled Postgres needs one to render.
DB_PASSWORD = "chart-test-only"

APP = "t-novafabric"
PG = "t-novafabric-postgres"
BASE = {"app.kubernetes.io/name": "novafabric", "app.kubernetes.io/instance": "t"}

helm_required = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _render() -> list[dict[str, Any]]:
    cmd = ["helm", "template", "t", str(CHART)]
    cmd += ["--set", f"postgres.auth.password={DB_PASSWORD}"]
    cmd += ["--set", "networkPolicy.enabled=true", "--set", "podDisruptionBudget.enabled=true"]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def _one(docs: list[dict[str, Any]], kind: str, name: str) -> dict[str, Any]:
    (doc,) = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    return doc


def _selects(selector: dict[str, str], labels: dict[str, str]) -> bool:
    return selector.items() <= labels.items()


@helm_required
def test_each_service_selects_its_own_pod_only() -> None:
    docs = _render()
    pods = {
        name: _one(docs, "Deployment", name)["spec"]["template"]["metadata"]["labels"]
        for name in (APP, PG)
    }
    for service in (APP, PG):
        selector = _one(docs, "Service", service)["spec"]["selector"]
        assert [name for name, labels in pods.items() if _selects(selector, labels)] == [service]


@helm_required
def test_the_immutable_deployment_selectors_are_unchanged() -> None:
    docs = _render()
    assert _one(docs, "Deployment", APP)["spec"]["selector"] == {"matchLabels": BASE}
    assert _one(docs, "Deployment", PG)["spec"]["selector"] == {
        "matchLabels": {**BASE, "app.kubernetes.io/component": "postgres"}
    }


@helm_required
def test_the_app_pod_stays_under_its_network_policy_and_disruption_budget() -> None:
    """Both exclude Postgres by ``component`` DoesNotExist, so the app pod must not set it."""
    docs = _render()
    labels = _one(docs, "Deployment", APP)["spec"]["template"]["metadata"]["labels"]
    for selector in (
        _one(docs, "NetworkPolicy", APP)["spec"]["podSelector"],
        _one(docs, "PodDisruptionBudget", APP)["spec"]["selector"],
    ):
        assert _selects(selector["matchLabels"], labels)
        for expression in selector["matchExpressions"]:
            assert expression["operator"] == "DoesNotExist"
            assert expression["key"] not in labels


@pytest.mark.parametrize(
    "path",
    [
        "deploy/helm/novafabric/templates/NOTES.txt",
        "deploy/helm/novafabric/README.md",
        "docs/ops/server-deployment.md",
    ],
)
def test_the_token_is_read_through_the_service(path: str) -> None:
    """``exec deploy/<app>`` resolves by ``matchLabels``, which also match Postgres."""
    lines = (REPO / path).read_text(encoding="utf-8").splitlines()
    execs = [line for line in lines if "exec" in line and "-token" in line]
    assert execs
    assert [line for line in execs if "exec svc/" not in line] == []
