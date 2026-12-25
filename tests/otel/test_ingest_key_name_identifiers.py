"""An identifier in an OTLP attribute name is masked wherever the name is recorded.

Trace ingest and log ingest both keep attribute names where they withhold values. A UUID
or a long run of hex digits there is data a sender put into the name, not a part of it.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from novafabric.otel.content_gate import (
    MAX_REQUEST_NAME_CHARS,
    ContentMode,
    NameScan,
    without_identifiers,
)
from novafabric.otel.genai_ingest import (
    attribute_keys_listed,
    dropped_keys_listed,
    ingest_otlp_json,
    write_ingest_capsule_finalized,
)
from novafabric.otel.logs_ingest import ingest_otlp_logs, parse_otlp_logs_json

ADDRESS = "first.person" + "@example.org"
UUID = "123e4567-e89b-12d3-" + "a456-426614174000"
#: A run of hex digits of *length*, built so that no scanner takes it for a credential.
_HEX = "0a1b2c3d" * 8


@pytest.mark.parametrize("length", [16, 24, 32, 40, 48])
def test_a_hex_run_of_a_token_length_is_masked(length: int) -> None:
    token = _HEX[:length]

    for name in (f"acme.{token}.count", f"gen_ai.acme.{token}", f"acme_{token.upper()}"):
        out = without_identifiers(name, NameScan())
        assert token not in out.lower()
        # The secret search reads an upper-case run of 32 or 40 as a key, and goes first.
        assert "[REDACTED:" in out
        if name != name.upper() and not name.startswith("acme_"):
            assert "[REDACTED:hex]" in out


def test_a_uuid_is_masked() -> None:
    scan = NameScan()
    assert without_identifiers(f"acme.{UUID}.count", scan) == "acme.[REDACTED:uuid].count"
    assert without_identifiers(f"acme_{UUID.upper()}", scan) == "acme_[REDACTED:uuid]"


@pytest.mark.parametrize(
    "name",
    [
        "gen_ai.usage.input_tokens",
        "gen_ai.acme.OAuth2TokenEndpoint",
        "acme.md5OfMessageBodySha256",
        "acme.deadbeefdeadbeef",  # hex letters only
        "acme.1234567890123456",  # digits only
        "acme." + _HEX[:15],
        "acme." + _HEX[:16] + "z",  # not a run of hex digits
        "k8s.pod.ip4address2",
    ],
)
def test_an_ordinary_name_is_left_as_sent(name: str) -> None:
    assert without_identifiers(name, NameScan()) == name


@pytest.mark.parametrize(
    "unit",
    ["a1", "0a1b2c3d-", "0a1b2c3d0a1b2c3d_", "0a1b2c3d0a1b2c3dz.", "a@", "a.", "a@b."],
)
def test_a_long_hostile_name_takes_linear_time(unit: str) -> None:
    name = unit * (400_000 // len(unit))
    started = time.process_time()
    without_identifiers(name, NameScan())
    assert time.process_time() - started < 20


def test_trace_ingest_records_no_identifier_from_a_name() -> None:
    sent: list[dict[str, Any]] = [
        {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
        {"key": "gen_ai.request.model", "value": {"stringValue": "m"}},
        {"key": f"gen_ai.acme.{UUID}", "value": {"intValue": "1"}},
        {"key": f"gen_ai.acme.{_HEX[:24]}", "value": {"stringValue": "withheld"}},
        {"key": f"acme.owner.{_HEX[:48]}.count", "value": {"intValue": "3"}},
    ]
    span = {"traceId": "a" * 32, "spanId": "b" * 16, "name": "call", "attributes": sent}
    payload = {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}

    result = ingest_otlp_json(payload, digest_key=b"k" * 32)

    everything = json.dumps(vars(result), default=str)
    assert UUID not in everything
    assert _HEX[:24] not in everything


def _log_payload(attributes: dict[str, str]) -> dict[str, Any]:
    sent = [{"key": k, "value": {"stringValue": v}} for k, v in attributes.items()]
    record = {"timeUnixNano": "1790000000000000000", "attributes": sent}
    return {"resourceLogs": [{"scopeLogs": [{"logRecords": [record]}]}]}


@pytest.mark.parametrize("store_body", [False, True])
def test_log_ingest_stores_no_address_or_identifier_from_a_name(
    tmp_path: Path, store_body: bool
) -> None:
    records = parse_otlp_logs_json(
        _log_payload(
            {
                f"acme.{ADDRESS}": "one",
                f"acme.{UUID}": "two",
                f"acme.{_HEX[:40]}": "three",
            }
        )
    )

    result = ingest_otlp_logs(records, tmp_path, store_body=store_body)

    stored = "".join(p.read_text("utf-8") for p in tmp_path.rglob("*.jsonl"))
    assert "[REDACTED:email]" in stored
    assert "[REDACTED:uuid]" in stored
    assert "[REDACTED:hex]" in stored
    for sent in ("@example.org", UUID, _HEX[:40]):
        assert sent not in stored
    assert result.redacted_fields == 3


def test_log_ingest_keeps_two_names_that_read_the_same_apart(tmp_path: Path) -> None:
    other = "second.person" + "@example.org"
    records = parse_otlp_logs_json(_log_payload({ADDRESS: "one", other: "two"}))

    ingest_otlp_logs(records, tmp_path, store_body=True)

    stored = next(tmp_path.rglob("*.jsonl")).read_text("utf-8")
    attributes = json.loads(stored)["attributes"]
    assert sorted(attributes.values()) == ["one", "two"]
    assert "@example.org" not in stored


#: Built from two pieces: no scanner takes it for a real credential.
SECRET = "Zq9x" + "Placehold3r"

#: Names whose secret follows an identifier: masking the identifier first cut the secret
#: off from what names it, and it stayed readable.
SPLIT_SECRETS = [
    f"password={_HEX[:16]}-{SECRET}",
    f"password={UUID}.{SECRET}",
    f"token={_HEX[:16]}_{SECRET}",
    f"token={UUID}-{SECRET}",
    f"Bearer {_HEX[:16]}-{SECRET}",
    f"Bearer {UUID}.{SECRET}",
    f"api_key: {_HEX[:24]}-{SECRET}",
    f"secret={_HEX[:40]}/{SECRET}",
    f"token={ADDRESS}-{SECRET}",
]


@pytest.mark.parametrize("name", SPLIT_SECRETS)
def test_a_secret_after_an_identifier_is_masked_in_the_name(name: str) -> None:
    out = without_identifiers(f"novafabric.{name}", NameScan())

    assert SECRET not in out
    assert "[REDACTED" in out


@pytest.mark.parametrize("content", [ContentMode.DIGEST, ContentMode.FULL])
@pytest.mark.parametrize("name", SPLIT_SECRETS)
def test_trace_ingest_shows_no_secret_from_a_name(
    tmp_path: Path, name: str, content: ContentMode
) -> None:
    sent: list[dict[str, Any]] = [
        {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
        {"key": "gen_ai.request.model", "value": {"stringValue": "m"}},
        {"key": f"gen_ai.{name}", "value": {"intValue": "1"}},
        {"key": f"novafabric.{name}", "value": {"stringValue": "some content"}},
        {"key": f"gen_ai.tool.call.arguments.{name}", "value": {"intValue": "2"}},
        {"key": f"acme.{name}", "value": {"intValue": "3"}},
    ]
    span = {"traceId": "a" * 32, "spanId": "b" * 16, "name": "call", "attributes": sent}
    payload = {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}

    result = ingest_otlp_json(payload, content=content, digest_key=b"k" * 32)

    # The records, the key lists the result holds and the lists a response gives.
    assert SECRET not in json.dumps(vars(result), default=str)
    for keys in (result.unmapped_keys, result.withheld_keys, result.dropped_keys):
        assert SECRET not in json.dumps(attribute_keys_listed(keys))
    assert SECRET not in json.dumps(dropped_keys_listed([result]))

    capsule, _ = write_ingest_capsule_finalized(result, tmp_path)

    files = [path for path in capsule.rglob("*") if path.is_file()]
    assert files
    assert [p.name for p in files if SECRET.encode() in p.read_bytes()] == []


@pytest.mark.parametrize("store_body", [False, True])
@pytest.mark.parametrize("name", SPLIT_SECRETS)
def test_the_log_store_holds_no_secret_from_a_name(
    tmp_path: Path, name: str, store_body: bool
) -> None:
    records = parse_otlp_logs_json(_log_payload({f"acme.{name}": "one"}))

    result = ingest_otlp_logs(records, tmp_path, store_body=store_body)

    stored = "".join(p.read_text("utf-8") for p in tmp_path.rglob("*.jsonl"))
    assert "[REDACTED" in stored
    assert SECRET not in stored
    assert result.redacted_fields == 1


@pytest.mark.parametrize(
    "name",
    [
        # The secret search takes the part before the ``@``, or the domain, and leaves the rest.
        "acme.first.person." + "Zq9x" * 8 + "@example.org",
        "acme.first.person@" + "Zq9x" * 10 + ".org",
    ],
)
def test_an_address_the_secret_search_cut_leaves_nothing_of_it(name: str) -> None:
    out = without_identifiers(name, NameScan())

    assert "first.person" not in out
    assert "example.org" not in out


def test_a_name_too_long_to_search_is_withheld_when_it_holds_an_identifier() -> None:
    scan = NameScan()
    long = f"password={_HEX[:16]}-{SECRET}" + "x" * 5000
    prefix = "gen_ai.tool.call.arguments."

    assert without_identifiers(long, scan) == f"[withheld: {len(long)} characters]"
    # The tool payload prefix stays, so the value is still described as tool content.
    assert without_identifiers(prefix + long, scan).startswith(prefix + "[withheld: ")
    assert scan.withheld == 2
    assert scan.searched == 0


def test_names_with_identifiers_are_searched_within_the_request_budget() -> None:
    scan = NameScan()

    for number in range(2 * MAX_REQUEST_NAME_CHARS // 40):
        without_identifiers(f"acme.{number:08d}.{_HEX[:24]}", scan)
    without_identifiers("acme.plain_name" * 1000, scan)

    assert scan.searched <= MAX_REQUEST_NAME_CHARS
    assert scan.withheld > 0
