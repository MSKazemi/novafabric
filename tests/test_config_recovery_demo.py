"""Baseline, regression and rollback of an externally assigned configuration.

Synthetic and offline: the "configuration" is a command-line word, the allocator is the
test. Real ``nova capture`` and ``nova diff``. What actually happened is known from how each
run was started, never from the capsule. Tests named ``test_limit_*`` pin false recoveries
and unchecked claims.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

#: argv: tool-or-skip, order id passed to the tool, answer printed.
WORKLOAD = """
import sys
from novafabric.capture import record


@record.tool(mutation_class="read-only", version="1")
def lookup(order: str) -> str:
    return "shipped"


if sys.argv[1] == "lookup":
    lookup(sys.argv[2])
print("answer:", sys.argv[3])
"""

GOOD = ("lookup", "A-1", "shipped")

#: name -> (label the allocator reports, what the workload really does)
RUNS = {
    "baseline": ("v1", GOOD),
    "regression": ("v2", ("skip", "A-1", "shipped")),
    "rollback": ("v1", GOOD),
    "label_only_rollback": ("v1", ("skip", "A-1", "shipped")),
    "wrong_label": ("v2", GOOD),
    "wrong_argument": ("v1", ("lookup", "B-9", "shipped")),
    "wrong_answer": ("v1", ("lookup", "A-1", "lost")),
}


def _nova(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", "from novafabric.cli.main import app; app()", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
    )


@pytest.fixture(scope="module")
def capsules(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    root = tmp_path_factory.mktemp("config-recovery")
    (root / "agent.py").write_text(WORKLOAD)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NOVAFABRIC_", "NOVA_"))}
    env.update(HOME=str(root), NOVAFABRIC_AUDIT_LOG_PATH=str(root / "audit.log"))
    found = {}
    for name, (label, behaviour) in RUNS.items():
        out = root / name
        run = _nova(
            env, "capture", "--output-dir", str(out),
            "--experiment", "config", "--variant", label, "--variant-source", "synthetic",
            "--", sys.executable, str(root / "agent.py"), *behaviour,
        )
        assert run.returncode == 0, run.stderr
        (found[name],) = list(out.iterdir())
    return found


def _manifest(capsule: Path) -> dict:
    return yaml.safe_load((capsule / "capsule.yaml").read_text())


def _gate(capsules: dict[str, Path], other: str, *flags: str) -> int:
    done = _nova(
        dict(os.environ), "diff", str(capsules["baseline"]), str(capsules[other]), *flags
    )
    assert done.returncode in (0, 1), done.stdout + done.stderr
    return done.returncode


def test_service_health_stays_green_through_the_regression(capsules: dict[str, Path]) -> None:
    assert {_manifest(c)["status"] for c in capsules.values()} == {"success"}


@pytest.mark.parametrize("run", ["regression", "label_only_rollback"])
def test_a_skipped_tool_is_caught_whatever_the_label_says(
    capsules: dict[str, Path], run: str
) -> None:
    assert _gate(capsules, run, "--assert-no-regressions") == 1
    assert _gate(capsules, run, "--graph-shape", "--assert-same-shape") == 1


def test_a_real_rollback_matches_the_baseline(capsules: dict[str, Path]) -> None:
    assert _gate(capsules, "rollback", "--assert-no-regressions") == 0
    assert _gate(capsules, "rollback", "--graph-shape", "--assert-same-shape") == 0


def test_limit_a_wrong_label_is_recorded_as_given(capsules: dict[str, Path]) -> None:
    assert _manifest(capsules["wrong_label"])["variant"]["variant_id"] == "v2"
    assert _gate(capsules, "wrong_label", "--assert-no-regressions") == 0


@pytest.mark.parametrize("run", ["wrong_argument", "wrong_answer"])
def test_only_the_diff_gate_sees_a_changed_argument_or_answer(
    capsules: dict[str, Path], run: str
) -> None:
    """The shape is the same. A run of a different task fails the same way as a regression."""
    assert _gate(capsules, run, "--assert-no-regressions") == 1
    assert _gate(capsules, run, "--graph-shape", "--assert-same-shape") == 0


def test_a_dropped_tool_record_looks_like_a_regression(
    capsules: dict[str, Path], tmp_path: Path
) -> None:
    """A lost record and a skipped call cannot be told apart from the capsule."""
    import shutil

    lost = tmp_path / "lost"
    shutil.copytree(capsules["rollback"], lost)
    (lost / "tool-calls.jsonl").write_text("")
    assert _gate({**capsules, "lost": lost}, "lost", "--assert-no-regressions") == 1
