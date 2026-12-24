"""Below ``forensic`` a Bedrock trace leaves a keyed digest of its redacted body, or none."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.adapters import bedrock_agentcore as adapter
from novafabric.capture import content_digest

_BODY = {"failureReason": "PIN 4821", "traceId": "t"}


def _record(body: Any) -> dict[str, Any]:
    event = {"trace": {"agentId": "A", "trace": {"failureTrace": body}}}
    (record,) = adapter.trace_records(event, payloads=False)
    return record


@pytest.fixture(autouse=True)
def _own_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    content_digest.clear_digest_key_cache()


def test_the_digest_is_keyed_and_names_its_key() -> None:
    record = _record(_BODY)
    assert record["digest"].startswith("hmac-sha256:")
    assert record["digest_key_id"] == content_digest.digest_key_id(
        content_digest.cached_digest_key()
    )
    plain = json.dumps(_BODY, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(plain).hexdigest() not in json.dumps(record).lower()
    assert "digest_omitted" not in record


def test_equal_bodies_agree_and_different_ones_do_not() -> None:
    assert _record(_BODY)["digest"] == _record(dict(_BODY))["digest"]
    assert _record(_BODY)["digest"] != _record({**_BODY, "traceId": "u"})["digest"]


def test_a_detected_secret_adds_only_its_placeholder() -> None:
    first, second = ("sk-proj-" + tail * 24 for tail in "aB")
    assert _record({"text": first})["digest"] == _record({"text": second})["digest"]


def test_without_a_usable_key_there_is_no_digest_and_a_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unusable() -> bytes:
        raise content_digest.DigestKeyInsecureError("readable by others")

    monkeypatch.setattr(adapter, "cached_digest_key", unusable)
    record = _record(_BODY)
    assert "digest" not in record and "digest_key_id" not in record
    assert record["digest_omitted"] == "content-digest key refused: not a private regular file"
    assert "4821" not in json.dumps(record)


def test_a_body_over_the_size_limit_keeps_no_digest() -> None:
    record = _record({"text": "x" * 70_000})
    assert "digest" not in record
    assert "over the" in record["digest_omitted"]
