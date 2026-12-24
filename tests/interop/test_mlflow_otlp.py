"""MLflow OTLP export, tested against a local fake receiver only."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.interop.mlflow_otlp import export_to_mlflow
from novafabric.interop.otlp_export import OtlpExportError

from .test_otlp_export import CONTENT, Receiver, _capsule, receiver

__all__ = ["receiver"]  # the imported fixture


def test_sends_metadata_to_the_named_experiment(tmp_path: Path, receiver: Receiver) -> None:
    result = export_to_mlflow(
        _capsule(tmp_path),
        receiver.url,
        experiment_id="7",
        headers={"Authorization": "Bearer fake"},
    )

    assert (result.status, result.spans_sent, result.rejected_spans) == ("accepted", 3, 0)
    ((_, headers, body),) = receiver.requests
    assert headers["x-mlflow-experiment-id"] == "7"
    assert headers["authorization"] == "Bearer fake"
    for text in CONTENT:
        assert text.encode() not in body


def test_partially_rejected_spans_are_reported(tmp_path: Path, receiver: Receiver) -> None:
    receiver.body = b'{"partialSuccess": {"rejectedSpans": "2"}}'

    result = export_to_mlflow(_capsule(tmp_path), receiver.url, experiment_id="7")

    assert (result.status, result.rejected_spans) == ("partial", 2)


@pytest.mark.parametrize(
    ("experiment_id", "headers"),
    [
        ("", None),
        ("7\r\nx-evil: 1", None),
        ("7", {"X-MLflow-Experiment-Id": "8"}),
    ],
)
def test_a_bad_experiment_id_sends_nothing(
    tmp_path: Path,
    receiver: Receiver,
    experiment_id: str,
    headers: dict[str, str] | None,
) -> None:
    with pytest.raises(OtlpExportError):
        export_to_mlflow(
            _capsule(tmp_path), receiver.url, experiment_id=experiment_id, headers=headers
        )

    assert receiver.requests == []
