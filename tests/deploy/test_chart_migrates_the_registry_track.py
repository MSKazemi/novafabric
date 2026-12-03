"""The chart's migration init container migrates the tracks the server needs.

``nova server start`` refuses to start unless the registry track's Alembic stamp
in ``NOVAFABRIC_POSTGRES_DSN`` is at head (``novafabric.server.schema_skew``). The
init container once ran only ``nova db upgrade --backend postgres`` — the
MetadataStore track — against that same database. Both tracks then kept their
stamp in the one ``alembic_version`` table, so the database ended up stamped
``v005``, which the registry track does not know, and the stock chart
crash-looped with ``SchemaSkewError``. Found by a Kind install smoke.

The MetadataStore track now keeps its own version table
(``alembic_version_metadata``), so server mode runs both tracks: the
MetadataStore track first, to its head (it moves a stamp an earlier chart left
in ``alembic_version``), then the registry track at ``dbRevision``. The script
runs under ``set -e`` so a refused move stops the init container. Dashboard
mode (``nova serve``, SQLite registry) is unchanged.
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

#: The bundled Postgres has no default password; the chart refuses to render
#: without one. A fixed test value, never a real credential.
DB_PASSWORD = "chart-test-only"
ACK = "i-accept-serving-evidence-over-plain-http"

helm_required = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _server_branch() -> str:
    text = (CHART / "templates" / "deployment.yaml").read_text(encoding="utf-8")
    return text.split('{{- if eq .Values.mode "server" }}', 1)[1].split("{{- else }}")[0]


def test_template_runs_both_tracks_in_server_mode_metadata_first() -> None:
    branch = _server_branch()
    metadata = branch.index('nova db upgrade --backend postgres --revision "head"')
    registry = branch.index("nova db upgrade --track registry --backend postgres")
    assert metadata < registry


def test_init_script_stops_at_the_first_failure() -> None:
    text = (CHART / "templates" / "deployment.yaml").read_text(encoding="utf-8")
    script = text.split("- |", 1)[1]
    first_command = next(line.strip() for line in script.splitlines() if line.strip())
    assert first_command == "set -e"


def _migrate_script(*overrides: str) -> str:
    cmd = ["helm", "template", "t", str(CHART), "--set", f"postgres.auth.password={DB_PASSWORD}"]
    for override in overrides:
        cmd += ["--set", override]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    docs: list[dict[str, Any]] = [
        d for d in yaml.safe_load_all(result.stdout) if isinstance(d, dict)
    ]
    (app,) = [
        d
        for d in docs
        if d["kind"] == "Deployment"
        and d["metadata"].get("labels", {}).get("app.kubernetes.io/component") != "postgres"
    ]
    (init,) = app["spec"]["template"]["spec"]["initContainers"]
    return str(init["command"][-1])


def _upgrade_lines(script: str) -> list[str]:
    return [line.strip() for line in script.splitlines() if "nova db upgrade" in line]


_METADATA_LINE = 'nova db upgrade --backend postgres --revision "head"'


@helm_required
def test_stock_server_mode_migrates_both_tracks() -> None:
    lines = _upgrade_lines(_migrate_script())
    assert lines == [
        _METADATA_LINE,
        'nova db upgrade --track registry --backend postgres --revision "head"',
    ], lines


@helm_required
def test_db_revision_is_passed_to_the_registry_track() -> None:
    lines = _upgrade_lines(_migrate_script("dbRevision=p0002"))
    assert lines == [
        _METADATA_LINE,
        'nova db upgrade --track registry --backend postgres --revision "p0002"',
    ]


@helm_required
def test_dashboard_mode_migration_is_unchanged() -> None:
    lines = _upgrade_lines(
        _migrate_script(
            "mode=dashboard", "serve.insecure=true", f"serve.acknowledgeInsecureExposure={ACK}"
        )
    )
    assert lines == ['nova db upgrade --backend postgres --revision "head"'], lines
