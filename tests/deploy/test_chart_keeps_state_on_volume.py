"""The chart keeps the audit log, signing keyring and saved views on the data volume.

Unset, they default to paths in the container's own filesystem (``$HOME`` and the
working directory), which a pod restart discards.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

CHART = Path(__file__).resolve().parents[2] / "deploy" / "helm" / "novafabric"

STATE_ENV = {
    "NOVAFABRIC_AUDIT_LOG_PATH": "/data/audit/audit.jsonl",
    "NOVAFABRIC_KEYRING_DIR": "/data/keyring",
    "NOVAFABRIC_VIEWS_DIR": "/data/nova/views",
}


def _env_helper() -> str:
    text = (CHART / "templates" / "_helpers.tpl").read_text(encoding="utf-8")
    return text.split('{{- define "novafabric.env" -}}', 1)[1].split("ADR-0230 D3", 1)[0]


@pytest.mark.parametrize(("name", "path"), sorted(STATE_ENV.items()))
def test_env_helper_sets_the_path_unless_extra_env_does(name: str, path: str) -> None:
    helper = _env_helper()
    assert f'"{name}" "{path}"' in helper
    assert "has $name $given" in helper


def _app_env(*args: str) -> list[dict[str, Any]]:
    result = subprocess.run(
        ["helm", "template", "t", str(CHART), *args], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    (app,) = [
        d
        for d in yaml.safe_load_all(result.stdout)
        if d
        and d["kind"] == "Deployment"
        and d["metadata"].get("labels", {}).get("app.kubernetes.io/component") != "postgres"
    ]
    env: list[dict[str, Any]] = app["spec"]["template"]["spec"]["containers"][0]["env"]
    return env


@pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")
@pytest.mark.parametrize(
    "args",
    [
        ("--set", "postgres.auth.password=chart-test-only"),
        (
            "-f",
            str(CHART / "values-production.yaml"),
            "--set",
            "externalDatabase.host=pg.example.invalid",
            "--set",
            "externalDatabase.existingSecret=nova-db",
        ),
    ],
    ids=["stock", "production"],
)
def test_rendered_env_holds_each_path_once(args: tuple[str, ...]) -> None:
    env = _app_env(*args)
    for name, path in STATE_ENV.items():
        assert [e.get("value") for e in env if e["name"] == name] == [path]
