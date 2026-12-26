"""Coverage must not keep ``eval``-ed code alive, and must still measure the files it is given."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

_CONFTEST = """
import sys

sys.path.insert(0, {tests!r})
from _coverage_memory import pytest_runtest_logfinish
"""

_TESTS = textwrap.dedent(
    """
    import gc
    import weakref

    import measured

    held = []


    def test_run_eval_code():
        code = compile("1 + 1", "<string>", "eval")
        eval(code)
        held.append(weakref.ref(code))
        assert measured.f() == 1


    def test_it_was_dropped():
        gc.collect()
        assert held[0]() is None
    """
)


def test_eval_code_is_freed_and_files_are_still_measured(tmp_path: Path) -> None:
    # A real run: in an xdist worker pytest-cov restarts coverage, and ``--cov=<name>`` is the
    # form that reads the caller's frame.
    tests = str(Path(__file__).resolve().parent)
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / ".coveragerc").write_text("[run]\ncore = sysmon\n")
    (tmp_path / "conftest.py").write_text(_CONFTEST.format(tests=tests))
    (tmp_path / "measured.py").write_text("def f():\n    return 1\n")
    (tmp_path / "test_eval.py").write_text(_TESTS)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "COV"))}

    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-n", "1", "-p", "no:randomly",
         "-p", "no:cacheprovider", "--cov=measured", "--cov-fail-under=100", "-q"],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=tmp_path,
        env=env,
    )  # fmt: skip

    assert done.returncode == 0, done.stdout + done.stderr
    assert "2 passed" in done.stdout
