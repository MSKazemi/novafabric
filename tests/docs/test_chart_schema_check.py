"""The chart's Kubernetes-schema check fails when it should (#224).

``scripts/chart_schema_check.sh`` renders the chart with five value sets and runs
kubeconform over the renders in ``release-toolchain.yml``. These tests run the script
with stub ``helm`` and ``kubeconform`` binaries, so no cluster, chart toolchain or
network is needed. They pin the failure modes that would otherwise pass quietly: a
refused render (kubeconform reads an empty input as valid), a render that lost a
resource, and a schema source that floats.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

yaml = pytest.importorskip("yaml")

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "chart_schema_check.sh"
WORKFLOW = REPO / ".github" / "workflows" / "release-toolchain.yml"

_KINDS = [
    "Deployment",
    "Service",
    "ServiceAccount",
    "PersistentVolumeClaim",
    "Secret",
    "NetworkPolicy",
    "Ingress",
    "PodDisruptionBudget",
    "Route",
]

# helm stub: records each call's arguments (one line per call), prints one document
# per kind, minus $STUB_OMIT; exits 1 when its arguments contain $STUB_FAIL_ON.
_HELM = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB_HELM_ARGS"
if [ -n "${STUB_FAIL_ON:-}" ]; then
  case " $* " in *"$STUB_FAIL_ON"*) echo "Error: refusing to render" >&2; exit 1;; esac
fi
for k in KINDS; do
  [ "$k" = "${STUB_OMIT:-}" ] && continue
  printf -- '---\\nkind: %s\\nmetadata:\\n  name: x\\n' "$k"
done
""".replace("KINDS", " ".join(_KINDS))

# kubeconform stub: records its arguments; exits $STUB_KC_EXIT.
_KUBECONFORM = """#!/bin/sh
printf '%s\\n' "$@" > "$STUB_KC_ARGS"
exit "${STUB_KC_EXIT:-0}"
"""


def _helm_calls(tmp_path: Path) -> list[str]:
    return (tmp_path / "helm-args").read_text().splitlines()


def _run(tmp_path: Path, **env: str) -> tuple[subprocess.CompletedProcess[str], list[str] | None]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in (("helm", _HELM), ("kubeconform", _KUBECONFORM)):
        stub = bin_dir / name
        stub.write_text(body)
        stub.chmod(0o755)
    args_file = tmp_path / "kc-args"
    full_env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "STUB_KC_ARGS": str(args_file),
        "STUB_HELM_ARGS": str(tmp_path / "helm-args"),
        **env,
    }
    proc = subprocess.run(
        ["bash", str(SCRIPT), str(tmp_path / "out")],
        cwd=REPO,
        env=full_env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    args = args_file.read_text().splitlines() if args_file.exists() else None
    return proc, args


def test_seven_renders_are_validated_strictly_at_a_pinned_schema_commit(tmp_path: Path) -> None:
    proc, args = _run(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert args is not None
    assert "-strict" in args
    assert args[args.index("-skip") + 1] == "Route"
    assert args[args.index("-kubernetes-version") + 1] == "1.37.0"
    location = args[args.index("-schema-location") + 1]
    assert "/kubernetes-json-schema/e62c03bd5a52fd34ff6ac28d083e2a300e0ae7c1/" in location
    assert "/master/" not in location
    renders = sorted(Path(a).name for a in args if a.endswith(".yaml"))
    assert renders == [
        "branches-bundled-postgres.yaml",
        "branches-external-postgres.yaml",
        "dashboard.yaml",
        "optional-bundled-postgres.yaml",
        "optional-external-postgres.yaml",
        "production.yaml",
        "stock.yaml",
    ]


def test_a_refused_render_fails_before_kubeconform_runs(tmp_path: Path) -> None:
    # Piped, this would have been "0 resources, 0 invalid" and a green check.
    proc, args = _run(tmp_path, STUB_FAIL_ON="mode=dashboard")
    assert proc.returncode != 0
    assert "helm template failed for the 'dashboard' values" in proc.stderr
    assert args is None


@pytest.mark.parametrize(
    "kind",
    [
        "Deployment",
        "Service",
        "PersistentVolumeClaim",
        "Ingress",
        "NetworkPolicy",
        "PodDisruptionBudget",
        "Secret",
        "Route",
    ],
)
def test_a_render_missing_a_resource_fails(tmp_path: Path, kind: str) -> None:
    proc, args = _run(tmp_path, STUB_OMIT=kind)
    assert proc.returncode != 0
    assert f"has no {kind}" in proc.stderr
    assert args is None


def test_a_schema_violation_fails_the_check(tmp_path: Path) -> None:
    proc, args = _run(tmp_path, STUB_KC_EXIT="1")
    assert args is not None
    assert proc.returncode == 1


def test_a_floating_schema_ref_is_refused(tmp_path: Path) -> None:
    proc, args = _run(tmp_path, SCHEMA_COMMIT="master")
    assert proc.returncode == 2
    assert args is None


def _chart_steps() -> list[dict[str, Any]]:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return [s for s in doc["jobs"]["chart-toolchain"]["steps"] if isinstance(s, dict)]


def test_the_toolchain_job_runs_the_check_with_a_verified_binary() -> None:
    steps = _chart_steps()
    names = [s.get("name") for s in steps]
    step = steps[names.index("Validate rendered manifests against the Kubernetes schemas")]
    assert names.index("Lint chart") < names.index(step["name"]) < names.index("Package chart")
    run = step["run"]
    assert step["env"]["KUBECONFORM_VERSION"] == "v0.8.0"
    assert len(step["env"]["KUBECONFORM_SHA256"]) == 64
    # Verified before it is unpacked, and unpacked before it runs.
    assert run.index("sha256sum -c -") < run.index("tar -xzf") < run.index("chart_schema_check.sh")
    assert "set -euo pipefail" in run
    assert "${{" not in run


def test_editing_the_script_triggers_the_toolchain_job() -> None:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    on = doc.get("on", doc.get(True))
    for event in ("pull_request", "push"):
        assert "scripts/chart_schema_check.sh" in on[event]["paths"], event


@pytest.mark.parametrize(
    ("flag", "renders"),
    [
        # Every optional resource, the ones the kind checks look for.
        ("ingress.enabled=true", 3),
        ("networkPolicy.enabled=true", 2),
        ("podDisruptionBudget.enabled=true", 2),
        ("mode=dashboard", 2),
        ("values-production.yaml", 1),
        ("values-openshift.yaml", 1),
        ("route.enabled=true", 1),
        # The branches only the two `branches-*` renders reach.
        ("imagePullSecrets[0].name=regcred", 1),
        ("serviceAccount.create=false", 1),
        ("image.digest=sha256:", 1),
        ("securityContext.readOnlyRootFilesystem=true", 1),
        ("extraVolumes[0].name=extra", 1),
        ("postgres.auth.existingSecret=nova-pg", 1),
        ("postgres.persistence.enabled=false", 1),
        ("externalDatabase.password=", 1),
        ("serve.extraArgs[0]=", 1),
        ("tolerations[0].key=dedicated", 1),
    ],
)
def test_each_branch_is_switched_on_by_some_render(tmp_path: Path, flag: str, renders: int) -> None:
    """The stub prints every kind regardless, so the flags are checked directly."""
    proc, _ = _run(tmp_path)
    assert proc.returncode == 0, proc.stderr
    calls = _helm_calls(tmp_path)
    assert len(calls) == 7
    assert sum(flag in call for call in calls) >= renders, flag
