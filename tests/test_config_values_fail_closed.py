"""A misspelt or unreadable setting must not quietly select the less safe behaviour."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.capture.run_settings import WIRE_RESPONSES_ENV, read_run_settings
from novafabric.pii.erasure_queue import RETENTION_MONTHS_ENV, retention_months_from_env
from novafabric.server.config import load_config
from novafabric.storage._retention import RetentionPolicy


def test_retention_months_from_env_refuses_an_unreadable_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(RETENTION_MONTHS_ENV, " 120 ")
    assert retention_months_from_env() == 120
    for bad in ("120mo", "-1", "99999"):
        monkeypatch.setenv(RETENTION_MONTHS_ENV, bad)
        with pytest.raises(ValueError, match=RETENTION_MONTHS_ENV):
            retention_months_from_env()


def test_retention_policy_refuses_a_misspelt_key(tmp_path: Path) -> None:
    path = tmp_path / "retention-policy.yaml"
    good = "registry: prod\nretention_days: 30\ninclude_capture_capsules: true\nbindings: []\n"
    path.write_text(good + "deletion_mode: prohibited\n")
    assert RetentionPolicy.from_yaml(path).deletion_mode == "prohibited"
    path.write_text(good + "deletion_mod: prohibited\n")
    with pytest.raises(ValueError, match="deletion_mod"):
        RetentionPolicy.from_yaml(path)


def test_server_boolean_override_refuses_a_typo(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NOVAFABRIC_SERVER_STEP_UP_ENABLED", " On ")
    assert load_config().step_up.enabled is True
    monkeypatch.setenv("NOVAFABRIC_SERVER_STEP_UP_ENABLED", "enabled")
    with pytest.raises(ValueError, match="NOVAFABRIC_SERVER_STEP_UP_ENABLED"):
        load_config()


def test_unknown_wire_response_switch_records_no_bodies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(WIRE_RESPONSES_ENV, "on")
    assert read_run_settings().wire_off is None
    monkeypatch.setenv(WIRE_RESPONSES_ENV, "disabled")
    assert read_run_settings().wire_off == "off"
