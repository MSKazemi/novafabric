# Copyright 2024 NovaFabric Contributors
# SPDX-License-Identifier: Apache-2.0
"""An intervention spec file that is not readable text is a named error, never a
traceback (``load_intervention_spec`` caught OSError and YAMLError but not
UnicodeDecodeError, which is a ValueError)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.replay._intervention import (
    InterventionError,
    InterventionSpecError,
    load_intervention_spec,
)

_SPEC = {
    "target": {"stream": "model-calls", "event_index": 0},
    "mutate_payload": {"status": "ok"},
}

#: Never valid UTF-8 in any position (0xFF is not a UTF-8 byte), and the
#: decoded text under a single-byte locale is not a YAML mapping either.
_NOT_TEXT = b"\xff\xfe\x00\x01\xff\xff\x00"


def _capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / "run-enc-1"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(yaml.dump({"run_id": "run-enc-1"}))
    (capsule / "model-calls.jsonl").write_text(
        json.dumps({"span_id": "s0", "model": "m"}) + "\n"
    )
    (capsule / "tool-calls.jsonl").write_text("")
    return capsule


def test_valid_utf8_spec_still_loads(tmp_path: Path) -> None:
    path = tmp_path / "spec.yaml"
    path.write_bytes(yaml.dump(_SPEC, allow_unicode=True).encode("utf-8"))
    spec = load_intervention_spec(path)
    assert spec.mutate_payload == {"status": "ok"}
    assert spec.target.event_index == 0


def test_non_utf8_spec_is_a_named_error(tmp_path: Path) -> None:
    path = tmp_path / "spec.yaml"
    path.write_bytes(_NOT_TEXT)
    with pytest.raises(InterventionSpecError):
        load_intervention_spec(path)


def test_utf16_spec_names_the_decode_failure(tmp_path: Path) -> None:
    # A spec saved as UTF-16 (a common editor default) starts with the 0xFF 0xFE
    # BOM. The CLI catches InterventionError, so the decode failure must be one.
    path = tmp_path / "spec.yaml"
    path.write_bytes(yaml.dump(_SPEC).encode("utf-16"))
    with pytest.raises(InterventionError):
        load_intervention_spec(path)


def test_empty_file_is_still_refused(tmp_path: Path) -> None:
    path = tmp_path / "spec.yaml"
    path.write_bytes(b"")
    with pytest.raises(InterventionSpecError, match="mapping"):
        load_intervention_spec(path)


def test_cli_non_utf8_spec_exits_cleanly(tmp_path: Path) -> None:
    from novafabric.cli.main import app

    capsule = _capsule(tmp_path)
    spec = tmp_path / "spec.yaml"
    spec.write_bytes(_NOT_TEXT)
    result = CliRunner().invoke(
        app,
        [
            "replay", str(capsule), "--mode", "intervention",
            "--intervention-file", str(spec), "--output-dir", str(tmp_path / "out"),
        ],
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "Intervention error" in result.output
