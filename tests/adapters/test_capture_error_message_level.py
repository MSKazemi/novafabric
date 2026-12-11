"""An adapter capsule keeps an exception's message only at a payload capture level."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.adapters._capsule import begin_capture

TEXT = "the user asked about order 4471"


def _recorded_error(tmp_path: Path) -> dict[str, Any]:
    capture = begin_capture(framework="haystack", run_name="r", data_dir=tmp_path)
    capture.fail(ValueError(TEXT))  # type: ignore[union-attr]
    capture.finish()
    manifest = yaml.safe_load(next(tmp_path.glob("*/capsule.yaml")).read_text())
    error: dict[str, Any] = manifest["error"]
    return error


@pytest.mark.parametrize("level", [None, "minimal", "standard"])
def test_below_forensic_only_the_type_is_recorded(
    level: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if level is None:
        monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    else:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    error = _recorded_error(tmp_path)
    assert error["type"] == "ValueError"
    assert error["message"] == "(not recorded at this capture level)"
    assert TEXT not in next(tmp_path.glob("*/capsule.yaml")).read_text()


@pytest.mark.parametrize("level", ["forensic", "air_gapped"])
def test_at_a_payload_level_the_message_is_recorded(
    level: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    assert _recorded_error(tmp_path)["message"] == TEXT
