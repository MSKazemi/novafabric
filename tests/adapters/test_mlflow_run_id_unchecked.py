"""``validate_run_id`` never answers True for a run id it did not check.

It returned ``True`` whenever ``MLFLOW_TRACKING_URI`` was set, without any
lookup. No lookup exists, so the answer is ``None`` (not checked) in every case.
"""

from __future__ import annotations

import pytest

from novafabric.adapters import validate_run_id as exported
from novafabric.adapters.mlflow import validate_run_id


@pytest.mark.parametrize("uri", ["http://localhost:5000", "file:///tmp/mlruns"])
def test_a_tracking_uri_does_not_make_an_unchecked_id_valid(
    monkeypatch: pytest.MonkeyPatch, uri: str
) -> None:
    monkeypatch.setenv("MLFLOW_TRACKING_URI", uri)
    assert validate_run_id("some-run-id") is None


def test_without_a_tracking_uri_the_answer_is_still_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MLFLOW_TRACKING_URI", raising=False)
    assert validate_run_id("some-run-id") is None


@pytest.mark.parametrize("run_id", ["", "../../etc", "x" * 10_000, "nonexistent"])
def test_no_input_is_ever_reported_valid(monkeypatch: pytest.MonkeyPatch, run_id: str) -> None:
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://localhost:5000")
    assert validate_run_id(run_id) is None


def test_the_package_export_is_the_same_function() -> None:
    assert exported is validate_run_id
