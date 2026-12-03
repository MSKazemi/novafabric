"""Issue #223 — chart hardening options and ``values.schema.json``.

Second slice of the production-safe Helm work (the first added
``values-production.yaml``, guarded by ``test_production_values.py``). It adds:

* ``image.digest`` — pin the image by content (``repository:tag@sha256:…``);
* ``serviceAccount.automount`` — no Kubernetes API token in the pod by default,
  because NovaFabric never calls the Kubernetes API;
* seccomp ``RuntimeDefault`` in the stock pod security context;
* an optional ingress-only ``NetworkPolicy`` (on in ``values-production.yaml``);
* an optional ``PodDisruptionBudget``;
* ``values.schema.json``, which Helm checks before rendering.

The YAML/JSON-level tests run everywhere (the unit shards have no ``helm``); the
``helm template`` tests run where ``helm`` is installed. The ``release-toolchain``
and ``helm-kind`` workflows lint, render and install the chart with real Helm, so
the schema is also exercised there on every pull request that touches the chart.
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

REPO = Path(__file__).resolve().parents[2]
CHART = REPO / "deploy" / "helm" / "novafabric"

#: The bundled Postgres has no default password; the chart refuses to render
#: without one. A fixed test value, never a real credential.
DB_PASSWORD = "chart-test-only"
STOCK = CHART / "values.yaml"
PROD = CHART / "values-production.yaml"
SCHEMA = CHART / "values.schema.json"
TEMPLATES = CHART / "templates"

DIGEST = "sha256:" + "0123456789abcdef" * 4
PROD_REQUIRED = (
    "--set",
    "externalDatabase.host=pg.example.invalid",
    "--set",
    "externalDatabase.existingSecret=nova-db",
)

helm_required = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{path} is not a YAML mapping"
    return data


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """Helm's values coalescing for maps: the overlay wins key by key."""
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            out[key] = _merge(base[key], value)
        else:
            out[key] = value
    return out


@pytest.fixture(scope="module")
def stock() -> dict[str, Any]:
    return _load(STOCK)


@pytest.fixture(scope="module")
def prod() -> dict[str, Any]:
    return _load(PROD)


@pytest.fixture(scope="module")
def validator() -> jsonschema.protocols.Validator:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    cls = jsonschema.validators.validator_for(schema, default=jsonschema.Draft202012Validator)
    cls.check_schema(schema)
    return cls(schema)


def _errors(validator: jsonschema.protocols.Validator, values: dict[str, Any]) -> list[str]:
    return [e.message for e in validator.iter_errors(values)]


# ---------------------------------------------------------------------------
# Stock and production defaults
# ---------------------------------------------------------------------------


def test_no_api_token_is_mounted_by_default(stock: dict[str, Any], prod: dict[str, Any]) -> None:
    assert stock["serviceAccount"]["automount"] is False
    assert prod["serviceAccount"]["automount"] is False


def test_nova_never_calls_the_kubernetes_api() -> None:
    """The automount default rests on this: no in-cluster Kubernetes client in src/."""
    needles = ("load_incluster_config", "/var/run/secrets/kubernetes.io/serviceaccount")
    hits = [
        f"{path.relative_to(REPO)}: {needle}"
        for path in (REPO / "src").rglob("*.py")
        for needle in needles
        if needle in path.read_text(encoding="utf-8", errors="replace")
    ]
    assert not hits, f"code now talks to the Kubernetes API; revisit automount: {hits}"


def test_stock_pod_uses_the_runtime_default_seccomp_profile(stock: dict[str, Any]) -> None:
    assert stock["podSecurityContext"]["seccompProfile"]["type"] == "RuntimeDefault"


def test_stock_options_are_off(stock: dict[str, Any]) -> None:
    assert stock["image"]["digest"] == ""
    assert stock["networkPolicy"]["enabled"] is False
    assert stock["networkPolicy"]["ingressFrom"] == []
    assert stock["podDisruptionBudget"]["enabled"] is False
    assert stock["podDisruptionBudget"]["maxUnavailable"] == 0


