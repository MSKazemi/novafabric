"""A price must be a finite number: ``inf`` and ``nan`` are not amounts."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from novafabric.cost.pricing_catalog import Price


@pytest.mark.parametrize("amount", [float("inf"), float("nan"), "inf", "nan"])
def test_non_finite_amount_is_refused(amount: object) -> None:
    with pytest.raises(ValidationError):
        Price.model_validate({"amount": amount})


def test_finite_amount_is_accepted() -> None:
    assert Price(amount=0.5).amount == 0.5
