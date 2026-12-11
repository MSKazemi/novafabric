"""A masking.yaml that cannot be decoded or parsed fails closed, never as a traceback."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.masking import MaskingConfigError, load_masking_config

_VALID = "masking:\n  enabled: true\n  maskers:\n    - id: café-masker\n"


def test_valid_utf8_config_with_non_ascii_still_loads(tmp_path: Path) -> None:
    p = tmp_path / "masking.yaml"
    p.write_bytes(_VALID.encode("utf-8"))
    cfg = load_masking_config(p)
    assert cfg.masking.maskers[0].id == "café-masker"


def test_non_utf8_config_is_a_config_error(tmp_path: Path) -> None:
    p = tmp_path / "masking.yaml"
    p.write_bytes(_VALID.encode("latin-1"))  # 0xE9, not a UTF-8 sequence
    with pytest.raises(MaskingConfigError, match="not valid UTF-8"):
        load_masking_config(p)


def test_deeply_nested_config_is_a_config_error(tmp_path: Path) -> None:
    p = tmp_path / "masking.yaml"
    depth = sys.getrecursionlimit() * 2
    p.write_text("masking: " + "[" * depth + "]" * depth + "\n", encoding="utf-8")
    with pytest.raises(MaskingConfigError, match="nested too deeply"):
        load_masking_config(p)


def test_cli_non_utf8_config_exits_2_before_workload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova-home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    cfg = tmp_path / "masking.yaml"
    cfg.write_bytes(_VALID.encode("latin-1"))
    marker = tmp_path / "ran.txt"
    result = CliRunner().invoke(
        app,
        [
            "capture",
            "--masking-config", str(cfg),
            "--output-dir", str(tmp_path / "runs"),
            sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')",
        ],
    )
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2
    assert "fail-closed" in result.output
    assert not marker.exists(), "workload must not run when the config is unreadable"
