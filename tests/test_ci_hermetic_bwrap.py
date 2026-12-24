"""CI must run the bubblewrap end-to-end replay tests, not skip them.

They skip wherever ``bwrap`` is missing, and a skip is green: public CI never ran them.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

TESTS = Path(__file__).resolve().parent
CI = TESTS.parent / ".github" / "workflows" / "ci.yml"
#: A test file that turns "the sandbox cannot start here" into a skip has this.
_PROBES_SANDBOX = re.compile(r"except (_hermetic\.)?HermeticUnavailableError")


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


def _unrun(sources: dict[str, str], command: str) -> list[str]:
    """Files that skip without a sandbox and that the CI bwrap command leaves out."""
    return sorted(
        name
        for name, text in sources.items()
        if _PROBES_SANDBOX.search(text)
        and name != "tests/replay/test_hermetic_replay.py"  # run whole, by its own step
        and not ("pytest.mark.bwrap_e2e" in text and name in command)
    )


def test_every_other_bwrap_test_file_is_run_by_ci_and_a_skip_fails() -> None:
    steps = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]["integration"]["steps"]
    (step,) = [s for s in steps if "-m bwrap_e2e" in str(s.get("run", ""))]
    command = str(step["run"])
    sources = {
        path.relative_to(TESTS.parent).as_posix(): path.read_text(encoding="utf-8")
        for path in TESTS.rglob("test_*.py")
        if path != Path(__file__).resolve()
    }

    assert _unrun(sources, command) == []
    assert "sudo " in command
    assert "ci_test_report.py require-ran" in command
    assert "if" not in step and "continue-on-error" not in step


def test_an_unmarked_or_unlisted_bwrap_test_file_is_reported() -> None:
    probe = "except HermeticUnavailableError as exc:"
    marked = f"{probe}\n@pytest.mark.bwrap_e2e"
    sources = {"tests/a.py": probe, "tests/b.py": marked, "tests/c.py": marked, "tests/d.py": ""}
    command = "pytest -m bwrap_e2e tests/a.py tests/b.py"

    assert _unrun(sources, command) == ["tests/a.py", "tests/c.py"]
