# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""OTLP logs sidecar: the body digest is keyed per installation.

Acceptance criteria:

- A new record's ``body`` carries ``content_digest`` = ``{"alg": "hmac-sha256",
  "key_id", "digest"}`` (64 uppercase hex) and no plain ``sha256``.
- The digest is the stdlib HMAC-SHA-256 of the documented MAC input under the
  installation key; it is not the plain SHA-256 of the body.
- Two installations (two ``NOVAFABRIC_HOME``) give different digests for one body.
- A key that cannot be read or created never fails ingest: the record is stored,
  ``digest`` is ``null`` with a fixed reason, and no unkeyed hash is written.
- A record written before the change (plain ``sha256`` only) is still read, byte
  for byte, next to new records in the same stream.
- The digest is written as computed (the redaction rules leave it alone), and
  what the sidecar keeps of the body text is unchanged: nothing by default,
  redacted text on opt-in.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.content_digest import (
    KEY_FILE_NAME,
    DigestKeyUnavailableError,
    clear_digest_key_cache,
)
from novafabric.capture.secrets import redact_secrets_in_text
from novafabric.otel import logs_ingest
from novafabric.otel.logs_ingest import (
    LOG_RECORD_SCHEMA,
    ingest_otlp_logs,
    parse_otlp_logs_json,
    read_log_records,
)

TRACE = "0af7651916cd43dd8448eb211c80319c"
NOW = datetime(2026, 10, 2, tzinfo=timezone.utc)
KEY_A = bytes(range(32))
KEY_B = bytes(range(32, 64))
BODY = "model call failed"
#: Matches the anthropic-api-key rule of the redaction pack.
SECRET = "sk-ant-" + "a1b2c3d4e5" * 3
#: Matches no credential rule: kept only when body storage is opted in.
CANARY = "canary-7f3e-logs-body"

_TAG = b"novafabric.content-digest.v1\x00"
_DOMAIN = b"otlp.log.body"
_HEX64 = re.compile(r"[0-9A-F]{64}")


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for var in ("NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_EVIDENCE_DIR", "NOVA_PII_PEPPER"):
        monkeypatch.delenv(var, raising=False)
    clear_digest_key_cache()
    yield
    clear_digest_key_cache()


