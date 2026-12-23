"""Fixtures shared by the replay tests."""

from __future__ import annotations

import pytest


@pytest.fixture
def result_values_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run at a capture level whose replay results state file names and values.

    Below it they are keyed digests (``test_replay_result_content.py``). For the
    tests that assert *which* file a check names.
    """
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
