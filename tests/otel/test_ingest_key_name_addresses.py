"""An e-mail address in an OTLP attribute name is masked wherever the name is recorded.

A sender that flattens a mapping keyed by address writes the address into the attribute
name, and names are kept where values are withheld.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from novafabric.otel.content_gate import (
    ContentDigester,
    ContentMode,
    NameScan,
    without_identifiers,
)
from novafabric.otel.genai_ingest import (
    GenAIIngestResult,
    _EventContent,
    ingest_otlp_json,
    write_ingest_capsule_finalized,
)

FIRST = "first.person" + "@example.org"
SECOND = "second-person" + "@example.org"
MASK = "[REDACTED:email]"
ARGUMENTS = "gen_ai.tool.call.arguments."


def _ingest(
    attributes: dict[str, int | str],
    *,
    operation: str = "chat",
    content: ContentMode | None = None,
) -> GenAIIngestResult:
    sent: list[dict[str, Any]] = [
        {"key": "gen_ai.operation.name", "value": {"stringValue": operation}},
        {"key": "gen_ai.request.model", "value": {"stringValue": "m"}},
    ]
    for key, value in attributes.items():
        typed = {"intValue": str(value)} if isinstance(value, int) else {"stringValue": value}
        sent.append({"key": key, "value": typed})
    span = {"traceId": "a" * 32, "spanId": "b" * 16, "name": "call", "attributes": sent}
    payload = {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}
    return ingest_otlp_json(payload, content=content, digest_key=b"k" * 32)


def _everything(result: GenAIIngestResult) -> str:
    return json.dumps(vars(result), default=str)


@pytest.mark.parametrize("joiner", ["_", "+", "%", "'", "-", ".", ""])
def test_a_second_address_joined_to_the_first_is_masked_too(joiner: str) -> None:
    assert without_identifiers(f"user.{FIRST}{joiner}{SECOND}.total", NameScan()) in (
        f"{MASK}.total",
        MASK,
    )


def test_a_long_chain_of_addresses_takes_linear_work() -> None:
    name = "a@b.co_" * 20_000 + "@"
    started = time.monotonic()
    without_identifiers(name, NameScan())
    assert time.monotonic() - started < 5


def test_two_addresses_under_one_name_keep_both_values() -> None:
    result = _ingest({f"gen_ai.acme.{FIRST}": 1, f"gen_ai.acme.{SECOND}": 2})

    unmapped = result.model_calls[0]["otlp.unmapped"]
    assert sorted(v for k, v in unmapped.items() if MASK in k) == [1, 2]
    assert "@example.org" not in _everything(result)


def test_a_flattened_tool_payload_stays_withheld_under_its_prefix() -> None:
    result = _ingest({ARGUMENTS + FIRST: 7}, operation="execute_tool")

    call = result.tool_calls[0]
    assert ARGUMENTS + MASK in call["otlp.content_withheld"]
    assert ARGUMENTS + MASK not in call.get("otlp.unmapped", {})
    assert "@example.org" not in _everything(result)


def test_a_left_out_attribute_is_listed_without_the_address() -> None:
    result = _ingest({f"acme.owner.{FIRST}.count": 1})

    assert any(MASK in key for key in result.dropped_keys)
    assert "@example.org" not in _everything(result)


def test_full_content_names_a_value_and_its_digest_alike() -> None:
    result = _ingest(
        {f"gen_ai.acme.{FIRST}": "kept", f"gen_ai.acme.{SECOND}": "also kept"},
        content=ContentMode.FULL,
    )

    call = result.model_calls[0]
    digests = [name for name in call["otlp.content_digests"] if MASK in name]
    assert len(digests) == 2
    assert set(digests) <= set(call["otlp.unmapped"])
    assert "@example.org" not in _everything(result)


def test_no_file_of_the_written_capsule_holds_the_address(tmp_path: Path) -> None:
    result = _ingest({f"gen_ai.acme.{FIRST}": 1, f"acme.owner.{SECOND}": 2})

    capsule, _ = write_ingest_capsule_finalized(result, tmp_path)

    files = [path for path in capsule.rglob("*") if path.is_file()]
    assert files
    assert [p.name for p in files if b"@example.org" in p.read_bytes()] == []


def test_a_package_version_in_a_name_is_left_as_sent() -> None:
    result = _ingest({"gen_ai.acme.react@18.2.0": 1})

    assert result.model_calls[0]["otlp.unmapped"]["gen_ai.acme.react@18.2.0"] == 1


class _CountingSet(set):  # type: ignore[type-arg]
    """A set that counts how often it is asked for a member."""

    lookups = 0

    def __contains__(self, item: object) -> bool:
        self.lookups += 1
        return super().__contains__(item)


def test_naming_colliding_keys_takes_linear_work() -> None:
    # The sender takes the numbered names first, then sends names that mask to their base.
    count = 1000
    gate = _EventContent(ContentDigester.from_key(b"k" * 32), withhold=True)
    for number in range(count, 2 * count + 1):
        gate.name_of(f"gen_ai.x:{MASK}#{number}")
    taken = gate.taken = _CountingSet(gate.taken)

    names = [gate.name_of(f"gen_ai.x:a{i}@example.org") for i in range(count)]

    assert len(set(names)) == count
    # Trying every number again for each key takes about count * count / 2 lookups.
    assert taken.lookups < 8 * count
