"""The Helm chart ships no default database password, and pins Postgres by digest.

The bundled evaluation Postgres used to default to the password ``nova``, so
every install that never overrode it shared one credential. The default is now
empty and rendering fails, with the one-line fix, until the operator sets
``postgres.auth.password``, names ``postgres.auth.existingSecret``, or disables
the bundled Postgres. The chart deliberately does not generate a password with
``lookup``: that returns nothing under ``helm template`` and most GitOps
controllers, and a new password on an existing volume locks the server out
(Postgres applies it only when it first creates its data directory).

The YAML/text tests run everywhere (the unit shards have no ``helm``); the
``helm template`` tests run where ``helm`` is installed. The release-toolchain
workflow renders the chart with real Helm.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
CHART = REPO / "deploy" / "helm" / "novafabric"
STOCK = CHART / "values.yaml"
SCHEMA = CHART / "values.schema.json"
TEMPLATES = CHART / "templates"
DEV_COMPOSE = REPO / "deploy" / "docker" / "docker-compose.yml"
RELEASE_COMPOSE = REPO / "deploy" / "docker" / "release" / "compose.yaml"
TOOLCHAIN = REPO / ".github" / "workflows" / "release-toolchain.yml"
PUBLISH_CHART = REPO / ".github" / "workflows" / "publish-chart.yml"
MAKEFILE = REPO / "Makefile"

FIX = "--set postgres.auth.password=$(openssl rand -hex 32)"

helm_required = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


# ---------------------------------------------------------------------------
# YAML / text level — runs without helm
# ---------------------------------------------------------------------------


def test_stock_values_carry_no_database_password() -> None:
    auth = _load(STOCK)["postgres"]["auth"]
    assert auth["password"] == ""
    assert auth["existingSecret"] == ""
    assert auth["existingSecretPasswordKey"] == "password"


def test_the_guard_is_wired_into_every_template_that_uses_the_password() -> None:
    """Helm renders templates independently; any one of them may fail first."""
    for name in ("deployment.yaml", "secret-db.yaml", "postgres.yaml"):
        text = (TEMPLATES / name).read_text(encoding="utf-8")
        assert '{{- include "novafabric.assertDbPassword" . -}}' in text, name
        # The production guard keeps its clearer message: it runs first.
        assert text.index("assertExistingSecret") < text.index("assertDbPassword"), name


def test_the_guard_message_carries_the_fix_and_the_upgrade_warning() -> None:
    helpers = (TEMPLATES / "_helpers.tpl").read_text(encoding="utf-8")
    assert '{{- define "novafabric.assertDbPassword" -}}' in helpers
    assert FIX in helpers
    assert "`nova` if you never changed the old default" in helpers
    assert "only when it first creates its data directory" in helpers


def test_the_chart_never_generates_a_password_with_lookup() -> None:
    for path in TEMPLATES.iterdir():
        text = path.read_text(encoding="utf-8").replace("`lookup`", "")
        assert "randAlphaNum" not in text, path.name
        # The one lookup reads the running release's chart version for the upgrade
        # check; none reads a Secret.
        calls = re.findall(r"\blookup\b[^\n]*", text)
        assert all(c.startswith('lookup "apps/v1" "Deployment" ') for c in calls), path.name


def test_schema_types_the_new_keys() -> None:
    postgres = json.loads(SCHEMA.read_text(encoding="utf-8"))["properties"]["postgres"]
    auth = postgres["properties"]["auth"]["properties"]
    assert auth["password"] == {"type": "string"}
    assert auth["existingSecret"] == {"type": "string"}
    assert auth["existingSecretPasswordKey"]["minLength"] == 1
    assert postgres["properties"]["podSecurityContext"] == {"type": "object"}
    assert postgres["properties"]["securityContext"] == {"type": "object"}


def test_postgres_image_is_pinned_by_digest_and_equal_everywhere() -> None:
    chart_image = _load(STOCK)["postgres"]["image"]
    name, _, digest = chart_image.partition("@")
    assert name == "postgres:16-alpine"
    assert digest.startswith("sha256:") and len(digest) == len("sha256:") + 64
    for compose in (DEV_COMPOSE, RELEASE_COMPOSE):
        image = _load(compose)["services"]["postgres"]["image"]
        assert image == chart_image, f"{compose.relative_to(REPO)}: {image} != chart {chart_image}"


def test_bundled_postgres_runs_as_the_image_user_without_capabilities() -> None:
    postgres = _load(STOCK)["postgres"]
    pod = postgres["podSecurityContext"]
    assert pod["runAsNonRoot"] is True
    assert pod["runAsUser"] == pod["runAsGroup"] == pod["fsGroup"] == 70
    assert pod["seccompProfile"] == {"type": "RuntimeDefault"}
    container = postgres["securityContext"]
    assert container["allowPrivilegeEscalation"] is False
    assert container["capabilities"] == {"drop": ["ALL"]}


def test_ci_renders_the_stock_chart_with_a_password() -> None:
    """Every CI/Makefile render of the stock chart must pass a password."""
    workflow = yaml.safe_load(TOOLCHAIN.read_text(encoding="utf-8"))
    steps = [s for job in workflow["jobs"].values() for s in job.get("steps", [])]
    (render,) = [s for s in steps if s.get("name") == "Render production values"]
    stock_lines = [line for line in render["run"].splitlines() if "stock=$(helm template" in line]
    assert stock_lines, "the stock render line moved; update this test"
    assert all("postgres.auth.password=" in line for line in stock_lines), stock_lines
    makefile = MAKEFILE.read_text(encoding="utf-8")
    target = makefile.split("helm-template:", 1)[1].split("\n\n", 1)[0]
    first_render = target.splitlines()[1]
    assert "postgres.auth.password" in first_render, first_render


def test_every_stock_lint_passes_a_password() -> None:
    """Without one, the guard's `fail` is only logged in lint mode: nothing is checked."""
    lint_lines: list[str] = []
    for workflow_path in (TOOLCHAIN, PUBLISH_CHART):
        workflow = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
        for job in workflow["jobs"].values():
            for step in job.get("steps", []):
                lint_lines += [
                    line
                    for line in str(step.get("run", "")).splitlines()
                    if "helm lint deploy/helm/novafabric" in line
                ]
    lint_lines += [
        line
        for line in MAKEFILE.read_text(encoding="utf-8").splitlines()
        if "helm lint deploy/helm/novafabric" in line
    ]
    assert len(lint_lines) >= 3, lint_lines
    assert all("postgres.auth.password=" in line for line in lint_lines), lint_lines


