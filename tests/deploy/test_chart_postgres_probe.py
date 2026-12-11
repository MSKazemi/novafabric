"""The chart's bundled Postgres reports ready only once it accepts TCP connections.

On a fresh volume the ``postgres`` image's entrypoint first runs a temporary
server on the Unix socket only, to run the init scripts, then restarts it. A
``pg_isready`` over the socket reports that temporary server ready, so the pod
was marked Ready (and added to the Service) before the real server listened.
The Compose files ask over TCP for the same reason
(``tests/deploy/test_compose_hardening.py``); the chart now does too.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
CHART = REPO / "deploy" / "helm" / "novafabric"
TEMPLATE = CHART / "templates" / "postgres.yaml"

#: The chart refuses to render the bundled Postgres without a password; a fixed
#: test value, never a real credential.
DB_PASSWORD = "chart-test-only"

helm_required = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def _probe_command_line() -> str:
    text = TEMPLATE.read_text(encoding="utf-8")
    match = re.search(r"readinessProbe:.*?command:\s*(\[[^\n]*\])", text, re.DOTALL)
    assert match, "postgres.yaml has no readinessProbe exec command"
    return match.group(1)


def test_the_readiness_probe_asks_over_tcp() -> None:
    command = _probe_command_line()
    assert '"pg_isready"' in command
    assert '"-h", "127.0.0.1"' in command, command


def test_the_probe_still_names_the_configured_user() -> None:
    assert '"-U", {{ .Values.postgres.auth.username | quote }}' in _probe_command_line()


@helm_required
def test_the_rendered_probe_asks_over_tcp() -> None:
    rendered = subprocess.run(
        ["helm", "template", "t", str(CHART), "--set", f"postgres.auth.password={DB_PASSWORD}"],
        capture_output=True, text=True, check=False,
    )
    assert rendered.returncode == 0, rendered.stderr
    pods = [
        doc for doc in yaml.safe_load_all(rendered.stdout)
        if doc and doc.get("kind") == "Deployment"
        and doc["metadata"]["labels"].get("app.kubernetes.io/component") == "postgres"
    ]
    assert len(pods) == 1
    (container,) = pods[0]["spec"]["template"]["spec"]["containers"]
    command = container["readinessProbe"]["exec"]["command"]
    assert command[:3] == ["pg_isready", "-h", "127.0.0.1"]
    assert command[command.index("-U") + 1] == "nova"
