"""A test run started with live-looking data variables never writes where they point.

The per-test and session fixtures of ``tests/conftest.py`` do not cover test-module import
(collection), nor a thread or exit handler that outlives the session, where their undo has
put the shell's values back. The probe below writes at
those moments from a nested run whose variables name sentinel directories.
"""

from __future__ import annotations

import atexit
import os
import subprocess
import sys
from pathlib import Path

import pytest

from novafabric._paths import default_capsule_dir, nova_home

_PROBE = "NOVA_HERMETIC_PROBE"


_OPT_IN = "NOVAFABRIC_TEST_PROBE_OPT_IN"


def _write(moment: str) -> None:
    for root in (nova_home(), default_capsule_dir()):
        root.mkdir(parents=True, exist_ok=True)
        (root / f"written-at-{moment}").touch()


if os.environ.get(_PROBE):
    assert os.environ.get(_OPT_IN), "a live-service opt-in was gone at collection"
    _write("collection")
    atexit.register(_write, "exit")


def test_the_probe_writes_nothing_by_itself() -> None:
    """The body of the nested run; the writes are at import and at exit."""


@pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["one-process", "xdist"])
def test_a_run_started_with_live_data_variables_leaves_them_empty(
    workers: list[str], tmp_path: Path
) -> None:
    home, capsules = tmp_path / "live-home", tmp_path / "live-capsules"
    home.mkdir()
    capsules.mkdir()
    env = dict(os.environ)
    env.update({_PROBE: "1", _OPT_IN: "1", "NOVAFABRIC_HOME": str(home), "NOVAFABRIC_CAPSULE_DIR": str(capsules)})

    run = subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *workers,
         f"--basetemp={tmp_path / 'nested'}",
         f"{__file__}::test_the_probe_writes_nothing_by_itself"],
        cwd=Path(__file__).parents[1], env=env, capture_output=True, text=True,
        timeout=300, check=False,
    )  # fmt: skip

    assert run.returncode == 0, run.stdout + run.stderr
    assert [*home.rglob("*"), *capsules.rglob("*")] == []
