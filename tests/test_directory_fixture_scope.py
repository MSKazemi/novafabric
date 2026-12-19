"""A directory's fixtures must reach all its tests, in any argument order.

A file directly under ``tests/`` between two files of a sub-directory makes pytest
collect ``tests`` again and build a second node for the sub-directory. Tests of that
node get no fixture from the sub-directory's ``conftest.py``: a requested one is "not
found", and an autouse one is silently left out.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).parent.parent
_BETWEEN = "tests/test_bounded_yaml.py"

# (autouse fixture, a file of the directory, a later one that requests its fixtures)
_CASES = [
    (
        "_self_signed_promote_fixtures",
        "tests/promote/test_bundle_store.py",
        "tests/promote/test_verifier.py",
    ),
    (
        "_fresh_deprecation_registry",
        "tests/client/test_client_config.py",
        "tests/client/test_client_retry.py",
    ),
    (
        "_clean_events_env",
        "tests/events/test_event_model.py",
        "tests/events/test_event_sinks.py",
    ),
]


@pytest.mark.parametrize(("autouse", "first", "later"), _CASES, ids=["promote", "client", "events"])
def test_every_test_of_a_directory_gets_its_fixtures(
    autouse: str, first: str, later: str
) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    # --setup-plan resolves every test's fixtures, and names them, without running any.
    result = subprocess.run(
        [sys.executable, "-m", "pytest", first, _BETWEEN, later]
        + ["--setup-plan", "-p", "no:cacheprovider"],
        cwd=_REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )

    assert result.returncode == 0, result.stdout[-4000:]
    planned = [
        line.strip()
        for line in result.stdout.splitlines()
        if line.strip().startswith((f"{first}::", f"{later}::"))
    ]
    assert {line.split("::")[0] for line in planned} == {first, later}
    assert [line for line in planned if autouse not in line] == []