def test_production_enables_the_network_policy(prod: dict[str, Any]) -> None:
    assert prod["networkPolicy"]["enabled"] is True


def test_production_leaves_the_digest_to_the_operator(prod: dict[str, Any]) -> None:
    """The digest is per release, so the file cannot carry one; it must not carry a fake one."""
    assert prod["image"]["digest"] == ""


def test_templates_wire_the_new_values() -> None:
    deployment = (TEMPLATES / "deployment.yaml").read_text(encoding="utf-8")
    sa = (TEMPLATES / "serviceaccount.yaml").read_text(encoding="utf-8")
    postgres = (TEMPLATES / "postgres.yaml").read_text(encoding="utf-8")
    assert deployment.count('image: {{ include "novafabric.image" . | quote }}') == 2
    assert ".Values.image.tag" not in deployment, "image built outside the digest-aware helper"
    assert "automountServiceAccountToken: {{ .Values.serviceAccount.automount }}" in deployment
    assert "automountServiceAccountToken: {{ .Values.serviceAccount.automount }}" in sa
    assert "automountServiceAccountToken: false" in postgres
    netpol = (TEMPLATES / "networkpolicy.yaml").read_text(encoding="utf-8")
    pdb = (TEMPLATES / "poddisruptionbudget.yaml").read_text(encoding="utf-8")
    assert "{{- if .Values.networkPolicy.enabled }}" in netpol
    assert "{{- if .Values.podDisruptionBudget.enabled }}" in pdb
    # Both select the NovaFabric pod only: the bundled Postgres pod shares the
    # name/instance labels and differs only by app.kubernetes.io/component.
    assert netpol.count("operator: DoesNotExist") == 2
    assert "operator: DoesNotExist" in pdb


# ---------------------------------------------------------------------------
# values.schema.json
# ---------------------------------------------------------------------------


def test_schema_accepts_the_stock_values(
    validator: jsonschema.protocols.Validator, stock: dict[str, Any]
) -> None:
    assert _errors(validator, stock) == []


def test_schema_accepts_the_production_values(
    validator: jsonschema.protocols.Validator, stock: dict[str, Any], prod: dict[str, Any]
) -> None:
    assert _errors(validator, _merge(stock, prod)) == []


def test_schema_allows_unknown_keys(
    validator: jsonschema.protocols.Validator, stock: dict[str, Any]
) -> None:
    """The ADR-0230 upgrade guard reads a key (modePinnedByOperator) values.yaml never sets."""
    assert _errors(validator, _merge(stock, {"modePinnedByOperator": True})) == []


@pytest.mark.parametrize(
    "overlay",
    [
        {"image": {"digest": DIGEST}},
        {"mode": "dashboard"},
        {"podDisruptionBudget": {"enabled": True, "maxUnavailable": "50%"}},
        {"networkPolicy": {"enabled": True, "ingressFrom": [{"podSelector": {}}]}},
        {"externalDatabase": {"port": "5432"}},
    ],
    ids=["digest", "dashboard", "pdb-percent", "netpol-peers", "port-as-string"],
)
def test_schema_accepts_valid_overrides(
    validator: jsonschema.protocols.Validator, stock: dict[str, Any], overlay: dict[str, Any]
) -> None:
    assert _errors(validator, _merge(stock, overlay)) == []


@pytest.mark.parametrize(
    "overlay",
    [
        {"mode": "Server"},
        {"image": {"digest": "sha256:abc"}},
        {"image": {"digest": "0.109.0"}},
        {"image": {"pullPolicy": "Sometimes"}},
        {"serviceAccount": {"automount": "false"}},
        {"networkPolicy": {"enabled": "yes"}},
        {"podDisruptionBudget": {"maxUnavailable": -1}},
        {"podDisruptionBudget": {"maxUnavailable": "1"}},
        {"serve": {"insecure": "true"}},
        {"externalDatabase": {"requireExistingSecret": "true"}},
        {"server": {"workers": 0}},
        {"upgradeAcknowledged": "yes"},
    ],
    ids=[
        "mode-case",
        "short-digest",
        "tag-as-digest",
        "pull-policy",
        "automount-string",
        "netpol-string",
        "pdb-negative",
        "pdb-bare-string",
        "insecure-string",
        "require-secret-string",
        "zero-workers",
        "ack-string",
    ],
)
def test_schema_rejects_wrong_types_and_values(
    validator: jsonschema.protocols.Validator, stock: dict[str, Any], overlay: dict[str, Any]
) -> None:
    """A quoted "false" is truthy in a Go template: the schema stops it before rendering."""
    assert _errors(validator, _merge(stock, overlay))


