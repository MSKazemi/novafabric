"""A misspelt or unreadable setting must not quietly select the less safe behaviour."""

from __future__ import annotations

import re
import textwrap
from pathlib import Path

import pytest
import yaml

from novafabric.capsule.env_contract import read_env
from novafabric.capsule.schema import FailMode
from novafabric.capture.media import (
    DEFAULT_MEDIA_MAX_BYTES,
    MEDIA_MAX_BYTES_ENV,
    media_max_bytes,
)
from novafabric.capture.run_settings import WIRE_RESPONSES_ENV, read_run_settings
from novafabric.pii.erasure_queue import RETENTION_MONTHS_ENV, retention_months_from_env
from novafabric.server.config import (
    ServerConfig,
    ServerConfigFileError,
    load_config,
    refused_config_keys,
)
from novafabric.storage._retention import RetentionPolicy
from novafabric.trust.novaseal.config import (
    SealConfigError,
    load_signing_profile,
    unknown_seal_keys,
)
from novafabric.trust.novaseal.local_identity import LocalIdentityPaths, _write_config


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


def test_server_yaml_refuses_an_unknown_key_in_a_security_block(tmp_path: Path) -> None:
    path = tmp_path / "server.yaml"
    path.write_text("step_up:\n  enabled: true\nstray: 1\n")
    assert load_config(path, strict=True).step_up.enabled is True
    path.write_text("tls:\n  enable: true\n")
    with pytest.raises(ServerConfigFileError, match=r"tls\.enable .*tls\.enabled"):
        load_config(path, strict=True)


def test_server_yaml_refuses_a_near_miss_of_a_security_block() -> None:
    for key in ("tsl", "stepup", "api_key", "API-Keys", "tls_"):
        assert refused_config_keys({key: {}}), key
    for key in ("stray", "tools", "ssl", "step", "keys", "rate_limit"):
        assert refused_config_keys({key: {}}) == [], key


def test_novaseal_yaml_refuses_an_unknown_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key = tmp_path / "k.pem"
    key.write_text("x")
    path = tmp_path / "novaseal.yaml"
    good = f"profile: local\nkey_path: {key}\ncert_path: {key}\n"
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(path))
    path.write_text(good)
    assert load_signing_profile() is not None
    path.write_text(good + "crl_strct: true\n")
    with pytest.raises(SealConfigError, match="'crl_strct' .*'crl_strict'"):
        load_signing_profile()


def test_unknown_fail_mode_is_not_fail_open(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_FAIL_MODE", "fail-open")
    assert read_env().fail_mode is FailMode.fail_open
    monkeypatch.setenv("NOVAFABRIC_FAIL_MODE", "fail_closed")
    cfg = read_env()
    assert cfg.fail_mode is FailMode.fail_closed
    assert any("NOVAFABRIC_FAIL_MODE" in warning for warning in cfg.warnings)


def test_a_bad_media_cap_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(MEDIA_MAX_BYTES_ENV, "12")
    assert media_max_bytes() == 12
    assert caplog.records == []
    monkeypatch.setenv(MEDIA_MAX_BYTES_ENV, "1MB")
    assert media_max_bytes() == DEFAULT_MEDIA_MAX_BYTES
    assert MEDIA_MAX_BYTES_ENV in caplog.text


def test_documented_and_shipped_configs_have_no_refused_key(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    seal_seen = server_seen = 0
    for doc in sorted((root / "docs").rglob("*.md")):
        for block in re.findall(r"^```ya?ml\n(.*?)^```", doc.read_text("utf-8"), re.S | re.M):
            try:
                data = yaml.safe_load(textwrap.dedent(block))
            except yaml.YAMLError:
                continue
            if not isinstance(data, dict):
                continue
            if "cert_path" in data and "profile" in data:
                seal_seen += 1
                assert unknown_seal_keys(data) == [], doc
            if set(data) & set(ServerConfig.model_fields):
                server_seen += 1
                assert refused_config_keys(data) == [], doc
    assert seal_seen and server_seen

    paths = LocalIdentityPaths(home=tmp_path)
    _write_config(paths)
    assert unknown_seal_keys(yaml.safe_load(paths.config.read_text("utf-8"))) == []
