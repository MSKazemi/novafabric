"""AI gateway route, provider and cost-provenance receipts (experimental): the receipt types.

The fixtures are checked twice: by the typed parser and by the published JSON Schema, so
the two cannot drift apart unnoticed.
"""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from pydantic import ValidationError

from novafabric.provenance.gateway_receipt import (
    MAX_ENTRIES,
    MAX_ID_LENGTH,
    SCHEMA_VERSION,
    ConfiguredRoute,
    GatewayReceipt,
    GatewayReceiptError,
    InvalidGatewayReceiptError,
    SensitiveValueError,
    compare_route,
    parse_gateway_receipt,
)

REPO_ROOT = Path(__file__).parents[2]
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "gateway-receipt"
SCHEMA = json.loads(
    (REPO_ROOT / "schemas" / "gateway-receipt.schema.json").read_text(encoding="utf-8")
)
VALID = sorted(p.name for p in FIXTURES.glob("valid-*.json"))
INVALID = sorted(p.name for p in FIXTURES.glob("invalid-*.json"))


def _fixture(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return data


def _schema_accepts(data: object) -> bool:
    return jsonschema.Draft202012Validator(SCHEMA).is_valid(data)


def _receipt(*observations: dict[str, str], **configured: str) -> GatewayReceipt:
    return parse_gateway_receipt(
        {
            "schema_version": SCHEMA_VERSION,
            "configured": {"route": "chat-default", **configured},
            "observations": list(observations),
        }
    )


def test_fixture_corpus_is_present() -> None:
    # An empty glob would make the parametrized tests below pass by running nothing.
    assert len(VALID) == 4
    assert len(INVALID) == 12


def test_schema_is_well_formed() -> None:
    jsonschema.Draft202012Validator.check_schema(SCHEMA)


@pytest.mark.parametrize("name", VALID)
def test_valid_fixture_is_accepted_and_round_trips(name: str) -> None:
    data = _fixture(name)
    assert _schema_accepts(data)
    receipt = parse_gateway_receipt(data)
    for dumped in (
        receipt.model_dump(mode="json"),  # explicit nulls
        receipt.model_dump(mode="json", exclude_none=True),
    ):
        assert _schema_accepts(dumped)
        assert parse_gateway_receipt(dumped) == receipt


@pytest.mark.parametrize("name", INVALID)
def test_invalid_fixture_is_refused_by_parser_and_schema(name: str) -> None:
    data = _fixture(name)
    with pytest.raises(GatewayReceiptError):
        parse_gateway_receipt(data)
    assert not _schema_accepts(data)


# ── Configured against reported ───────────────────────────────────────────


def test_match_lists_who_reported_it() -> None:
    comparison = compare_route(parse_gateway_receipt(_fixture("valid-match.json")))
    assert comparison.model.status == "match"
    assert comparison.model.sources == ("provider_response", "gateway_trace")
    assert comparison.provider.status == "match"
    assert comparison.provider.sources == ("gateway_trace",)


def test_mismatch_keeps_both_values() -> None:
    comparison = compare_route(
        _receipt({"source": "gateway_response", "model": "gpt-4o"}, model="gpt-4o-mini")
    )
    assert comparison.model.status == "mismatch"
    assert comparison.model.configured == "gpt-4o-mini"
    assert comparison.model.observed == ("gpt-4o",)


def test_a_dated_snapshot_is_not_resolved_to_its_alias() -> None:
    receipt = _receipt(
        {"source": "provider_response", "model": "gpt-4o-2024-08-06"}, model="gpt-4o"
    )
    assert compare_route(receipt).model.status == "mismatch"


def test_reports_that_disagree_are_a_conflict_even_if_one_matches() -> None:
    comparison = compare_route(parse_gateway_receipt(_fixture("valid-conflicting-reports.json")))
    assert comparison.provider.status == "conflict"
    assert comparison.provider.observed == ("openai", "anthropic")
    assert comparison.model.status == "conflict"


def test_unknown_provider_stays_unknown() -> None:
    """Neither the configured provider nor the model name fills it in."""
    receipt = parse_gateway_receipt(_fixture("valid-unknown-provider.json"))
    assert receipt.observations[0].provider is None
    comparison = compare_route(receipt)
    assert comparison.provider.status == "unobserved"
    assert comparison.provider.observed == ()
    assert comparison.provider.configured == "openai"


def test_report_with_nothing_configured_is_not_a_match() -> None:
    comparison = compare_route(_receipt({"source": "gateway_log", "provider": "openai"}))
    assert comparison.provider.status == "unconfigured"
    assert comparison.model.status == "unobserved"


def test_silent_gateway_gives_a_valid_receipt_with_nothing_observed() -> None:
    receipt = parse_gateway_receipt(_fixture("valid-gateway-silent.json"))
    assert (receipt.observations, receipt.usage, receipt.cost, receipt.latency) == ((),) * 4
    comparison = compare_route(receipt)
    assert comparison.provider.status == comparison.model.status == "unobserved"


def test_spoofed_identity_is_recorded_as_a_gateway_claim_only() -> None:
    """A gateway echoing the configured identity proves nothing beyond who said it."""
    comparison = compare_route(
        _receipt(
            {"source": "gateway_response", "provider": "openai", "model": "gpt-4o-mini"},
            provider="openai",
            model="gpt-4o-mini",
        )
    )
    assert comparison.model.status == "match"
    assert comparison.model.sources == ("gateway_response",)


def test_a_source_cannot_be_promoted_to_verified() -> None:
    with pytest.raises(InvalidGatewayReceiptError, match="observations.0.source"):
        _receipt({"source": "verified", "model": "gpt-4o-mini"})


# ── Secrets and personal data ─────────────────────────────────────────────

_FAKE_KEY = "sk-" + "proj-" + "A" * 40


@pytest.mark.parametrize("field", ["route", "gateway", "gateway_version", "provider", "model"])
@pytest.mark.parametrize(
    "value",
    [_FAKE_KEY, "a.person@example.com", "https://user:hunter2@gateway.example.com/v1"],
    ids=["secret", "email", "url"],
)
def test_sensitive_identifier_is_refused_without_echoing_it(field: str, value: str) -> None:
    with pytest.raises(SensitiveValueError) as excinfo:
        ConfiguredRoute.model_validate({"route": "chat-default", field: value})
    assert value not in str(excinfo.value)
    assert "hunter2" not in str(excinfo.value)


def test_sensitive_observation_is_refused_by_the_parser() -> None:
    with pytest.raises(SensitiveValueError):
        _receipt({"source": "gateway_log", "model": _FAKE_KEY})


def test_gateway_log_tags_are_refused_and_neither_key_nor_value_is_reported() -> None:
    data = _fixture("valid-match.json")
    data["a.person@example.com"] = {"note": "private-note"}
    with pytest.raises(InvalidGatewayReceiptError) as excinfo:
        parse_gateway_receipt(data)
    message = str(excinfo.value)
    assert "<unknown field>" in message
    assert "a.person" not in message and "private-note" not in message
    assert excinfo.value.__suppress_context__


def test_rejected_free_text_is_not_echoed() -> None:
    with pytest.raises(InvalidGatewayReceiptError) as excinfo:
        parse_gateway_receipt(_fixture("invalid-free-text-model.json"))
    assert "attached contract" not in str(excinfo.value)
    with pytest.raises(ValidationError) as direct:
        ConfiguredRoute.model_validate({"route": "please summarise the attached contract"})
    assert "attached contract" not in str(direct.value)


@pytest.mark.parametrize(
    "model",
    [
        "gpt-4o-2024-08-06",
        "anthropic.claude-3-5-sonnet-20241022-v2:0",
        "claude-3-5-sonnet@20240620",
        "meta-llama/Llama-3.1-8B-Instruct",
        "accounts/fireworks/models/llama-v3p1-405b-instruct",
        "arn:aws:bedrock:eu-west-1:123456789012:inference-profile/eu.anthropic.claude-v2:1",
    ],
)
def test_real_model_identifiers_are_accepted(model: str) -> None:
    assert ConfiguredRoute(route="r", model=model).model == model


def test_identifier_length_is_bounded() -> None:
    assert ConfiguredRoute(route="a-" * (MAX_ID_LENGTH // 2)).route
    with pytest.raises(ValidationError):
        ConfiguredRoute(route="a-" * (MAX_ID_LENGTH // 2) + "a")


@pytest.mark.parametrize("value", ["chat\n", "", "-chat", 7])
def test_malformed_identifier_is_refused(value: object) -> None:
    with pytest.raises(ValidationError):
        ConfiguredRoute.model_validate({"route": value})


# ── Claims ────────────────────────────────────────────────────────────────


def test_an_unreported_count_is_absent_and_a_reported_zero_is_kept() -> None:
    usage = parse_gateway_receipt(_fixture("valid-match.json")).usage[0]
    assert usage.cached_tokens == 0
    assert usage.total_tokens is None
    assert "total_tokens" not in usage.model_dump(exclude_none=True)


def test_amounts_from_different_sources_stay_separate_and_exact() -> None:
    cost = parse_gateway_receipt(_fixture("valid-conflicting-reports.json")).cost
    assert [(c.source, c.amount, c.currency, c.scope) for c in cost] == [
        ("gateway_reported", "0.01", "USD", "call"),
        ("external_bill", "412.50", "EUR", "aggregate"),
    ]


@pytest.mark.parametrize(
    "patch",
    [
        {"usage": [{"source": "gateway_log", "unit": "tokens", "input_tokens": True}]},
        {"usage": [{"source": "gateway_log", "unit": "tokens", "input_tokens": "5"}]},
        {"usage": [{"source": "gateway_log", "unit": "tokens", "input_tokens": 2**63}]},
        {"latency": [{"source": "gateway_log", "unit": "ms", "value": float("nan")}]},
        {"latency": [{"source": "gateway_log", "unit": "s", "value": 1}]},
        {"latency": [{"source": "local_estimate", "unit": "ms", "value": 1}]},
        {"schema_version": "0.2.0"},
        {"run_id": "not-a-ulid"},
    ],
)
def test_bad_claim_is_refused(patch: dict[str, Any]) -> None:
    with pytest.raises(InvalidGatewayReceiptError):
        parse_gateway_receipt({**_fixture("valid-match.json"), **patch})


@pytest.mark.parametrize("amount", ["-1", "1e3", "NaN", "01", ".5", "1.", "1,5", "1\n"])
def test_bad_amount_is_refused(amount: str) -> None:
    claim = {"source": "gateway_reported", "amount": amount, "currency": "USD", "scope": "call"}
    with pytest.raises(InvalidGatewayReceiptError, match="cost.0.amount"):
        parse_gateway_receipt({**_fixture("valid-match.json"), "cost": [claim]})


def test_number_of_entries_is_bounded() -> None:
    observation = {"source": "gateway_log", "model": "gpt-4o-mini"}
    assert len(_receipt(*[observation] * MAX_ENTRIES).observations) == MAX_ENTRIES
    with pytest.raises(InvalidGatewayReceiptError):
        _receipt(*[observation] * (MAX_ENTRIES + 1))


@pytest.mark.parametrize("data", [None, [], "receipt", 3])
def test_non_object_input_is_refused(data: object) -> None:
    with pytest.raises(InvalidGatewayReceiptError):
        parse_gateway_receipt(data)


def test_receipt_cannot_be_edited_after_validation() -> None:
    receipt = parse_gateway_receipt(_fixture("valid-match.json"))
    with pytest.raises(ValidationError):
        receipt.configured.model = "other"


def test_parsing_and_comparing_open_no_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    def _refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a gateway receipt is offline")

    monkeypatch.setattr(socket, "socket", _refuse)
    compare_route(parse_gateway_receipt(_fixture("valid-match.json")))
