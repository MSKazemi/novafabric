"""A deterministic, network-free, credential-free toy agent (all data is invented).

It answers "is SKU-1042 in stock?" with three read-only tool calls. The two demo
runs differ in ONE thing -- which inventory snapshot ``inventory.lookup`` serves
(``DEMO_SOURCE=fresh|stale``) -- so the first observable divergence is a tool
result, and everything after it follows from that result.
"""
from __future__ import annotations

import os

from novafabric.capture import record

SNAPSHOTS = {
    "fresh": {"sku": "SKU-1042", "on_hand": 0, "as_of": "2026-01-15T09:00:00Z"},
    "stale": {"sku": "SKU-1042", "on_hand": 12, "as_of": "2025-11-02T09:00:00Z"},
}


@record.tool(name="inventory.lookup", mutation_class="read-only")
def lookup(sku: str) -> dict[str, object]:
    return SNAPSHOTS[os.environ["DEMO_SOURCE"]]


@record.tool(name="restock.eta", mutation_class="read-only")
def restock_eta(sku: str) -> dict[str, object]:
    return {"sku": sku, "eta_days": 6}


@record.tool(name="reply.compose", mutation_class="read-only")
def compose(sku: str, in_stock: bool, eta_days: int | None) -> str:
    if in_stock:
        return f"{sku} is in stock and ships today."
    return f"{sku} is out of stock; expected back in {eta_days} days."


def main() -> None:
    record_ = lookup("SKU-1042")
    in_stock = int(record_["on_hand"]) > 0  # type: ignore[call-overload]
    eta = None if in_stock else int(restock_eta("SKU-1042")["eta_days"])  # type: ignore[call-overload]
    print(compose("SKU-1042", in_stock, eta))


if __name__ == "__main__":
    main()
