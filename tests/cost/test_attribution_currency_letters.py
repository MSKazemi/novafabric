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

"""Cost-attribution ``Money.currency`` is three uppercase *letters*, as documented.

The validator used ``str.isupper``, which ignores uncased characters, so
``"U$D"``, ``"A1B"`` and ``"A B"`` passed as ISO-4217 codes.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from novafabric.cost.attribution import Money


@pytest.mark.parametrize("code", ["U$D", "A1B", "A B", "US1", "-EU"])
def test_non_letter_currency_is_refused(code: str) -> None:
    with pytest.raises(ValidationError, match="ISO-4217"):
        Money(amount_minor=1, currency=code)


@pytest.mark.parametrize("code", ["USD", "JPY", "KWD", "XTS"])
def test_letter_codes_still_accepted(code: str) -> None:
    assert Money(amount_minor=1, currency=code).currency == code
