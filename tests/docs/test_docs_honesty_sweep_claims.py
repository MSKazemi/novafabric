"""Doc status claims corrected in the 2026-12-11 docs-honesty sweep stay true.

Each test pins the code fact and the doc text together, so neither can drift alone:

* ``docs/operator-guide.md`` told operators to "tell the runner" which Python to
  use with ``NOVAFABRIC_SLURM_VENV_PYTHON`` (and ``NOVAFABRIC_SLURM_VENV_SITE`` /
  ``NOVAFABRIC_SLURM_SHARED_DIR``). The SLURM runner reads none of them; only the
  live test in ``tests/test_runners_slurm.py`` does.
* ``docs/dashboard.md`` marked ``nova scan-secrets`` as having no dashboard
  equivalent, while ``GET /api/runs/{run_id}/scan-secrets`` and the Risk tab use it.
* ``docs/cli-reference.md`` called the safety-case panel "not yet built", while
  the dashboard's Spine tab fetches and renders ``/api/runs/{id}/safety-case``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCS = REPO_ROOT / "docs"
RUNNERS = REPO_ROOT / "src" / "novafabric" / "runners"
SERVE_APP = REPO_ROOT / "src" / "novafabric" / "serve" / "app.py"
DASHBOARD_TABS = REPO_ROOT / "ui" / "dashboard" / "src" / "components" / "dashboard" / "tabs"

SLURM_TEST_ONLY_VARS = (
    "NOVAFABRIC_SLURM_VENV_PYTHON",
    "NOVAFABRIC_SLURM_VENV_SITE",
    "NOVAFABRIC_SLURM_SHARED_DIR",
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


@pytest.mark.parametrize("var", SLURM_TEST_ONLY_VARS)
def test_the_slurm_runner_does_not_read_the_live_test_variables(var: str) -> None:
    # If a runner starts reading one, the operator guide must say so instead.
    readers = [p.name for p in sorted(RUNNERS.glob("*.py")) if var in _read(p)]
    assert readers == []


@pytest.mark.parametrize("var", SLURM_TEST_ONLY_VARS)
def test_the_operator_guide_table_labels_it_a_live_test_variable(var: str) -> None:
    guide = _read(DOCS / "operator-guide.md")
    row = next(line for line in guide.splitlines() if line.startswith(f"| `{var}` |"))
    assert "live test" in row


def test_the_operator_guide_points_at_what_the_runner_does_read() -> None:
    guide = _read(DOCS / "operator-guide.md")
    assert "tell the runner which Python interpreter" not in guide
    assert "export NOVAFABRIC_SLURM_VENV_PYTHON=/lustre" not in guide
    assert "export NOVAFABRIC_SLURM_VENV_SITE=/lustre" not in guide
    assert '--output-dir "$NOVAFABRIC_SLURM_SHARED_DIR/runs"' in guide
    assert "The orchestrator will create capsule directories\nunder that base path" not in guide


def test_the_slurm_batch_script_keeps_path_and_pythonpath() -> None:
    # The replacement advice (venv on PATH, PYTHONPATH exported) relies on these.
    source = _read(RUNNERS / "_slurm.py")
    assert 'also_allow={"PATH"}' in source
    # An extra_env PYTHONPATH wins; the orchestrator's environment is the fallback.
    assert 'env.get("PYTHONPATH", "")' in source
    assert "existing_pythonpath = " in source


def test_scan_secrets_has_a_dashboard_route_and_panel() -> None:
    assert '@app.get("/api/runs/{run_id}/scan-secrets"' in _read(SERVE_APP)
    assert "api.scanSecrets(" in _read(DASHBOARD_TABS / "RiskTab.tsx")
    row = next(
        line
        for line in _read(DOCS / "dashboard.md").splitlines()
        if line.startswith("| Scan secrets | `nova scan-secrets")
    )
    assert "❌" not in row
    assert "/api/runs/{run_id}/scan-secrets" in row


def test_the_safety_case_panel_is_not_called_unbuilt() -> None:
    assert "api.getRunSafetyCase(" in _read(DASHBOARD_TABS / "SpineTab.tsx")
    text = _read(DOCS / "cli-reference.md")
    start = text.index("### GET /api/runs/{id}/safety-case")
    section = text[start : text.index("\n---", start)]
    assert "not yet built" not in section
    assert "Spine" in section
