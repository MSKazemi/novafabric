"""``rekor_publish_failed`` tells a failed Rekor publish from an unconfigured one.

``maybe_publish`` returns ``None`` both when ``NOVA_REKOR_URL`` is unset (nothing
was tried) and when it is set and the publish failed. ``nova export-evidence``
printed "Rekor publish skipped (set NOVA_REKOR_URL to enable)" for both, so an
operator who had configured Rekor was told to configure it.
"""

from __future__ import annotations

import base64
import json
from unittest.mock import MagicMock, patch

import pytest

from novafabric.promote.rekor_client import (
    REKOR_URL_ENV,
    maybe_publish,
    rekor_configured,
    rekor_publish_failed,
)


def _envelope() -> bytes:
    payload = base64.urlsafe_b64encode(b'{"t": 1}').rstrip(b"=").decode()
    return json.dumps(
        {"payload": payload, "payloadType": "x", "signatures": [{"sig": "s"}]}
    ).encode()


def test_the_env_name_is_the_one_maybe_publish_reads() -> None:
    assert REKOR_URL_ENV == "NOVA_REKOR_URL"


def test_unconfigured_none_is_not_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(REKOR_URL_ENV, raising=False)
    assert rekor_configured() is False
    assert maybe_publish(_envelope()) is None
    assert rekor_publish_failed(None) is False


def test_an_empty_value_counts_as_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    """Same truthiness test as maybe_publish: "" publishes nothing, so it is no failure."""
    monkeypatch.setenv(REKOR_URL_ENV, "")
    assert rekor_configured() is False
    assert rekor_publish_failed(None) is False


def test_a_network_error_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(REKOR_URL_ENV, "http://127.0.0.1:1")
    with patch("httpx.post", side_effect=OSError("connection refused")):
        log_uuid = maybe_publish(_envelope())
    assert log_uuid is None
    assert rekor_publish_failed(log_uuid) is True


def test_a_rejected_publish_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(REKOR_URL_ENV, "http://rekor.invalid")
    resp = MagicMock()
    resp.status_code = 400
    resp.text = "bad entry"
    with patch("httpx.post", return_value=resp):
        log_uuid = maybe_publish(_envelope())
    assert log_uuid is None
    assert rekor_publish_failed(log_uuid) is True


def test_a_published_entry_is_not_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(REKOR_URL_ENV, "http://rekor.invalid")
    resp = MagicMock()
    resp.status_code = 201
    resp.json.return_value = {"entry-uuid": {}}
    with patch("httpx.post", return_value=resp):
        log_uuid = maybe_publish(_envelope())
    assert log_uuid == "entry-uuid"
    assert rekor_publish_failed(log_uuid) is False
