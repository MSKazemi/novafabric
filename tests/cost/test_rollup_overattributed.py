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

"""``nova cost rollup``: agents attributed more than the run total are never ``ok``.

``conservation.ok`` was ``root_subtree_cost == run_total_cost`` alone. With the
delegation roots covering the whole run total *and* an unchained agent holding
cost on top, ``unattributed_cost`` came out negative -- the parts exceed the
whole -- yet ``ok`` was ``True``. The facet's own conservation block, which would
have caught it, is optional on an untrusted facet and was only re-checked when
present. Now a negative ``unattributed_cost`` sets ``ok: false`` and adds an
``attribution_not_conserved`` finding computed from the amounts themselves.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from novafabric.cost.rollup import RollupReport, build_rollup, parse_attribution, parse_delegation


def _facet_without_conservation(costs: dict[str, int], total: int) -> dict[str, Any]:
    return {
        "run_total": {"cost": {"amount_minor": total, "currency": "USD"}},
        "by_agent": [
            {"agent_id": a, "basis": "measured", "cost": {"amount_minor": v, "currency": "USD"}}
            for a, v in costs.items()
        ],
        "conservation": [],
    }


def _run(grants: list[tuple[str, str]], facet: dict[str, Any]) -> RollupReport:
    doc = {"grants": [{"granter_id": a, "grantee_id": b} for a, b in grants]}
    return build_rollup(parse_delegation(doc), parse_attribution(facet))


def _codes(report: RollupReport) -> list[str]:
    return [f.code for f in report.findings]


def test_unchained_cost_beyond_the_run_total_is_not_ok() -> None:
    # Root subtree (a) == run total 1.00, and b holds another 0.50 outside any grant.
    report = _run([("u", "a")], _facet_without_conservation({"a": 100, "b": 50}, 100))
    c = report.conservation
    assert c.root_subtree_cost == Decimal("1.00")
    assert c.run_total_cost == Decimal("1.00")
    assert c.unchained_cost == Decimal("0.50")
    assert c.unattributed_cost == Decimal("-0.50")
    assert c.ok is False
    assert "attribution_not_conserved" in _codes(report)
    detail = next(f.detail for f in report.findings if f.code == "attribution_not_conserved")
    assert "0.50 USD more than the run total" in detail
    assert report.basis == "partial"


def test_root_subtree_over_the_run_total_names_the_excess() -> None:
    report = _run([("u", "a"), ("a", "b")], _facet_without_conservation({"a": 80, "b": 40}, 100))
    assert report.conservation.ok is False
    assert report.conservation.unattributed_cost == Decimal("-0.20")
    assert "attribution_not_conserved" in _codes(report)


def test_exact_split_is_still_ok() -> None:
    report = _run([("u", "a"), ("a", "b")], _facet_without_conservation({"a": 60, "b": 40}, 100))
    assert report.conservation.ok is True
    assert report.conservation.unattributed_cost == Decimal("0.00")
    assert "attribution_not_conserved" not in _codes(report)


def test_honest_gap_is_not_flagged_as_over_attribution() -> None:
    """Edge: unattributed > 0 is an honest gap -- not ok, but no over-attribution finding."""
    report = _run([("u", "a")], _facet_without_conservation({"a": 60}, 100))
    assert report.conservation.ok is False
    assert report.conservation.unattributed_cost == Decimal("0.40")
    assert "attribution_not_conserved" not in _codes(report)