def _home_with_key(root: Path, key: bytes, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A NOVAFABRIC_HOME (0700) holding *key* as its content-digest key (0600)."""
    root.mkdir(mode=0o700, parents=True)
    os.chmod(root, 0o700)
    fd = os.open(root / KEY_FILE_NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, key)
    finally:
        os.close(fd)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(root))
    return root


def _expected(key: bytes, text: str) -> str:
    """The documented MAC input, recomputed with the standard library only."""
    mac = hmac.new(key, _TAG + _DOMAIN + b"\x00" + text.encode("utf-8"), hashlib.sha256)
    return mac.hexdigest().upper()


def _payload(body: str) -> dict[str, Any]:
    record = {
        "timeUnixNano": "1790000000000000000",
        "traceId": TRACE,
        "severityNumber": 17,
        "body": {"stringValue": body},
    }
    return {"resourceLogs": [{"scopeLogs": [{"logRecords": [record]}]}]}


def _ingest(body: str, store: Path, **kw: Any) -> logs_ingest.LogIngestResult:
    return ingest_otlp_logs(parse_otlp_logs_json(_payload(body)), store, now=NOW, **kw)


def _stream(store: Path) -> Path:
    return store / "traces" / f"{TRACE}.jsonl"


def _rows(store: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in _stream(store).read_text().splitlines() if x.strip()]


def test_a_new_record_carries_a_keyed_body_digest_and_no_plain_sha256(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _home_with_key(tmp_path / "home", KEY_A, monkeypatch)
    _ingest(BODY, tmp_path / "store")
    body = _rows(tmp_path / "store")[0]["body"]
    assert "sha256" not in body
    assert body["content_digest"] == {
        "alg": "hmac-sha256",
        "key_id": hashlib.sha256(KEY_A).hexdigest()[:16],
        "digest": _expected(KEY_A, BODY),
    }
    assert _HEX64.fullmatch(body["content_digest"]["digest"])


def test_the_digest_is_not_a_plain_sha256_of_the_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _home_with_key(tmp_path / "home", KEY_A, monkeypatch)
    _ingest(BODY, tmp_path / "store")
    digest = _rows(tmp_path / "store")[0]["body"]["content_digest"]["digest"]
    plain = hashlib.sha256(BODY.encode()).hexdigest()
    assert digest not in (plain, plain.upper())


def test_two_installations_give_different_digests_for_one_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _home_with_key(tmp_path / "home-a", KEY_A, monkeypatch)
    _ingest(BODY, tmp_path / "store-a")
    _home_with_key(tmp_path / "home-b", KEY_B, monkeypatch)
    _ingest(BODY, tmp_path / "store-b")
    one = _rows(tmp_path / "store-a")[0]["body"]["content_digest"]
    two = _rows(tmp_path / "store-b")[0]["body"]["content_digest"]
    assert one["key_id"] != two["key_id"]
    assert one["digest"] != two["digest"]
    assert two["digest"] == _expected(KEY_B, BODY)


def test_an_unusable_home_stores_the_record_with_a_null_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    not_a_dir = tmp_path / "a-file"
    not_a_dir.write_text("x")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(not_a_dir / "home"))
    with caplog.at_level(logging.WARNING, logger=logs_ingest.__name__):
        result = _ingest(BODY, tmp_path / "store")
    assert result.records_stored == 1
    body = _rows(tmp_path / "store")[0]["body"]
    assert "sha256" not in body
    assert body["content_digest"] == {
        "alg": "hmac-sha256",
        "key_id": None,
        "digest": None,
        "reason": "content-digest key cannot be read or created",
    }
    assert any("body digests unavailable" in r.getMessage() for r in caplog.records)


def test_a_refused_key_writes_no_error_text_into_the_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> bytes:
        raise DigestKeyUnavailableError("the content-digest key /secret/path cannot be read")

    monkeypatch.setattr(logs_ingest, "cached_digest_key", refuse)
    result = _ingest(BODY, tmp_path / "store")
    assert result.records_stored == 1
    raw = _stream(tmp_path / "store").read_bytes()
    assert b"/secret/path" not in raw
    assert hashlib.sha256(BODY.encode()).hexdigest().encode() not in raw
    assert _rows(tmp_path / "store")[0]["body"]["content_digest"]["digest"] is None


def test_an_old_format_record_is_still_read_next_to_new_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _home_with_key(tmp_path / "home", KEY_A, monkeypatch)
    store = tmp_path / "store"
    old = {
        "schema": LOG_RECORD_SCHEMA,
        "ingested_at": "2026-09-01T00:00:00.000000Z",
        "trace_id": TRACE,
        "log_level": "warn",
        "attribute_keys": [],
        "body": {
            "type": "string",
            "bytes": len(BODY),
            "sha256": hashlib.sha256(BODY.encode()).hexdigest(),
        },
    }
    old_line = json.dumps(old, sort_keys=True) + "\n"
    (store / "traces").mkdir(parents=True)
    _stream(store).write_text(old_line)

    _ingest(BODY, store)

    assert _stream(store).read_text().startswith(old_line)  # never rewritten
    rows = read_log_records(store, trace_id=TRACE)
    assert rows[0] == old
    assert "content_digest" in rows[1]["body"] and "sha256" not in rows[1]["body"]
    assert len(read_log_records(store, trace_id=TRACE, min_level="warn")) == 2
    # A plain SHA-256 and a keyed digest of the same body never match.
    assert rows[0]["body"]["sha256"].upper() != rows[1]["body"]["content_digest"]["digest"]


def test_the_digest_is_written_as_computed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _home_with_key(tmp_path / "home", KEY_A, monkeypatch)
    text = f"{SECRET} {BODY}"
    _ingest(text, tmp_path / "store", store_body=True)
    body = _rows(tmp_path / "store")[0]["body"]
    digest = body["content_digest"]["digest"]
    assert redact_secrets_in_text(digest) == digest
    # The digest covers the body as received; the stored text is the redacted copy.
    assert digest == _expected(KEY_A, text)
    assert body["text"].startswith("[REDACTED:")


def test_the_sidecar_keeps_no_body_text_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _home_with_key(tmp_path / "home", KEY_A, monkeypatch)
    _ingest(f"{CANARY} {SECRET}", tmp_path / "store")
    raw = _stream(tmp_path / "store").read_text()
    assert CANARY not in raw and SECRET not in raw
    assert "text" not in json.loads(raw)["body"]


def test_opt_in_body_storage_is_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _home_with_key(tmp_path / "home", KEY_A, monkeypatch)
    _ingest(f"{CANARY} {SECRET}", tmp_path / "store", store_body=True)
    raw = _stream(tmp_path / "store").read_text()
    assert SECRET not in raw  # redacted, as before
    assert CANARY in json.loads(raw)["body"]["text"]  # non-credential text kept, as before


def test_an_empty_export_does_not_create_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    result = ingest_otlp_logs([], tmp_path / "store", now=NOW)
    assert result.records_stored == 0
    assert not (home / KEY_FILE_NAME).exists()