# ---------------------------------------------------------------------------
# helm template — runs where helm is installed
# ---------------------------------------------------------------------------


def _render(*args: str) -> subprocess.CompletedProcess[str]:
    cmd = ["helm", "template", "t", str(CHART), "--set", f"postgres.auth.password={DB_PASSWORD}"]
    cmd += args
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def _docs(stdout: str) -> list[dict[str, Any]]:
    return [d for d in yaml.safe_load_all(stdout) if isinstance(d, dict)]


def _app(docs: list[dict[str, Any]]) -> dict[str, Any]:
    (app,) = [
        d
        for d in docs
        if d["kind"] == "Deployment"
        and d["metadata"].get("labels", {}).get("app.kubernetes.io/component") != "postgres"
    ]
    return app


@helm_required
def test_stock_render_mounts_no_token_and_sets_seccomp() -> None:
    result = _render()
    assert result.returncode == 0, result.stderr
    docs = _docs(result.stdout)
    kinds = [d["kind"] for d in docs]
    assert "NetworkPolicy" not in kinds
    assert "PodDisruptionBudget" not in kinds
    (sa,) = [d for d in docs if d["kind"] == "ServiceAccount"]
    assert sa["automountServiceAccountToken"] is False
    for deploy in (d for d in docs if d["kind"] == "Deployment"):
        assert deploy["spec"]["template"]["spec"]["automountServiceAccountToken"] is False
    pod = _app(docs)["spec"]["template"]["spec"]
    assert pod["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"
    assert {c["image"] for c in pod["containers"] + pod["initContainers"]} == {
        "ghcr.io/mskazemi/novafabric:" + str(_load(CHART / "Chart.yaml")["appVersion"])
    }


@helm_required
def test_digest_pins_both_containers() -> None:
    result = _render("--set", f"image.digest={DIGEST}", "--set", "image.tag=1.2.3")
    assert result.returncode == 0, result.stderr
    pod = _app(_docs(result.stdout))["spec"]["template"]["spec"]
    images = {c["image"] for c in pod["containers"] + pod["initContainers"]}
    assert images == {f"ghcr.io/mskazemi/novafabric:1.2.3@{DIGEST}"}


@helm_required
def test_a_digest_in_the_tag_still_works_alone() -> None:
    """The older way to pin (``tag: "x@sha256:…"``) keeps rendering unchanged."""
    result = _render("--set", f"image.tag=1.2.3@{DIGEST}")
    assert result.returncode == 0, result.stderr
    pod = _app(_docs(result.stdout))["spec"]["template"]["spec"]
    images = {c["image"] for c in pod["containers"] + pod["initContainers"]}
    assert images == {f"ghcr.io/mskazemi/novafabric:1.2.3@{DIGEST}"}


@helm_required
def test_a_digest_in_both_tag_and_digest_is_refused() -> None:
    """Rendering both would give ``repo:tag@sha256:a@sha256:b``, which no registry pulls."""
    other = "sha256:" + "f" * 64
    result = _render("--set", f"image.tag=1.2.3@{DIGEST}", "--set", f"image.digest={other}")
    assert result.returncode != 0
    assert "already carries a digest" in result.stderr
    assert '"1.2.3"' in result.stderr, "the message shows the tag without its digest"


def test_template_guards_the_double_digest() -> None:
    helpers = (TEMPLATES / "_helpers.tpl").read_text(encoding="utf-8")
    assert '{{- if and .Values.image.digest (contains "@" $tag) -}}' in helpers


@helm_required
@pytest.mark.parametrize("digest", ["sha256:abc", "0.109.0", "SHA256:" + "a" * 64])
def test_malformed_digest_is_refused(digest: str) -> None:
    result = _render("--set", f"image.digest={digest}")
    assert result.returncode != 0
    assert "digest" in result.stderr


@helm_required
def test_unknown_mode_is_refused() -> None:
    result = _render("--set", "mode=bogus")
    assert result.returncode != 0
    assert "mode" in result.stderr


@helm_required
def test_production_render_has_an_ingress_only_network_policy() -> None:
    result = _render("-f", str(PROD), *PROD_REQUIRED)
    assert result.returncode == 0, result.stderr
    (policy,) = [d for d in _docs(result.stdout) if d["kind"] == "NetworkPolicy"]
    spec = policy["spec"]
    assert spec["policyTypes"] == ["Ingress"]
    assert spec["podSelector"]["matchExpressions"] == [
        {"key": "app.kubernetes.io/component", "operator": "DoesNotExist"}
    ]
    (rule,) = spec["ingress"]
    assert rule["ports"] == [{"protocol": "TCP", "port": 7433}]
    assert "from" not in rule, "empty ingressFrom admits any source on the app port only"


@helm_required
def test_network_policy_peers_and_bundled_postgres() -> None:
    result = _render(
        "--set",
        "networkPolicy.enabled=true",
        "--set",
        "networkPolicy.ingressFrom[0].namespaceSelector.matchLabels.team=edge",
    )
    assert result.returncode == 0, result.stderr
    policies = {
        d["metadata"]["name"]: d for d in _docs(result.stdout) if d["kind"] == "NetworkPolicy"
    }
    app = policies["t-novafabric"]["spec"]["ingress"][0]
    assert app["from"] == [{"namespaceSelector": {"matchLabels": {"team": "edge"}}}]
    pg = policies["t-novafabric-postgres"]["spec"]
    assert pg["podSelector"]["matchLabels"]["app.kubernetes.io/component"] == "postgres"
    (rule,) = pg["ingress"]
    assert rule["ports"] == [{"protocol": "TCP", "port": 5432}]
    (peer,) = rule["from"]
    assert peer["podSelector"]["matchExpressions"] == [
        {"key": "app.kubernetes.io/component", "operator": "DoesNotExist"}
    ]


@helm_required
def test_dashboard_mode_network_policy_uses_the_dashboard_port() -> None:
    result = _render(
        "--set",
        "mode=dashboard",
        "--set",
        "serve.insecure=true",
        "--set",
        "serve.acknowledgeInsecureExposure=i-accept-serving-evidence-over-plain-http",
        "--set",
        "networkPolicy.enabled=true",
        "--set",
        "postgres.enabled=false",
        "--set",
        "externalDatabase.host=pg.example.invalid",
        "--set",
        "externalDatabase.existingSecret=nova-db",
    )
    assert result.returncode == 0, result.stderr
    (policy,) = [d for d in _docs(result.stdout) if d["kind"] == "NetworkPolicy"]
    assert policy["spec"]["ingress"][0]["ports"][0]["port"] == 4321


@helm_required
def test_pod_disruption_budget_selects_the_app_pod_only() -> None:
    result = _render("--set", "podDisruptionBudget.enabled=true")
    assert result.returncode == 0, result.stderr
    (pdb,) = [d for d in _docs(result.stdout) if d["kind"] == "PodDisruptionBudget"]
    assert pdb["spec"]["maxUnavailable"] == 0
    assert pdb["spec"]["selector"]["matchExpressions"] == [
        {"key": "app.kubernetes.io/component", "operator": "DoesNotExist"}
    ]


@helm_required
def test_automount_can_be_turned_back_on() -> None:
    result = _render("--set", "serviceAccount.automount=true")
    assert result.returncode == 0, result.stderr
    docs = _docs(result.stdout)
    (sa,) = [d for d in docs if d["kind"] == "ServiceAccount"]
    assert sa["automountServiceAccountToken"] is True
    assert _app(docs)["spec"]["template"]["spec"]["automountServiceAccountToken"] is True
