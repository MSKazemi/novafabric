"""The chart's ``resources`` value covers the migration init container too.

The chart README documents ``resources`` as the pod's resources, but only the
``nova`` app container received them: the ``migrate`` init container had no
requests or limits. In a namespace whose ResourceQuota requires limits, the
API server rejects such a pod outright, and elsewhere the migration ran with
no memory bound. Init containers run before the app container, so giving the
init container the same values does not raise the pod's effective request.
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
TEMPLATE = CHART / "templates" / "deployment.yaml"

#: The chart refuses to render the bundled Postgres without a password; a fixed
#: test value, never a real credential.
DB_PASSWORD = "chart-test-only"

helm_required = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _block(text: str, start: str, end: str) -> str:
    begin = text.index(start)
    return text[begin : text.index(end, begin)]


def test_both_containers_take_the_resources_value() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    init = _block(text, "initContainers:", "\n      containers:")
    app = text[text.index("\n      containers:") :]
    pattern = re.compile(r"resources:\s*\n\s*\{\{-\s*toYaml \.Values\.resources \| nindent 12 \}\}")
    assert pattern.search(init), "the migrate init container sets no resources"
    assert pattern.search(app), "the nova container sets no resources"


def _deployment(*sets: str) -> dict[str, Any]:
    cmd = ["helm", "template", "t", str(CHART), "--set", f"postgres.auth.password={DB_PASSWORD}"]
    for value in sets:
        cmd += ["--set", value]
    rendered = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert rendered.returncode == 0, rendered.stderr
    (deployment,) = [
        doc for doc in yaml.safe_load_all(rendered.stdout)
        if doc and doc.get("kind") == "Deployment"
        and "app.kubernetes.io/component" not in doc["metadata"]["labels"]
    ]
    assert isinstance(deployment, dict)
    return deployment


@helm_required
def test_the_rendered_init_container_has_the_stock_resources() -> None:
    spec = _deployment()["spec"]["template"]["spec"]
    (migrate,) = spec["initContainers"]
    (nova,) = spec["containers"]
    assert migrate["name"] == "migrate"
    assert migrate["resources"] == nova["resources"]
    assert migrate["resources"]["limits"]["memory"] == "1Gi"


@helm_required
def test_an_overridden_limit_reaches_the_init_container() -> None:
    spec = _deployment("resources.limits.memory=3Gi")["spec"]["template"]["spec"]
    (migrate,) = spec["initContainers"]
    assert migrate["resources"]["limits"]["memory"] == "3Gi"
