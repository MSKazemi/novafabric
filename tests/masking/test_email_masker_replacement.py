"""EmailMasker writes ``config.replacement`` literally, never as a regex template."""
from __future__ import annotations

from types import MappingProxyType
from typing import Any

from novafabric.masking import UNCHANGED, MaskContext, MaskField
from novafabric.masking.examples import EmailMasker

_FIELD = MaskField(target_kind="model_call", target_ref="model-calls.jsonl#L1 content")


def _mask(value: str, config: dict[str, Any] | None = None) -> Any:
    ctx = MaskContext(run_id="r1", masker_config=MappingProxyType(config or {}))
    return EmailMasker().mask(_FIELD, value, ctx)


def test_default_marker_replaces_the_address() -> None:
    assert _mask("mail ada@example.org now") == "mail [MASKED:email] now"


def test_group_reference_is_not_expanded_into_the_address() -> None:
    # As a re.sub template, \g<0> re-inserted the address while the pipeline
    # recorded a mask finding: plaintext under a "masked" proof.
    out = _mask("mail ada@example.org now", {"replacement": r"<\g<0>>"})
    assert out == r"mail <\g<0>> now"
    assert "ada@example.org" not in out


def test_backslash_in_marker_is_kept_not_raised() -> None:
    # A template parse of "\e" raised re.error on every value.
    out = _mask("ada@example.org", {"replacement": r"[MASKED\email]"})
    assert out == r"[MASKED\email]"


def test_value_without_an_address_is_declined() -> None:
    assert _mask("no address here", {"replacement": r"\1"}) is UNCHANGED