def test_the_chart_secret_is_named_by_the_shared_helper() -> None:
    """Every consumer reads novafabric.dbSecretName (truncated to 63); so must the Secret."""
    secret = (TEMPLATES / "secret-db.yaml").read_text(encoding="utf-8")
    assert 'name: {{ include "novafabric.dbSecretName" . }}' in secret
    assert 'printf "%s-db"' not in secret


# ---------------------------------------------------------------------------
# helm template — runs where helm is installed
# ---------------------------------------------------------------------------


def _render(*overrides: str) -> subprocess.CompletedProcess[str]:
    cmd = ["helm", "template", "t", str(CHART)]
    for override in overrides:
        cmd += ["--set", override]
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def _docs(stdout: str) -> list[dict[str, Any]]:
    return [d for d in yaml.safe_load_all(stdout) if isinstance(d, dict)]


def _postgres_pod(docs: list[dict[str, Any]]) -> dict[str, Any]:
    (deploy,) = [
        d
        for d in docs
        if d["kind"] == "Deployment"
        and d["metadata"]["labels"].get("app.kubernetes.io/component") == "postgres"
    ]
    pod: dict[str, Any] = deploy["spec"]["template"]["spec"]
    return pod


def _env(container: dict[str, Any], name: str) -> dict[str, Any]:
    (entry,) = [e for e in container["env"] if e["name"] == name]
    return entry


@helm_required
def test_no_password_refuses_to_render_with_the_fix() -> None:
    result = _render()
    assert result.returncode != 0, "the stock chart rendered without a database password"
    assert "the bundled Postgres has no password" in result.stderr
    assert FIX in result.stderr
    assert "UPGRADING an existing install" in result.stderr
    assert "`nova` if you never changed the old default" in result.stderr


