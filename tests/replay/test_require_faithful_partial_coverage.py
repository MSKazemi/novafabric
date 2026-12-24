"""A replay whose network observation coverage is ``partial`` is never ``faithful``.

Partial coverage means ``network_connections_live`` is a lower bound, so a ``faithful`` verdict
could not rule out a live call the observer did not see. The rule reads coverage, whatever made
it partial: a native transport in an observed process -- itself or a Python child -- or a child
process that could not report in. The verdict is then ``not_compared`` (cannot tell), unless a
real difference makes it ``diverged``; ``--require-faithful`` exits 4 for both.

The transports here are stand-in modules on the workload's ``sys.path``. Their use cannot be
watched, so loading them is the gap and no real grpcio or uvloop is needed. The real-transport end-to-end runs, with a
loopback server as the oracle, are in ``test_native_transport_gap.py``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process tree")

REPO = Path(__file__).resolve().parents[2]
_SCHEMAS = [
    json.loads((REPO / d / "replay-result.schema.json").read_text())
    for d in ("schemas", "src/novafabric/schemas", "ui/dashboard/src/data/schemas")
]
runner = CliRunner()

AGENT = r"""
import os, subprocess, sys
how = os.environ.get("LOAD_TRANSPORT", "")
if how == "here":
    import grpc
elif how == "child":
    subprocess.run([sys.executable, "-c", "import uvloop"], check=True)
elif how == "unobserved-child":
    subprocess.run(["true"], check=True)  # not Python: it cannot report in
print("done")
"""


def _fake_transports(root: Path) -> Path:
    for name in ("grpc", "uvloop"):
        (root / name).mkdir(parents=True)
        (root / name / "__init__.py").write_text("LOADED = True\n")
    return root


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, *flags: str) -> Any:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.setenv("LOAD_TRANSPORT", how)
    work = _fake_transports(tmp_path / "work")
    (work / "agent.py").write_text(AGENT)
    # keep the interpreter path the test run itself uses (the code under test may be a checkout)
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join([str(work), *filter(None, [os.environ.get("PYTHONPATH")])])
    )
    monkeypatch.chdir(work)
    runs = tmp_path / "runs"
    captured = runner.invoke(
        app, ["capture", "--output-dir", str(runs), sys.executable, str(work / "agent.py")]
    )
    assert captured.exit_code == 0, captured.output
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
    out = tmp_path / "replays"
    result = runner.invoke(
        app, ["replay", "--mode", "mocked", "--output-dir", str(out), *flags, str(capsule)],
        env={"COLUMNS": "200"},
    )
    (written,) = out.rglob("replay_result.yaml")
    return result, yaml.safe_load(written.read_text())


@pytest.mark.parametrize(("how", "module"), [("here", "grpc"), ("child", "uvloop")])
def test_partial_coverage_is_not_compared_never_faithful(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, module: str
) -> None:
    result, written = _run(tmp_path, monkeypatch, how)
    assert result.exit_code == 0, result.output
    contract = written["replay_contract"]
    assert contract["network_observation_coverage"] == "partial", contract
    assert contract["network_observation_gaps"] == [module]
    fidelity = written["fidelity"]
    assert fidelity["verdict"] == "not_compared", fidelity
    # Nothing else stood in the way: the coverage alone decided it, and the reason says so.
    undecided = [
        c["name"] for c in fidelity["checks"] if c["equal"] is not True and not c.get("advisory")
    ]
    assert set(undecided) == {"network_coverage", "tool_result_echo"}, fidelity
    assert "network_observation_coverage is partial" in fidelity["reason"]
    shown = " ".join(result.output.split())
    assert f"native transport {module} loaded" in shown, result.output
    assert "network_observation_coverage: partial" in shown
    for schema in _SCHEMAS:
        jsonschema.validate(written, schema)


@pytest.mark.parametrize(("how", "module"), [("here", "grpc"), ("child", "uvloop")])
def test_require_faithful_refuses_partial_coverage_and_names_the_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str, module: str
) -> None:
    result, written = _run(tmp_path, monkeypatch, how, "--require-faithful")
    assert result.exit_code == 4, result.output
    shown = " ".join(result.output.split())
    assert "--require-faithful" in shown
    assert "fidelity verdict is not_compared: network_observation_coverage is partial" in shown
    assert f"native transport {module}" in shown


def test_without_the_gate_the_same_replay_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default mode is untouched: the gate is opt-in."""
    result, _ = _run(tmp_path, monkeypatch, "here")
    assert result.exit_code == 0, result.output


def test_require_faithful_still_passes_when_nothing_unobservable_was_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, written = _run(tmp_path, monkeypatch, "", "--require-faithful")
    assert written["replay_contract"]["network_observation_coverage"] == "complete"
    assert "network_observation_gaps" not in written["replay_contract"]
    assert result.exit_code == 0, result.output


def test_require_faithful_also_refuses_partial_coverage_from_an_unobserved_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unobserved child already fails the verdict (``live_calls``): partial coverage does
    not soften a real ``diverged`` to ``not_compared``."""
    result, written = _run(tmp_path, monkeypatch, "unobserved-child", "--require-faithful")
    contract = written["replay_contract"]
    assert contract["child_processes_unobserved"] >= 1, contract
    assert contract["network_observation_coverage"] == "partial"
    assert "network_observation_gaps" not in contract
    assert written["fidelity"]["verdict"] == "diverged", written["fidelity"]
    assert result.exit_code == 4, result.output
