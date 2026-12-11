"""Server config: keys nothing reads are named, not silently dropped (review server item 1).

The config models ignore unknown keys, so a misspelt key leaves its setting at the default
without a word: ``rate_limit:`` (for ``rate_limits:``) keeps rate limiting off, and
``oidc.issuer_ur`` keeps OIDC unconfigured. Refusing unknown keys (``extra="forbid"``) would stop
servers whose files carry a stray key, so this step warns first:

* :func:`unknown_config_keys` names every unread key path, at every depth, never a value;
* :func:`load_config` logs them (and secret keys YAML may not set) and still ignores them;
* ``nova doctor`` server preflight reports them as ``WARN``.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from novafabric.cli import _server_preflight as pf
from novafabric.server.config import (
    ServerConfig,
    load_config,
    unknown_config_keys,
    yaml_secret_keys,
)

SENTINEL = "VALUE-NEVER-ECHOED-7731"


def test_an_empty_mapping_has_no_unknown_keys() -> None:
    assert unknown_config_keys({}) == []


def test_every_key_of_a_full_default_dump_is_known() -> None:
    """Guards the walker itself: everything ServerConfig writes, it reads."""
    assert unknown_config_keys(ServerConfig().model_dump(mode="json")) == []


def test_a_misspelt_top_level_key_is_named() -> None:
    assert unknown_config_keys({"rate_limit": {"enabled": True}, "port": 1}) == ["rate_limit"]


def test_a_misspelt_nested_key_is_named_with_its_path() -> None:
    raw = {"oidc": {"issuer_ur": SENTINEL, "audience": "nova"}}
    assert unknown_config_keys(raw) == ["oidc.issuer_ur"]


def test_known_nested_keys_are_not_reported() -> None:
    assert unknown_config_keys({"oidc": {"issuer_url": "https://idp", "audience": "a"}}) == []


def test_an_optional_block_is_walked() -> None:
    raw = {"rate_limits": {"quota": {"max_capsules_sotf": 1}}}
    assert unknown_config_keys(raw) == ["rate_limits.quota.max_capsules_sotf"]


def test_a_dict_of_blocks_is_walked_per_entry() -> None:
    raw = {
        "rate_limits": {
            "quota": {
                "workspaces": {
                    "ws-a": {"max_capsules_hard": 5},
                    "ws-b": {"max_capsule_hard": 5},
                }
            }
        }
    }
    assert unknown_config_keys(raw) == ["rate_limits.quota.workspaces.ws-b.max_capsule_hard"]


def test_several_unknown_keys_are_sorted() -> None:
    raw = {"zeta": 1, "alpha": 2, "tls": {"cert_fiel": "x"}}
    assert unknown_config_keys(raw) == ["alpha", "tls.cert_fiel", "zeta"]


def test_a_non_mapping_block_is_left_to_validation() -> None:
    """``oidc: 5`` is a type error for pydantic to report, not an unknown key."""
    assert unknown_config_keys({"oidc": 5}) == []


def test_secret_keys_are_reported_separately() -> None:
    raw = {"postgres_dsn": SENTINEL, "scim_token": SENTINEL, "port": 1}
    assert unknown_config_keys(raw) == []
    assert yaml_secret_keys(raw) == ["postgres_dsn", "scim_token"]


# ── load_config ───────────────────────────────────────────────────────────────


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "server.yaml"
    path.write_text(text)
    return path


@pytest.mark.parametrize("strict", [True, False])
def test_load_config_warns_and_still_ignores(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, strict: bool
) -> None:
    path = _write(tmp_path, f"port: 8099\nrate_limit:\n  enabled: true\noidc:\n  issuer_ur: {SENTINEL}\n")
    with caplog.at_level(logging.WARNING, logger="novafabric.server.config"):
        cfg = load_config(path, strict=strict)
    assert cfg.port == 8099
    assert cfg.rate_limits.enabled is False  # still ignored: behaviour unchanged
    assert not cfg.oidc.enabled
    text = caplog.text
    assert "rate_limit" in text and "oidc.issuer_ur" in text
    assert SENTINEL not in text


def test_load_config_warns_on_secret_keys_without_their_values(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = _write(tmp_path, f"postgres_dsn: postgresql://u:{SENTINEL}@db/nova\n")
    with caplog.at_level(logging.WARNING, logger="novafabric.server.config"):
        cfg = load_config(path, strict=True)
    assert cfg.postgres_dsn is None or SENTINEL not in str(cfg.postgres_dsn)
    assert "postgres_dsn" in caplog.text
    assert SENTINEL not in caplog.text


def test_a_clean_file_logs_nothing(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = _write(tmp_path, "host: 127.0.0.1\nport: 8081\n")
    with caplog.at_level(logging.WARNING, logger="novafabric.server.config"):
        load_config(path, strict=True)
    assert caplog.records == []


# ── nova doctor server preflight ──────────────────────────────────────────────


def test_preflight_warns_on_unknown_and_secret_keys(tmp_path: Path) -> None:
    path = _write(tmp_path, f"port: 8081\nrate_limit: {{}}\nscim_token: {SENTINEL}\n")
    result, cfg = pf.check_config(path)
    assert result.status == "WARN"
    assert cfg is not None and cfg.port == 8081
    assert "rate_limit" in result.detail and "scim_token" in result.detail
    assert SENTINEL not in result.detail + result.fix


def test_preflight_passes_a_clean_file(tmp_path: Path) -> None:
    result, _ = pf.check_config(_write(tmp_path, "port: 8081\n"))
    assert result.status == "PASS"