@helm_required
def test_an_upgrade_without_a_password_is_refused_too() -> None:
    result = subprocess.run(
        [
            "helm",
            "template",
            "t",
            str(CHART),
            "--is-upgrade",
            "--set",
            "upgradeAcknowledged=true",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "the bundled Postgres has no password" in result.stderr


@helm_required
def test_a_password_renders_and_reaches_both_containers() -> None:
    result = _render("postgres.auth.password=s3cret-value")
    assert result.returncode == 0, result.stderr
    docs = _docs(result.stdout)
    (secret,) = [d for d in docs if d["kind"] == "Secret"]
    assert secret["metadata"]["name"] == "t-novafabric-db"
    assert secret["stringData"]["password"] == "s3cret-value"
    pod = _postgres_pod(docs)
    ref = _env(pod["containers"][0], "POSTGRES_PASSWORD")["valueFrom"]["secretKeyRef"]
    assert ref == {"name": "t-novafabric-db", "key": "password"}


@helm_required
def test_a_long_release_name_keeps_the_secret_name_and_its_references_equal() -> None:
    release = "r" * 53  # Helm's maximum release name length
    result = subprocess.run(
        ["helm", "template", release, str(CHART), "--set", "postgres.auth.password=x"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    docs = _docs(result.stdout)
    (secret,) = [d for d in docs if d["kind"] == "Secret"]
    name = secret["metadata"]["name"]
    assert len(name) <= 63, name
    refs = {
        env["valueFrom"]["secretKeyRef"]["name"]
        for d in docs
        if d["kind"] == "Deployment"
        for c in d["spec"]["template"]["spec"]["containers"]
        + d["spec"]["template"]["spec"].get("initContainers", [])
        for env in c.get("env", [])
        if env["name"] in {"PGPASSWORD", "POSTGRES_PASSWORD"}
    }
    assert refs == {name}


@helm_required
def test_an_existing_secret_renders_without_a_chart_managed_secret() -> None:
    result = _render(
        "postgres.auth.existingSecret=nova-pg", "postgres.auth.existingSecretPasswordKey=pw"
    )
    assert result.returncode == 0, result.stderr
    docs = _docs(result.stdout)
    assert not [d for d in docs if d["kind"] == "Secret"]
    pod = _postgres_pod(docs)
    ref = _env(pod["containers"][0], "POSTGRES_PASSWORD")["valueFrom"]["secretKeyRef"]
    assert ref == {"name": "nova-pg", "key": "pw"}
    (app,) = [
        d
        for d in docs
        if d["kind"] == "Deployment"
        and d["metadata"]["labels"].get("app.kubernetes.io/component") != "postgres"
    ]
    (nova,) = [c for c in app["spec"]["template"]["spec"]["containers"] if c["name"] == "nova"]
    assert _env(nova, "PGPASSWORD")["valueFrom"]["secretKeyRef"] == {"name": "nova-pg", "key": "pw"}


@helm_required
def test_password_and_existing_secret_together_are_refused() -> None:
    result = _render("postgres.auth.password=x", "postgres.auth.existingSecret=nova-pg")
    assert result.returncode != 0
    assert "both postgres.auth.password and postgres.auth.existingSecret" in result.stderr


@helm_required
def test_an_external_database_needs_no_bundled_password() -> None:
    result = _render(
        "postgres.enabled=false",
        "externalDatabase.host=pg.example.invalid",
        "externalDatabase.existingSecret=nova-db",
    )
    assert result.returncode == 0, result.stderr


@helm_required
def test_production_guard_message_still_wins_over_the_password_guard() -> None:
    cmd = [
        "helm",
        "template",
        "t",
        str(CHART),
        "-f",
        str(CHART / "values-production.yaml"),
        "--set",
        "externalDatabase.host=pg.example.invalid",
        "--set",
        "externalDatabase.existingSecret=nova-db",
        "--set",
        "postgres.enabled=true",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "requireExistingSecret=true but postgres.enabled=true" in result.stderr


@helm_required
def test_bundled_postgres_pod_renders_the_security_context() -> None:
    result = _render("postgres.auth.password=x")
    assert result.returncode == 0, result.stderr
    pod = _postgres_pod(_docs(result.stdout))
    assert pod["securityContext"]["runAsUser"] == 70
    assert pod["securityContext"]["fsGroupChangePolicy"] == "OnRootMismatch"
    container = pod["containers"][0]
    assert container["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    assert container["image"] == _load(STOCK)["postgres"]["image"]


@helm_required
def test_the_postgres_security_context_can_be_switched_off() -> None:
    result = _render(
        "postgres.auth.password=x",
        "postgres.podSecurityContext=null",
        "postgres.securityContext=null",
    )
    assert result.returncode == 0, result.stderr
    pod = _postgres_pod(_docs(result.stdout))
    assert "securityContext" not in pod
    assert "securityContext" not in pod["containers"][0]
