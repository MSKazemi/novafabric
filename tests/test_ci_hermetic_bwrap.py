"""CI must run the bubblewrap end-to-end replay tests, not skip them.

They skip wherever ``bwrap`` is missing, and a skip is green: public CI never ran them.
"""
from __future__ import annotations

from pathlib import Path

import yaml

CI = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"


def test_one_ci_job_runs_the_hermetic_replay_tests_and_rejects_a_skip() -> None:
    steps = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]["integration"]["steps"]
    runs = [str(s.get("run", "")) for s in steps]
    install = next(i for i, r in enumerate(runs) if "apt-get install" in r and "bubblewrap" in r)
    test = next(i for i, r in enumerate(runs) if "test_hermetic_replay.py" in r)
    assert install < test
    # Hermetic replay counts refused connections with strace; without it those tests skip.
    assert "strace" in runs[install]
    # Root: stock Ubuntu 24.04 denies unprivileged bwrap, and no kernel setting is changed.
    assert "sudo " in runs[test]
    assert "ci_test_report.py require-ran" in runs[test]
    # Without it the sandbox's root cannot enter a 750 home and the replayed agent fails.
    assert 'chmod o+x "$HOME"' in runs[test]
    for step in (steps[install], steps[test]):
        assert "if" not in step and "continue-on-error" not in step
