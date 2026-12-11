"""Terms with no UTF-8 / decimal form are refused by name, never a traceback.

``digest_terms`` checked floats, keys, depth and size, then handed the rest to
``json.dumps`` + UTF-8. A lone surrogate (``"\\ud800"`` in a JSON terms file)
raised ``UnicodeEncodeError`` and an integer over Python's decimal limit raised
``ValueError`` from the secret scan, so ``verify_agreement`` — documented to
answer ``terms_digest_ok = False`` for terms that cannot be canonicalised —
crashed instead.
"""

from __future__ import annotations

import hashlib
import json
import sys
from typing import Any

import pytest

from novafabric.settlement import NonCanonicalTermsError, build_agreement, digest_terms
from novafabric.settlement.agreement import verify_agreement

LONE_SURROGATE: str = json.loads('"\\ud800"')
TOO_LONG = 10 ** (sys.get_int_max_str_digits() + 10) if sys.get_int_max_str_digits() else None


def _d256(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def _record() -> Any:
    return build_agreement(
        agreement_ref=_d256("agreement-artifact"),
        terms_digest=digest_terms({"price_minor": 12000, "currency": "EUR"}),
        parties=["agent:acme-buyer", "agent:travel-broker"],
        agreed_at="2026-07-13T09:58:00Z",
    )


UNENCODABLE: list[Any] = [
    {"note": LONE_SURROGATE},
    {LONE_SURROGATE: "x"},
    {"items": ["ok", {"deep": LONE_SURROGATE}]},
]
if TOO_LONG is not None:
    UNENCODABLE.append({"price_minor": TOO_LONG})


@pytest.mark.parametrize("terms", UNENCODABLE)
def test_digest_terms_refuses_by_name(terms: dict[str, Any]) -> None:
    with pytest.raises(NonCanonicalTermsError):
        digest_terms(terms)


@pytest.mark.parametrize("terms", UNENCODABLE)
def test_verify_agreement_answers_false_instead_of_raising(terms: dict[str, Any]) -> None:
    result = verify_agreement(_record(), terms=terms)
    assert result.terms_digest_ok is False
    assert result.ok is False


def test_ordinary_unicode_and_large_ints_still_hash() -> None:
    """The new checks refuse only what has no form; existing digests are unchanged."""
    terms = {"note": "café \U0001f600", "price_minor": 10**30}
    canonical = json.dumps(terms, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    expected = "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
    assert digest_terms(terms) == expected
