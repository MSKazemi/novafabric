"""The chart keeps its data volumes when the release is uninstalled (issue #226).

Capsules are evidence: a volume left behind can be deleted later, a deleted one cannot be
brought back. The OpenTofu module already protects its data disk by default
(``keep_disk_on_destroy``); without ``helm.sh/resource-policy: keep`` the chart's PVCs
were deleted by ``helm uninstall``, and with them, under the usual ``Delete`` reclaim
policy, every capsule and the registry. Helm also skips deleting a kept resource when an
upgrade or rollback would remove it, for example on ``persistence.enabled=false``.

The kind smoke (``scripts/helm_kind_smoke.sh``) proves the behaviour on a cluster:
uninstall, the PVC survives, and a reinstall of the same release adopts it with its data.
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
SMOKE = REPO / "scripts" / "helm_kind_smoke.sh"
KEEP = "helm.sh/resource-policy"

#: A fixed test value, never a real credential; the bundled Postgres needs one to render.
DB_PASSWORD = "chart-test-only"

helm_required = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _render(*overrides: str) -> subprocess.CompletedProcess[str]:
    cmd = ["helm", "template", "t", str(CHART), "--set", f"postgres.auth.password={DB_PASSWORD}"]
    for override in overrides:
        cmd += ["--set", override]
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def _pvcs(*overrides: str) -> dict[str, dict[str, Any]]:
    result = _render(*overrides)
    assert result.returncode == 0, result.stderr
    docs = [d for d in yaml.safe_load_all(result.stdout) if d]
    return {d["metadata"]["name"]: d for d in docs if d.get("kind") == "PersistentVolumeClaim"}


def _policy(pvc: dict[str, Any]) -> str | None:
    annotations = pvc["metadata"].get("annotations") or {}
    value = annotations.get(KEEP)
    return value if isinstance(value, str) else None


@helm_required
def test_both_data_volumes_are_kept_by_default() -> None:
    pvcs = _pvcs()
    assert set(pvcs) == {"t-novafabric-data", "t-novafabric-postgres"}
    assert {name: _policy(pvc) for name, pvc in pvcs.items()} == {
        "t-novafabric-data": "keep",
        "t-novafabric-postgres": "keep",
    }


@helm_required
@pytest.mark.parametrize(
    ("override", "deleted", "kept"),
    [
        ("persistence.keepOnUninstall=false", "t-novafabric-data", "t-novafabric-postgres"),
        (
            "postgres.persistence.keepOnUninstall=false",
            "t-novafabric-postgres",
            "t-novafabric-data",
        ),
    ],
)
def test_each_volume_can_be_left_to_helm_deliberately(
    override: str, deleted: str, kept: str
) -> None:
    pvcs = _pvcs(override)
    assert _policy(pvcs[deleted]) is None
    assert _policy(pvcs[kept]) == "keep"


@helm_required
def test_a_null_keeps_the_volumes() -> None:
    """``--set x=null`` removes the key; only an explicit false may drop the protection."""
    pvcs = _pvcs("persistence.keepOnUninstall=null", "postgres.persistence.keepOnUninstall=null")
    assert {_policy(pvc) for pvc in pvcs.values()} == {"keep"}


@helm_required
def test_a_non_boolean_is_refused_by_the_schema() -> None:
    for key in ("persistence.keepOnUninstall", "postgres.persistence.keepOnUninstall"):
        result = _render(f"{key}=maybe")
        assert result.returncode != 0, key
        assert "keepOnUninstall" in result.stderr, result.stderr


@helm_required
def test_no_data_volume_is_rendered_without_persistence() -> None:
    pvcs = _pvcs("persistence.enabled=false", "postgres.persistence.enabled=false")
    assert pvcs == {}


def test_the_values_file_states_the_default_and_the_way_out() -> None:
    values = yaml.safe_load((CHART / "values.yaml").read_text(encoding="utf-8"))
    assert values["persistence"]["keepOnUninstall"] is True
    assert values["postgres"]["persistence"]["keepOnUninstall"] is True


def test_the_kind_smoke_uninstalls_and_reinstalls_onto_the_kept_volume() -> None:
    text = SMOKE.read_text(encoding="utf-8")
    run = text[text.index("cmd_run() {") :]
    run = run[: run.index("\n}\n")]
    steps = [line.strip() for line in run.splitlines()[1:]]
    assert steps.index("uninstall_keeps_data") > steps.index("check_retention rollback")
    assert steps.index("reinstall") > steps.index("uninstall_keeps_data")
    assert steps.index("smoke reinstall") > steps.index("reinstall")
    assert steps.index("check_retention reinstall") > steps.index("smoke reinstall")
    # The leak check stays last, so it also reads the reinstalled release's logs and manifest.
    assert steps.index("leak_check") > steps.index("check_retention reinstall")
