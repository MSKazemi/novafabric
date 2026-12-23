"""The JanusGraph chart keeps its volume on uninstall and can be upgraded.

Its one PersistentVolumeClaim is ReadWriteOnce and BerkeleyJE locks its directory, so
the default rolling update started a second pod that could never take over. The claim
also carried no ``helm.sh/resource-policy: keep``, so ``helm uninstall`` deleted the
lineage graph with it.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

CHART = Path(__file__).resolve().parents[2] / "deploy" / "helm" / "janusgraph"


def _template() -> str:
    return (CHART / "templates" / "deployment.yaml").read_text(encoding="utf-8")


def test_the_old_pod_stops_before_the_new_one_starts() -> None:
    assert "\n  strategy:\n    type: Recreate\n" in _template()


def test_the_claim_is_kept_unless_explicitly_turned_off() -> None:
    values = yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))
    assert values["persistence"]["keepOnUninstall"] is True
    claim = _template().split("kind: PersistentVolumeClaim", 1)[1]
    assert "{{- if ne .Values.persistence.keepOnUninstall false }}" in claim
    assert "helm.sh/resource-policy: keep" in claim


def _claim(*args: str) -> dict[str, Any]:
    out = subprocess.run(
        ["helm", "template", "jg", str(CHART), *args], capture_output=True, text=True, check=True
    ).stdout
    claim: dict[str, Any]
    (claim,) = [
        d for d in yaml.safe_load_all(out) if d and d["kind"] == "PersistentVolumeClaim"
    ]
    return claim


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
@pytest.mark.parametrize(
    ("args", "policy"),
    [((), "keep"), (("--set", "persistence.keepOnUninstall=false"), None)],
    ids=["default", "opted-out"],
)
def test_rendered_claim_annotation(args: tuple[str, ...], policy: str | None) -> None:
    annotations = _claim(*args)["metadata"].get("annotations") or {}
    assert annotations.get("helm.sh/resource-policy") == policy
