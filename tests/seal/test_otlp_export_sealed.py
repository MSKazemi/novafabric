"""Export of a sealed capsule: only records the seal covers leave under ``valid``."""

from __future__ import annotations

from pathlib import Path

import pytest
from compliance.export.test_seal_invalid_is_refused import _sealed_capsule

from novafabric.interop.otlp_export import OtlpExportError, build_trace_request

from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _capture,
    _isolated,
    sealing,
)


@pytest.mark.usefixtures("sealing")
def test_a_sealed_capture_can_be_exported(tmp_path: Path) -> None:
    capsule = _capture(tmp_path)

    assert build_trace_request(capsule)["resourceSpans"]


@pytest.mark.parametrize(
    "shape",
    [{"bind_evidence": False}, {"late_streams": ("tool-calls.jsonl",)}],
    ids=["seal_that_binds_no_stream", "stream_added_after_sealing"],
)
def test_records_the_seal_does_not_cover_are_not_exported(
    tmp_path: Path, shape: dict[str, object]
) -> None:
    capsule = _sealed_capsule(tmp_path, "capsule", **shape)

    with pytest.raises(OtlpExportError, match="seal"):
        build_trace_request(capsule)
