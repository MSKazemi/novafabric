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

"""A58: ``is_confirmed`` is True only for a resolved *and verified* action-receipt.

Before, a receipt ref recorded with no resolver (asserted, never checked) was
``unbound: false`` and :func:`is_confirmed` returned True for it — a commanded
motion read as confirmed on nothing but the agent's word.
"""

from __future__ import annotations

from typing import Any

import pytest

from novafabric.embodied import (
    ActuationRecord,
    InvalidReferenceError,
    build_actuation,
    confirmation,
    digest_stream,
    is_confirmed,
)

RECEIPT = b"action-receipt: motion x941 confirmed by control plane"
REF_A = f"sha256:{'a' * 64}"


def _build(**kw: Any) -> ActuationRecord:
    args: dict[str, Any] = {
        "command_class": "motion",
        "target_ref": REF_A,
        "count": 941,
        "issued_by": "run:1",
    }
    args.update(kw)
    return build_actuation(**args)


def test_resolved_receipt_is_verified_and_confirmed() -> None:
    record = _build(action_receipt_ref=digest_stream(RECEIPT), resolver=lambda _: RECEIPT)
    assert record.receipt_verified is True
    assert confirmation(record).reason == "verified"
    assert is_confirmed(record) is True


def test_unchecked_receipt_is_unverified_not_confirmed() -> None:
    record = _build(action_receipt_ref=digest_stream(RECEIPT))
    assert record.unbound is False
    assert record.receipt_verified is None
    result = confirmation(record)
    assert result.confirmed is False
    assert result.reason == "unverified"
    assert is_confirmed(record) is False


def test_supplying_the_receipt_verifies_an_unchecked_record() -> None:
    record = _build(action_receipt_ref=digest_stream(RECEIPT))
    assert confirmation(record, RECEIPT).reason == "verified"
    assert is_confirmed(record, RECEIPT) is True


def test_supplying_other_bytes_is_a_mismatch() -> None:
    record = _build(action_receipt_ref=digest_stream(RECEIPT))
    result = confirmation(record, b"some other receipt")
    assert result.confirmed is False
    assert result.reason == "mismatch"


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({}, "no_receipt"),
        ({"action_receipt_ref": digest_stream(RECEIPT), "resolver": lambda _: None}, "unbound"),
        (
            {"action_receipt_ref": digest_stream(RECEIPT), "resolver": lambda _: b"other"},
            "unbound",
        ),
    ],
)
def test_unbound_and_missing_receipts_are_never_confirmed(
    kwargs: dict[str, Any], reason: str
) -> None:
    record = _build(**kwargs)
    assert confirmation(record).reason == reason
    # Even the right bytes do not rescue a record captured as unbound.
    assert is_confirmed(record, RECEIPT) is False


def test_stored_json_without_verification_is_unverified() -> None:
    parsed = ActuationRecord.model_validate(
        {
            "command_class": "motion",
            "target_ref": REF_A,
            "count": 1,
            "issued_by": "run:1",
            "action_receipt_ref": digest_stream(RECEIPT),
            "unbound": False,
        }
    )
    assert confirmation(parsed).reason == "unverified"


def test_verification_cannot_outlive_an_unbound_record() -> None:
    parsed = ActuationRecord.model_validate(
        {
            "command_class": "motion",
            "target_ref": REF_A,
            "count": 1,
            "issued_by": "run:1",
            "action_receipt_ref": digest_stream(RECEIPT),
            "unbound": True,
            "receipt_verified": True,
        }
    )
    assert parsed.receipt_verified is False
    assert is_confirmed(parsed) is False


@pytest.mark.parametrize("value", ["true", 1, "yes"])
def test_receipt_verified_must_be_a_real_boolean(value: object) -> None:
    with pytest.raises(InvalidReferenceError):
        ActuationRecord.model_validate(
            {
                "command_class": "motion",
                "target_ref": REF_A,
                "count": 1,
                "issued_by": "run:1",
                "action_receipt_ref": digest_stream(RECEIPT),
                "unbound": False,
                "receipt_verified": value,
            }
        )


def test_unchecked_record_round_trips_without_a_verification_key() -> None:
    record = _build(action_receipt_ref=digest_stream(RECEIPT))
    assert "receipt_verified" not in record.model_dump(exclude_none=True)
